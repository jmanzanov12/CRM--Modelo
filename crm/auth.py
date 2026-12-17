"""Ingreso, salida, cambio de clave y reglas de permisos por rol."""
from datetime import timedelta
from functools import wraps

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import func, or_

from .models import Operacion, User, db
from .utils import ahora, auditar

bp = Blueprint("auth", __name__)


# --------------------------------------------------------------------------
# Permisos
# --------------------------------------------------------------------------
def rol_requerido(*roles):
    """Decorador: solo deja pasar a los roles indicados."""

    def decorador(vista):
        @wraps(vista)
        @login_required
        def envoltura(*args, **kwargs):
            if current_user.rol not in roles:
                abort(403)
            return vista(*args, **kwargs)

        return envoltura

    return decorador


def operaciones_visibles(usuario, query=None):
    """Filtra las operaciones que el usuario puede ver.

    - Administrador y líder: toda la cartera.
    - Jefe de agencia: la cartera de su agencia y la suya.
    - Abogados, empresas, gestores y oficiales: solo lo asignado a ellos.
    """
    q = query if query is not None else Operacion.query
    if usuario.ve_todo:
        return q
    if usuario.rol == "jefe_agencia" and usuario.agencia:
        return q.filter(
            or_(func.lower(Operacion.agencia) == usuario.agencia.lower(), Operacion.asignado_a_id == usuario.id,
                Operacion.corresponsable_id == usuario.id)
        )
    return q.filter(or_(Operacion.asignado_a_id == usuario.id, Operacion.corresponsable_id == usuario.id))


def puede_ver_operacion(usuario, op):
    if usuario.ve_todo or usuario.id in (op.asignado_a_id, op.corresponsable_id):
        return True
    return bool(
        usuario.rol == "jefe_agencia" and usuario.agencia and (op.agencia or "").lower() == usuario.agencia.lower()
    )


def puede_ver_socio(usuario, socio):
    if usuario.ve_todo:
        return True
    return operaciones_visibles(usuario, Operacion.query.filter_by(socio_id=socio.id)).count() > 0


def puede_cargar_cartera(usuario):
    return usuario.rol in ("admin", "lider")


def puede_reasignar(usuario):
    return usuario.rol in ("admin", "lider")


def puede_administrar_usuario(usuario, otro=None, rol=None):
    """El admin administra a todos; el jefe de agencia solo a los oficiales de su agencia."""
    if usuario.rol == "admin":
        return True
    if usuario.rol == "jefe_agencia":
        rol_objetivo = rol or (otro.rol if otro else "oficial")
        if rol_objetivo != "oficial":
            return False
        if otro is not None:
            return (otro.agencia or "").lower() == (usuario.agencia or "").lower()
        return True
    return False


# --------------------------------------------------------------------------
# Vistas
# --------------------------------------------------------------------------
INTENTOS_MAXIMOS = 5
MINUTOS_BLOQUEO = 15


@bp.route("/ingresar", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.inicio"))
    if request.method == "POST":
        usuario = (request.form.get("usuario") or "").strip().lower()
        clave = request.form.get("clave") or ""
        u = User.query.filter(func.lower(User.usuario) == usuario).first()
        if u and u.bloqueado_hasta and u.bloqueado_hasta > ahora():
            minutos = max(1, int((u.bloqueado_hasta - ahora()).total_seconds() // 60) + 1)
            flash(f"Usuario bloqueado por intentos fallidos. Intente en {minutos} minuto(s) o pida al "
                  "administrador que lo desbloquee.", "danger")
            return render_template("auth/login.html"), 429
        if u and u.activo and u.check_password(clave) and u.doble_factor and u.totp_secreto:
            from flask import session

            session["2fa_uid"], session["2fa_desde"] = u.id, ahora().timestamp()
            session["2fa_next"] = request.args.get("next")
            return redirect(url_for("doble_factor.pedir_codigo"))
        if u and u.activo and u.check_password(clave):
            login_user(u)
            u.ultimo_ingreso = ahora()
            u.intentos_fallidos, u.bloqueado_hasta = 0, None
            auditar("ingreso", "", u)
            db.session.commit()
            if u.debe_cambiar_clave:
                flash("Por seguridad, cambie su clave antes de continuar.", "warning")
                return redirect(url_for("auth.cambiar_clave"))
            destino = request.args.get("next")
            if destino and destino.startswith("/") and not destino.startswith("//"):
                return redirect(destino)
            return redirect(url_for("main.inicio"))
        if u:
            u.intentos_fallidos = (u.intentos_fallidos or 0) + 1
            if u.intentos_fallidos >= INTENTOS_MAXIMOS:
                u.bloqueado_hasta = ahora() + timedelta(minutes=MINUTOS_BLOQUEO)
                u.intentos_fallidos = 0
                auditar("Usuario bloqueado", f"{u.usuario}: {INTENTOS_MAXIMOS} intentos fallidos", u)
            db.session.commit()
        flash("Usuario o clave incorrectos, o el usuario está inactivo.", "danger")
    return render_template("auth/login.html")


@bp.route("/salir")
def logout():
    logout_user()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/mi-clave", methods=["GET", "POST"])
@login_required
def cambiar_clave():
    if request.method == "POST":
        actual = request.form.get("actual") or ""
        nueva = request.form.get("nueva") or ""
        repetir = request.form.get("repetir") or ""
        if not current_user.check_password(actual):
            flash("La clave actual no es correcta.", "danger")
        elif len(nueva) < 10 or not any(ch.isdigit() for ch in nueva) or not any(ch.isalpha() for ch in nueva):
            flash("La clave nueva debe tener al menos 10 caracteres, con letras y números.", "danger")
        elif nueva != repetir:
            flash("Las claves nuevas no coinciden.", "danger")
        else:
            current_user.set_password(nueva)
            current_user.debe_cambiar_clave = False
            auditar("cambio_clave")
            db.session.commit()
            flash("Clave actualizada.", "success")
            return redirect(url_for("main.inicio"))
    return render_template("auth/cambiar_clave.html")
