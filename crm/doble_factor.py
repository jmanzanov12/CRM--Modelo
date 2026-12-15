"""Doble factor de autenticación con una app autenticadora (Google Authenticator, Microsoft Authenticator,
Authy…): código de 6 dígitos que cambia cada 30 segundos (TOTP, RFC 6238). No necesita internet ni SMS.

* Cada usuario puede activarlo en "Mi doble factor".
* El administrador puede exigirlo a administradores y líderes (Administración → Cumplimiento normativo).
* Si alguien pierde el celular, el administrador se lo quita y el usuario lo vuelve a activar.
"""
import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user

from .models import Configuracion, User, db
from .utils import ahora, auditar

bp = Blueprint("doble_factor", __name__)
PASO = 30
ROLES_EXIGIBLES = ("admin", "lider")


def generar_secreto():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def codigo(secreto, paso):
    clave = base64.b32decode(secreto + "=" * (-len(secreto) % 8))
    h = hmac.new(clave, struct.pack(">Q", paso), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def verificar(secreto, valor, ultimo_paso=None, momento=None):
    """Devuelve el paso válido (acepta ±1 paso por desfase del reloj del celular) o None."""
    valor = "".join(ch for ch in str(valor or "") if ch.isdigit())
    if len(valor) != 6 or not secreto:
        return None
    actual = int((momento or time.time()) // PASO)
    for paso in (actual, actual - 1, actual + 1):
        if hmac.compare_digest(codigo(secreto, paso), valor) and (ultimo_paso is None or paso > ultimo_paso):
            return paso
    return None


def exigido(usuario):
    fila = db.session.get(Configuracion, "doble_factor_obligatorio")
    return bool(fila and fila.valor == "1" and usuario.rol in ROLES_EXIGIBLES)


def _qr_svg(texto):
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:  # sin la librería se muestra solo la clave para escribirla a mano
        return None
    salida = io.BytesIO()
    qrcode.make(texto, image_factory=qrcode.image.svg.SvgPathImage, box_size=8).save(salida)
    return salida.getvalue().decode()


@bp.route("/mi-doble-factor", methods=["GET", "POST"])
@login_required
def configurar():
    u = current_user
    if request.method == "POST":
        accion = request.form.get("accion")
        if accion == "activar":
            secreto = session.get("totp_nuevo")
            paso = verificar(secreto, request.form.get("codigo"))
            if not paso:
                flash("El código no coincide. Revise que la hora del celular sea automática e intente con el "
                      "código nuevo.", "danger")
            else:
                u.totp_secreto, u.doble_factor, u.totp_ultimo_paso = secreto, True, paso
                session.pop("totp_nuevo", None)
                auditar("Doble factor activado", u.usuario)
                db.session.commit()
                flash("Doble factor activado. Desde ahora, al ingresar se le pedirá el código de su celular.", "success")
                return redirect(url_for("main.inicio"))
        elif accion == "desactivar":
            if exigido(u):
                flash("La institución exige el doble factor para su rol; no se puede desactivar.", "warning")
            elif not u.check_password(request.form.get("clave") or ""):
                flash("La clave no es correcta.", "danger")
            else:
                u.doble_factor, u.totp_secreto = False, None
                auditar("Doble factor desactivado", u.usuario)
                db.session.commit()
                flash("Doble factor desactivado.", "info")
            return redirect(url_for("doble_factor.configurar"))
    qr = uri = None
    if not u.doble_factor:
        session.setdefault("totp_nuevo", generar_secreto())
        emisor = current_app.config.get("NOMBRE_INSTITUCION") or "CRM"
        uri = (f"otpauth://totp/{quote(emisor)}:{quote(u.usuario)}?secret={session['totp_nuevo']}"
               f"&issuer={quote(emisor)}&digits=6&period={PASO}")
        qr = _qr_svg(uri)
    secreto = session.get("totp_nuevo", "")
    return render_template("auth/doble_factor.html", qr=qr, uri=uri, exigido=exigido(u),
                           clave_legible=" ".join(secreto[i:i + 4] for i in range(0, len(secreto), 4)))


@bp.route("/ingresar/codigo", methods=["GET", "POST"])
def pedir_codigo():
    """Segundo paso del ingreso: la clave ya fue correcta; falta el código del celular."""
    from .auth import INTENTOS_MAXIMOS, MINUTOS_BLOQUEO
    from datetime import timedelta

    uid = session.get("2fa_uid")
    u = db.session.get(User, uid) if uid else None
    if not u or not u.activo or ahora().timestamp() - session.get("2fa_desde", 0) > 300:
        session.pop("2fa_uid", None)
        flash("Vuelva a ingresar su usuario y clave.", "info")
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        paso = verificar(u.totp_secreto, request.form.get("codigo"), u.totp_ultimo_paso)
        if paso:
            session.pop("2fa_uid", None)
            destino = session.pop("2fa_next", None)
            login_user(u)
            u.totp_ultimo_paso, u.ultimo_ingreso, u.intentos_fallidos = paso, ahora(), 0
            auditar("ingreso", "con doble factor", u)
            db.session.commit()
            if u.debe_cambiar_clave:
                return redirect(url_for("auth.cambiar_clave"))
            if destino and destino.startswith("/") and not destino.startswith("//"):
                return redirect(destino)
            return redirect(url_for("main.inicio"))
        u.intentos_fallidos = (u.intentos_fallidos or 0) + 1
        if u.intentos_fallidos >= INTENTOS_MAXIMOS:
            u.bloqueado_hasta = ahora() + timedelta(minutes=MINUTOS_BLOQUEO)
            u.intentos_fallidos = 0
            auditar("Usuario bloqueado", f"{u.usuario}: códigos de doble factor incorrectos", u)
            session.pop("2fa_uid", None)
            db.session.commit()
            flash("Demasiados códigos incorrectos. Usuario bloqueado por unos minutos.", "danger")
            return redirect(url_for("auth.login"))
        db.session.commit()
        flash("Código incorrecto o ya usado. Escriba el código que muestra ahora su app.", "danger")
    return render_template("auth/codigo.html")
