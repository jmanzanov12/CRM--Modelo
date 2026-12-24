"""Varios teléfonos, correos y direcciones por socio, cada uno con la causa por la que se agregó.

- Nada se borra: un dato que ya no sirve se «da de baja» con su causa y queda en el historial.
- El dato marcado como principal se copia a la ficha del socio (celular, teléfono, correo o dirección),
  y el anterior se conserva en la lista. Las cargas del core ya no lo sobrescriben.
- Solo se registran medios del socio, su codeudor o su garante: la norma de datos crediticios
  (SPDP-SPD-2026-0052-R) prohíbe usar datos de familiares o terceros para cobrar.
- Los avisos y gestiones automáticas usan solo datos del titular, activos y entregados para avisos.
"""
import re

from flask import Blueprint, abort, flash, redirect, request, url_for
from flask_login import current_user, login_required

from .auth import operaciones_visibles, puede_ver_socio
from .models import ContactoSocio, Socio, db
from .servicios import TIPO_ACTUALIZACION_DATOS, registrar_gestion
from .utils import ahora, auditar

bp = Blueprint("contactos", __name__)

TIPOS = {
    "celular": "Celular",
    "telefono": "Teléfono fijo",
    "correo": "Correo electrónico",
    "direccion": "Dirección de domicilio",
    "direccion_trabajo": "Dirección de trabajo",
}
CAMPO_SOCIO = {"celular": "celular", "telefono": "telefono", "correo": "email", "direccion": "direccion",
               "direccion_trabajo": "direccion_trabajo"}
PERTENECE = {"titular": "Socio (titular)", "codeudor": "Codeudor", "garante": "Garante"}
CAUSAS_SUGERIDAS = [
    "El socio entregó un número nuevo",
    "El número registrado no existe o está equivocado",
    "No contesta en el número registrado",
    "El socio cambió de domicilio",
    "El socio cambió de trabajo",
    "Dato obtenido en visita de campo",
    "Dato actualizado en oficina",
    "Dato del codeudor o garante",
]
CAUSAS_BAJA = ["Número equivocado o no existe", "Ya no pertenece al socio", "El socio pidió no usarlo",
               "Dirección incorrecta", "Correo rebotado"]
_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _solo_digitos(texto):
    return "".join(ch for ch in (texto or "") if ch.isdigit())


def normalizar(tipo, valor):
    """Devuelve el valor limpio o lanza ValueError con un mensaje claro."""
    valor = " ".join((valor or "").split())
    if not valor:
        raise ValueError("Escriba el dato.")
    if tipo in ("celular", "telefono"):
        num = _solo_digitos(valor)
        if valor.strip().startswith("+"):
            num = "+" + num
        if not 7 <= len(num.lstrip("+")) <= 15:
            raise ValueError("El número debe tener entre 7 y 15 dígitos.")
        if tipo == "celular" and num.startswith("0") and not (len(num) == 10 and num.startswith("09")):
            raise ValueError("Un celular de Ecuador tiene 10 dígitos y empieza con 09.")
        return num
    if tipo == "correo":
        valor = valor.lower()
        if not _CORREO.match(valor):
            raise ValueError("El correo no es válido.")
        return valor[:150]
    if tipo in ("direccion", "direccion_trabajo"):
        if len(valor) < 5:
            raise ValueError("Escriba la dirección completa.")
        return valor[:300]
    raise ValueError("Tipo de dato no válido.")


def _mismo(tipo, a, b):
    if tipo in ("celular", "telefono"):
        return _solo_digitos(a)[-9:] == _solo_digitos(b)[-9:] and bool(_solo_digitos(a))
    return (a or "").strip().lower() == (b or "").strip().lower()


def lista(socio):
    """Todos los datos del socio (activos primero), incluido el que vino de la carga del core."""
    registrados = ContactoSocio.query.filter_by(socio_id=socio.id).order_by(
        ContactoSocio.activo.desc(), ContactoSocio.principal.desc(), ContactoSocio.creado.desc()).all()
    filas = []
    for tipo, campo in CAMPO_SOCIO.items():
        valor = getattr(socio, campo)
        if valor and not any(c.tipo == tipo and _mismo(tipo, c.valor, valor) for c in registrados):
            filas.append({"id": None, "tipo": tipo, "valor": valor, "pertenece": "titular", "principal": True,
                          "activo": True, "causa": "Dato de la carga de cartera o del registro inicial",
                          "fuente": "carga", "creado": socio.creado, "usuario": None, "etiqueta": None,
                          "autorizado_avisos": True, "fecha_baja": None, "causa_baja": None})
    for c in registrados:
        filas.append({"id": c.id, "tipo": c.tipo, "valor": c.valor, "pertenece": c.pertenece or "titular",
                      "principal": bool(c.principal and c.activo), "activo": c.activo, "causa": c.causa,
                      "fuente": c.fuente, "creado": c.creado, "usuario": c.usuario, "etiqueta": c.etiqueta,
                      "autorizado_avisos": c.autorizado_avisos, "fecha_baja": c.fecha_baja,
                      "causa_baja": c.causa_baja})
    orden = list(TIPOS)
    filas.sort(key=lambda f: (not f["activo"], orden.index(f["tipo"]) if f["tipo"] in orden else 9, not f["principal"]))
    return filas


def dados_de_baja(socio, tipo):
    return [c.valor for c in ContactoSocio.query.filter_by(socio_id=socio.id, tipo=tipo, activo=False)]


def para_avisos(socio, tipos):
    """Datos del titular que se pueden usar para avisos y gestiones automáticas, en orden de preferencia:
    primero el principal de la ficha, luego los demás activos y entregados para avisos (los más nuevos antes)."""
    resultado = []
    for tipo in tipos:
        baja = dados_de_baja(socio, tipo)
        principal = getattr(socio, CAMPO_SOCIO[tipo])
        if principal and not any(_mismo(tipo, principal, b) for b in baja):
            resultado.append((tipo, principal))
        otros = ContactoSocio.query.filter_by(socio_id=socio.id, tipo=tipo, activo=True, pertenece="titular",
                                              autorizado_avisos=True).order_by(ContactoSocio.principal.desc(),
                                                                               ContactoSocio.creado.desc())
        for c in otros:
            if not any(_mismo(tipo, c.valor, v) for _, v in resultado):
                resultado.append((tipo, c.valor))
    return resultado


# Notificaciones automáticas: a qué dato van, por medio. Vacío = automático (el principal y, si no sirve, otro).
AVISOS = {
    "correo": ("aviso_correo", ["correo"], "Correo"),
    "mensaje": ("aviso_celular", ["celular"], "WhatsApp y SMS"),
    "llamada": ("aviso_llamada", ["celular", "telefono"], "Llamada (bot)"),
}
MEDIO_AVISO = {"correo": "correo", "whatsapp": "mensaje", "sms": "mensaje", "llamada": "llamada"}


def _valido(tipo_aviso, valor):
    if tipo_aviso == "correo":
        return bool(valor and _CORREO.match(valor.strip()))
    num = _solo_digitos(valor)
    if tipo_aviso == "mensaje":  # celular: 09… de Ecuador o número internacional
        return (len(num) == 10 and num.startswith("09")) or (len(num) >= 11 and not num.startswith("0"))
    return len(num) >= 9


def destino_aviso(socio, canal):
    """(valor, elegido) al que se envía la notificación automática del canal; (None, False) si no hay."""
    tipo_aviso = MEDIO_AVISO[canal]
    campo, tipos, _ = AVISOS[tipo_aviso]
    elegido = getattr(socio, campo)
    if elegido:
        baja = [v for t in tipos for v in dados_de_baja(socio, t)]
        if not any(_mismo(tipos[0], elegido, b) for b in baja) and _valido(tipo_aviso, elegido):
            return elegido, True
    for _, valor in para_avisos(socio, tipos):
        if _valido(tipo_aviso, valor):
            return valor, False
    return None, False


def destinos_de_avisos(socio):
    """Para la ficha: {medio: {"valor", "elegido", "nombre", "opciones"}}."""
    filas = [f for f in lista(socio) if f["activo"] and f["pertenece"] == "titular"]
    resultado = {}
    for medio, (campo, tipos, nombre) in AVISOS.items():
        valor, elegido = destino_aviso(socio, {"correo": "correo", "mensaje": "whatsapp", "llamada": "llamada"}[medio])
        resultado[medio] = {"valor": valor, "elegido": elegido, "nombre": nombre, "campo": campo,
                            "opciones": [f for f in filas if f["tipo"] in tipos and _valido(medio, f["valor"])]}
    return resultado


def agregar(socio, tipo, valor, causa, usuario, pertenece="titular", etiqueta=None, principal=False,
            autorizado_avisos=True, fuente="usuario", registrar=True):
    """Registra un dato nuevo del socio. Devuelve el ContactoSocio. Lanza ValueError si algo falta."""
    if tipo not in TIPOS:
        raise ValueError("Elija qué dato va a agregar.")
    if pertenece not in PERTENECE:
        raise ValueError("Solo se registran datos del socio, su codeudor o su garante (no de terceros).")
    causa = " ".join((causa or "").split())
    if len(causa) < 4:
        raise ValueError("Escriba la causa por la que agrega este dato.")
    valor = normalizar(tipo, valor)
    for c in ContactoSocio.query.filter_by(socio_id=socio.id, tipo=tipo, activo=True):
        if _mismo(tipo, c.valor, valor):
            raise ValueError(f"Ese {TIPOS[tipo].lower()} ya está registrado.")
    campo = CAMPO_SOCIO[tipo]
    anterior = getattr(socio, campo)
    if anterior and _mismo(tipo, anterior, valor) and pertenece == "titular":
        raise ValueError(f"Ese {TIPOS[tipo].lower()} ya es el principal del socio.")
    # Sin dato principal del titular: el nuevo pasa a ser el principal.
    principal = pertenece == "titular" and (principal or not anterior)
    if principal:
        for otro in ContactoSocio.query.filter_by(socio_id=socio.id, tipo=tipo, principal=True):
            otro.principal = False
        if anterior and not _mismo(tipo, anterior, valor) and not any(
                _mismo(tipo, x.valor, anterior) for x in ContactoSocio.query.filter_by(socio_id=socio.id, tipo=tipo)):
            # El dato que venía de la carga se conserva en la lista antes de reemplazarlo.
            db.session.add(ContactoSocio(socio_id=socio.id, tipo=tipo, valor=anterior, pertenece="titular",
                                         causa="Dato anterior (de la carga o registro inicial)", fuente="anterior",
                                         usuario_id=usuario.id if usuario else None))
        setattr(socio, campo, valor)
        socio.fecha_actualizacion_datos = ahora()
    c = ContactoSocio(socio_id=socio.id, tipo=tipo, valor=valor, pertenece=pertenece, causa=causa[:500],
                      etiqueta=(etiqueta or "").strip()[:80] or None, principal=principal,
                      autorizado_avisos=bool(autorizado_avisos) and pertenece == "titular",
                      fuente=fuente, usuario_id=usuario.id if usuario else None)
    db.session.add(c)
    if registrar and usuario:
        _gestion(socio, usuario, f"Nuevo {TIPOS[tipo].lower()}: {valor}"
                 + (f" ({PERTENECE[pertenece].lower()})" if pertenece != "titular" else "")
                 + (" · principal" if principal else "") + f"\nCausa: {causa}")
    return c


def dar_de_baja(contacto, causa, usuario):
    causa = " ".join((causa or "").split())
    if len(causa) < 4:
        raise ValueError("Escriba la causa por la que este dato ya no sirve.")
    if not contacto.activo:
        raise ValueError("Ese dato ya estaba dado de baja.")
    socio = contacto.socio
    contacto.activo, contacto.fecha_baja, contacto.causa_baja = False, ahora(), causa[:500]
    contacto.usuario_baja_id = usuario.id if usuario else None
    for campo_aviso, tipos_aviso, _ in AVISOS.values():
        if contacto.tipo in tipos_aviso and _mismo(contacto.tipo, getattr(socio, campo_aviso), contacto.valor):
            setattr(socio, campo_aviso, None)  # vuelve a automático
    campo = CAMPO_SOCIO[contacto.tipo]
    if contacto.pertenece == "titular" and _mismo(contacto.tipo, getattr(socio, campo), contacto.valor):
        # Pasa a principal el dato activo más reciente del mismo tipo (si hay).
        otro = ContactoSocio.query.filter(ContactoSocio.socio_id == socio.id, ContactoSocio.tipo == contacto.tipo,
                                          ContactoSocio.activo.is_(True), ContactoSocio.id != contacto.id,
                                          ContactoSocio.pertenece == "titular").order_by(
            ContactoSocio.creado.desc()).first()
        contacto.principal = False
        setattr(socio, campo, otro.valor if otro else None)
        if otro:
            otro.principal = True
        socio.fecha_actualizacion_datos = ahora()
    _gestion(socio, usuario, f"Dado de baja {TIPOS[contacto.tipo].lower()}: {contacto.valor}\nCausa: {causa}")


def baja_de_dato_de_carga(socio, tipo, causa, usuario):
    """Da de baja el dato principal que vino del core (aún no está en la lista)."""
    valor = getattr(socio, CAMPO_SOCIO[tipo])
    if not valor:
        raise ValueError("No hay dato que dar de baja.")
    c = ContactoSocio(socio_id=socio.id, tipo=tipo, valor=valor, pertenece="titular", principal=True,
                      causa="Dato de la carga de cartera o del registro inicial", fuente="anterior",
                      usuario_id=usuario.id if usuario else None)
    db.session.add(c)
    db.session.flush()
    dar_de_baja(c, causa, usuario)


def _gestion(socio, usuario, texto):
    op = operaciones_visibles(usuario, socio.operaciones.filter_by(estado="activa")).first() \
        or socio.operaciones.order_by(db.text("id desc")).first()
    if op:
        registrar_gestion(op, usuario, categoria="prejudicial", tipo=TIPO_ACTUALIZACION_DATOS,
                          resultado="Información nueva", observacion=texto[:4000])
    auditar("Datos de contacto", f"{socio.cedula}: {texto.splitlines()[0]}")


# --------------------------------------------------------------------------
# Pantallas (desde la ficha del socio)
# --------------------------------------------------------------------------
def _socio(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    return socio


@bp.route("/socio/<int:socio_id>/contacto", methods=["POST"])
@login_required
def nuevo(socio_id):
    socio = _socio(socio_id)
    try:
        agregar(socio, request.form.get("tipo"), request.form.get("valor"), request.form.get("causa"), current_user,
                pertenece=request.form.get("pertenece") or "titular", etiqueta=request.form.get("etiqueta"),
                principal=bool(request.form.get("principal")),
                autorizado_avisos=bool(request.form.get("autorizado_avisos")),
                fuente="movil" if request.form.get("desde_movil") else "usuario")
        db.session.commit()
        flash("Dato agregado. Queda en la lista de contactos y en el historial del socio.", "success")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#contactos")


@bp.route("/socio/<int:socio_id>/contacto/baja", methods=["POST"])
@login_required
def baja(socio_id):
    socio = _socio(socio_id)
    try:
        cid = request.form.get("contacto_id", type=int)
        if cid:
            c = db.get_or_404(ContactoSocio, cid)
            if c.socio_id != socio.id:
                abort(404)
            dar_de_baja(c, request.form.get("causa"), current_user)
        else:
            baja_de_dato_de_carga(socio, request.form.get("tipo"), request.form.get("causa"), current_user)
        db.session.commit()
        flash("Dato dado de baja. No se borra: queda en el historial con su causa.", "success")
    except (ValueError, KeyError) as exc:
        db.session.rollback()
        flash(str(exc) if isinstance(exc, ValueError) else "Dato no válido.", "danger")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#contactos")


@bp.route("/socio/<int:socio_id>/contacto/<int:contacto_id>/principal", methods=["POST"])
@login_required
def hacer_principal(socio_id, contacto_id):
    socio = _socio(socio_id)
    c = db.get_or_404(ContactoSocio, contacto_id)
    if c.socio_id != socio.id or not c.activo or c.pertenece != "titular":
        abort(404)
    campo = CAMPO_SOCIO[c.tipo]
    anterior = getattr(socio, campo)
    for otro in ContactoSocio.query.filter_by(socio_id=socio.id, tipo=c.tipo, principal=True):
        otro.principal = False
    if anterior and not any(_mismo(c.tipo, x.valor, anterior)
                            for x in ContactoSocio.query.filter_by(socio_id=socio.id, tipo=c.tipo)):
        db.session.add(ContactoSocio(socio_id=socio.id, tipo=c.tipo, valor=anterior, pertenece="titular",
                                     causa="Dato anterior (de la carga o registro inicial)", fuente="anterior",
                                     usuario_id=current_user.id))
    c.principal = True
    setattr(socio, campo, c.valor)
    socio.fecha_actualizacion_datos = ahora()
    _gestion(socio, current_user, f"Principal: {TIPOS[c.tipo].lower()} {c.valor} (antes {anterior or 'vacío'})")
    db.session.commit()
    flash(f"{TIPOS[c.tipo]} principal actualizado.", "success")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#contactos")


@bp.route("/socio/<int:socio_id>/notificaciones", methods=["POST"])
@login_required
def elegir_destinos(socio_id):
    """Elige a qué correo, celular (WhatsApp y SMS) y teléfono (llamada) van las notificaciones automáticas."""
    socio = _socio(socio_id)
    opciones = destinos_de_avisos(socio)
    cambios = []
    for medio, (campo, tipos, nombre) in AVISOS.items():
        nuevo = (request.form.get(campo) or "").strip() or None
        if nuevo and not any(f["valor"] == nuevo for f in opciones[medio]["opciones"]):
            flash(f"{nombre}: elija uno de los datos registrados del socio.", "danger")
            return redirect(url_for("main.ficha", socio_id=socio.id) + "#contactos")
        if nuevo != getattr(socio, campo):
            setattr(socio, campo, nuevo)
            cambios.append(f"{nombre}: {nuevo or 'automático (el principal)'}")
            if nuevo:  # elegido para avisos = entregado para avisos
                for c in ContactoSocio.query.filter_by(socio_id=socio.id, activo=True, pertenece="titular"):
                    if c.tipo in tipos and _mismo(c.tipo, c.valor, nuevo):
                        c.autorizado_avisos = True
    if cambios:
        _gestion(socio, current_user, "Notificaciones automáticas al socio\n" + "\n".join(cambios))
        db.session.commit()
        flash("Datos para las notificaciones automáticas actualizados.", "success")
    else:
        flash("No hubo cambios.", "info")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#contactos")
