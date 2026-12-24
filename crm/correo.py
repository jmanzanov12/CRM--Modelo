"""Alertas por correo electrónico.

Cada día, a la hora configurada (CRM_HORA_CORREOS, por defecto 07:00), el sistema envía a cada
responsable su "agenda de cobranza": cuotas de acuerdos y actas que vencen pronto, que vencen hoy
o que ya vencieron, promesas de pago del día y próximas acciones. El correo va siempre al
responsable ACTUAL de la operación, así que si se reasigna el caso, las alertas llegan al nuevo.
Los administradores reciben además un resumen general.

También se avisa al momento cuando:
  * se registra o modifica un acuerdo/acta en un caso (si lo hizo otra persona que el responsable);
  * se reasignan casos a un usuario.

Configuración (archivo .env):
  MAIL_SERVER, MAIL_PORT, MAIL_USERNAME, MAIL_PASSWORD, MAIL_USE_TLS, MAIL_USE_SSL, MAIL_FROM,
  CRM_REMITENTE_USUARIO=0 (opcional: los avisos al socio salen siempre de la cuenta general),
  CRM_URL_PUBLICA (para los enlaces), CRM_CORREO_COPIA (correos que reciben copia del resumen).

Correo institucional: cada usuario tiene el suyo. Ahí recibe sus alertas y en su nombre salen los avisos al socio
(las respuestas le llegan a él). Para que el correo salga DESDE esa dirección, sistemas debe autorizar a la cuenta
MAIL_USERNAME a «enviar como» sus usuarios; si el servidor no lo permite, sale de la cuenta general con el nombre del
usuario y su dirección para responder.

Sin MAIL_SERVER el sistema funciona igual y los avisos quedan registrados como "no configurado".
"""
import re
import smtplib
import threading
import time
from collections import defaultdict
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from html import escape

from flask import current_app

from .models import Acuerdo, CuotaAcuerdo, EnvioCorreo, Gestion, Operacion, User, db
from .utils import ahora, dinero, fecha_txt, hoy


# --------------------------------------------------------------------------
# Envío
# --------------------------------------------------------------------------
def correo_configurado():
    return bool(current_app.config.get("MAIL_SERVER"))


def correo_valido(correo):
    return bool(re.fullmatch(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[A-Za-z]{2,}", correo or ""))


DOMINIOS_PERSONALES = {"gmail.com", "hotmail.com", "outlook.com", "outlook.es", "hotmail.es", "yahoo.com", "yahoo.es",
                       "live.com", "icloud.com"}


def es_correo_personal(correo):
    return (correo or "").rsplit("@", 1)[-1].lower() in DOMINIOS_PERSONALES


def remitente_de(op, usuario=None):
    """Usuario en cuyo nombre sale un aviso al socio: quien lo envía o el responsable del caso."""
    for u in (usuario, op.asignado_a if op else None, op.corresponsable if op else None):
        if u and u.activo and correo_valido(u.email):
            return u
    return None


def _linea_nombre(texto):
    return " ".join((texto or "").split())


def _cabeceras_remitente(remitente, como_usuario=True):
    """{From, Sender, Reply-To}. El correo sale desde la dirección institucional del usuario si es del mismo dominio
    que la cuenta del CRM; si no, de la cuenta general con su nombre. Las respuestas siempre le llegan a él."""
    cfg = current_app.config
    general = cfg.get("MAIL_FROM") or cfg.get("MAIL_USERNAME") or ""
    if not remitente:
        return {"From": general}
    cuenta = parseaddr(general)[1]
    nombre = _linea_nombre(" - ".join(x for x in (remitente.nombre, cfg.get("NOMBRE_INSTITUCION")) if x))
    mismo = correo_valido(cuenta) and cuenta.rsplit("@", 1)[-1].lower() == remitente.email.rsplit("@", 1)[-1].lower()
    if como_usuario and mismo and cfg.get("REMITENTE_USUARIO", True):
        return {"From": formataddr((nombre, remitente.email)), "Sender": cuenta, "Reply-To": remitente.email}
    return {"From": formataddr((nombre, cuenta)), "Reply-To": remitente.email}


def _enviar_smtp(destinatarios, asunto, html, cabeceras):
    cfg = current_app.config
    msg = EmailMessage()
    msg["Subject"] = _linea_nombre(asunto)
    msg["To"] = ", ".join(destinatarios)
    for k, v in cabeceras.items():
        msg[k] = v
    msg.set_content("Abra este correo en un programa que muestre HTML.")
    msg.add_alternative(html, subtype="html")
    clase = smtplib.SMTP_SSL if cfg.get("MAIL_USE_SSL") else smtplib.SMTP
    with clase(cfg["MAIL_SERVER"], cfg.get("MAIL_PORT", 587), timeout=30) as smtp:
        if cfg.get("MAIL_USE_TLS") and not cfg.get("MAIL_USE_SSL"):
            smtp.starttls()
        if cfg.get("MAIL_USERNAME"):
            smtp.login(cfg["MAIL_USERNAME"], cfg.get("MAIL_PASSWORD") or "")
        smtp.send_message(msg)


def enviar(destinatarios, asunto, html, tipo, clave=None, usuario=None, remitente=None):
    """Envía un correo y lo registra. Devuelve el registro EnvioCorreo. `remitente` es el usuario en cuyo nombre sale
    (avisos al socio); sin él, sale de la cuenta general del CRM."""
    if remitente is not None and not correo_valido(remitente.email):
        remitente = None
    if destinatarios is None:
        destinatarios = []
    elif isinstance(destinatarios, str):
        destinatarios = [destinatarios]
    destinatarios = [d.strip() for d in destinatarios if d and d.strip()]
    reg = EnvioCorreo(usuario_id=usuario.id if usuario else None, destinatario=", ".join(destinatarios)[:300],
                      asunto=asunto[:300], tipo=tipo, clave=clave,
                      remitente=remitente.email if remitente else None)
    db.session.add(reg)
    cfg = current_app.config
    if not destinatarios:
        reg.estado, reg.detalle = "sin_correo", "El usuario no tiene correo registrado."
    elif cfg.get("MAIL_SUPPRESS_SEND"):  # pruebas automáticas
        current_app.extensions.setdefault("correos_enviados", []).append(
            {"para": destinatarios, "asunto": asunto, "html": html, **_cabeceras_remitente(remitente)})
        reg.estado = "enviado"
    elif not correo_configurado():
        reg.estado, reg.detalle = "no_configurado", "Configure MAIL_SERVER en el archivo .env."
    else:
        # Si el servidor rechazó hace poco enviar como este usuario, se va directo a la cuenta general.
        rechazados = current_app.extensions.setdefault("remitentes_rechazados", {})
        directo = remitente is not None and rechazados.get(remitente.email, 0) > time.time() - 3600
        try:
            cabeceras = _cabeceras_remitente(remitente, como_usuario=not directo)
            try:
                _enviar_smtp(destinatarios, asunto, html, cabeceras)
            except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
                if "Sender" not in cabeceras:
                    raise
                rechazados[remitente.email] = time.time()
                directo = True
                _enviar_smtp(destinatarios, asunto, html, _cabeceras_remitente(remitente, como_usuario=False))
            reg.estado = "enviado"
            if directo:
                reg.detalle = ("Salió de la cuenta general: el servidor de correo no autoriza al CRM a enviar como "
                               f"{remitente.email}. Las respuestas le llegan a esa dirección.")
        except Exception as exc:  # se registra el error para revisarlo en Administración > Correos
            reg.estado, reg.detalle = "error", str(exc)[:500]
    return reg


def _url(ruta):
    base = (current_app.config.get("URL_PUBLICA") or "").rstrip("/")
    return f"{base}{ruta}" if base else ruta


def _plantilla(titulo, intro, secciones):
    """secciones = [(título, encabezados, filas)]; filas con celdas de texto (ya escapadas o simples)."""
    partes = [f"<div style='font-family:Arial,sans-serif;font-size:14px;color:#222;max-width:760px'>"
              f"<h2 style='color:#1f4e79;margin-bottom:4px'>{escape(titulo)}</h2>"
              f"<p style='color:#555;margin-top:0'>{intro}</p>"]
    for sub, enc, filas in secciones:
        if not filas:
            continue
        partes.append(f"<h3 style='margin:18px 0 6px;font-size:15px'>{escape(sub)} ({len(filas)})</h3>"
                      "<table style='border-collapse:collapse;width:100%;font-size:13px'><tr>")
        partes += [f"<th style='text-align:left;background:#1f4e79;color:#fff;padding:6px'>{escape(e)}</th>"
                   for e in enc]
        partes.append("</tr>")
        for i, fila in enumerate(filas):
            fondo = "#f4f6f9" if i % 2 else "#fff"
            partes.append(f"<tr style='background:{fondo}'>" + "".join(
                f"<td style='padding:6px;border-bottom:1px solid #e5e5e5'>{c}</td>" for c in fila) + "</tr>")
        partes.append("</table>")
    partes.append(f"<p style='color:#888;font-size:12px;margin-top:24px'>{escape(current_app.config.get('MARCA', 'ManzCore 360'))} · "
                  f"{escape(current_app.config.get('NOMBRE_INSTITUCION', ''))}. "
                  "Este aviso se envía automáticamente.</p></div>")
    return "".join(partes)


def _enlace_socio(socio):
    return f"<a href='{_url(f'/socio/{socio.id}')}'>{escape(socio.nombre)}</a><br><small>{socio.cedula}</small>"


# --------------------------------------------------------------------------
# Avisos inmediatos
# --------------------------------------------------------------------------
def notificar_acuerdo(acuerdo, autor, modificado=False):
    """Avisa al responsable del caso cuando otra persona registra o cambia un acuerdo."""
    op = acuerdo.operacion
    responsable = op.asignado_a
    if not responsable or responsable.id == autor.id:
        return None
    filas = [[escape(c.nombre), fecha_txt(c.fecha_vencimiento), dinero(c.monto)] for c in acuerdo.cuotas
             if not c.pagada]
    accion = "modificó el plan de pagos de" if modificado else "registró"
    html = _plantilla(
        f"{acuerdo.tipo_nombre} de uno de sus socios/clientes",
        f"{escape(autor.nombre)} {accion} un(a) {acuerdo.tipo_nombre.lower()} para "
        f"{_enlace_socio(acuerdo.socio)} (operación {escape(op.numero)}) por {dinero(acuerdo.monto_total)}. "
        "Recibirá un recordatorio antes de cada fecha de pago.",
        [("Pagos programados", ["Concepto", "Fecha", "Valor"], filas)],
    )
    return enviar(responsable.email, f"{acuerdo.tipo_nombre}: {acuerdo.socio.nombre}", html, "acuerdo",
                  usuario=responsable)


def notificar_reasignacion(usuario, operaciones, autor):
    """Avisa al usuario que recibió casos reasignados, indicando cuáles tienen acuerdo vigente."""
    if not operaciones or usuario.id == autor.id:
        return None
    con_acuerdo = {a.operacion_id: a for a in Acuerdo.query.filter(
        Acuerdo.operacion_id.in_([o.id for o in operaciones]), Acuerdo.estado == "vigente")}
    filas = []
    for op in operaciones:
        a = con_acuerdo.get(op.id)
        prox = a.proxima_cuota if a else None
        filas.append([_enlace_socio(op.socio), escape(op.numero), op.tipo_nombre, dinero(op.saldo_total),
                      (f"Sí · próximo pago {fecha_txt(prox.fecha_vencimiento)} por {dinero(prox.pendiente)}"
                       if prox else ("Sí" if a else "No"))])
    html = _plantilla("Se le asignaron socios/clientes", f"{escape(autor.nombre)} le asignó {len(operaciones)} operación(es). "
                      "Desde hoy recibirá las alertas de pago de estos socios/clientes.",
                      [("Socios/clientes asignados", ["Socio", "Operación", "Cartera", "Saldo", "Acuerdo vigente"], filas)])
    reg = enviar(usuario.email, f"Nuevos socios/clientes asignados ({len(operaciones)} operación(es))", html, "reasignacion", usuario=usuario)
    db.session.commit()
    return reg


# --------------------------------------------------------------------------
# Agenda diaria
# --------------------------------------------------------------------------
def pendientes_del_dia(fecha=None):
    """Arma, por responsable, lo que debe atender: cuotas por vencer/hoy/vencidas, promesas y acciones."""
    fecha = fecha or hoy()
    aviso = current_app.config.get("DIAS_AVISO_CUOTA", 3)
    por_usuario = defaultdict(lambda: {"por_vencer": [], "hoy": [], "vencidas": [], "promesas": [], "acciones": []})
    cuotas = (CuotaAcuerdo.query.join(Acuerdo).join(Operacion, Acuerdo.operacion_id == Operacion.id)
              .filter(Acuerdo.estado == "vigente", Operacion.estado == "activa",
                      CuotaAcuerdo.fecha_vencimiento <= fecha + timedelta(days=aviso),
                      db.func.coalesce(CuotaAcuerdo.monto_pagado, 0) < CuotaAcuerdo.monto)
              .order_by(CuotaAcuerdo.fecha_vencimiento))
    for c in cuotas:
        op = c.acuerdo.operacion
        clave = "hoy" if c.fecha_vencimiento == fecha else ("vencidas" if c.fecha_vencimiento < fecha else "por_vencer")
        por_usuario[op.asignado_a_id][clave].append(c)
    ultimas = db.session.query(db.func.max(Gestion.id)).group_by(Gestion.operacion_id).subquery()
    for g in Gestion.query.join(Operacion, Gestion.operacion_id == Operacion.id).filter(
            Gestion.id.in_(db.session.query(ultimas)), Operacion.estado == "activa"):
        if g.fecha_promesa == fecha:
            por_usuario[g.operacion.asignado_a_id]["promesas"].append(g)
        if g.fecha_proxima_accion and g.fecha_proxima_accion <= fecha:
            por_usuario[g.operacion.asignado_a_id]["acciones"].append(g)
    return por_usuario


def _secciones(datos, con_responsable=False):
    def cuota(c):
        a, op = c.acuerdo, c.acuerdo.operacion
        fila = [_enlace_socio(a.socio), escape(op.numero), escape(a.tipo_nombre), escape(c.nombre),
                fecha_txt(c.fecha_vencimiento), dinero(c.pendiente)]
        return fila + ([escape(op.asignado_a.nombre if op.asignado_a else "Sin asignar")] if con_responsable else [])

    def gestion(g, texto):
        fila = [_enlace_socio(g.socio), escape(g.operacion.numero), texto]
        return fila + ([escape(g.operacion.asignado_a.nombre if g.operacion.asignado_a else "Sin asignar")]
                       if con_responsable else [])

    extra = ["Responsable"] if con_responsable else []
    enc_c = ["Socio", "Operación", "Tipo", "Pago", "Fecha", "Valor"] + extra
    return [
        ("Pagos que vencen HOY", enc_c, [cuota(c) for c in datos["hoy"]]),
        ("Pagos vencidos sin cancelar", enc_c, [cuota(c) for c in datos["vencidas"]]),
        ("Pagos próximos a vencer", enc_c, [cuota(c) for c in datos["por_vencer"]]),
        ("Promesas de pago para hoy", ["Socio", "Operación", "Detalle"] + extra,
         [gestion(g, f"Prometió {dinero(g.monto_promesa or 0)}") for g in datos["promesas"]]),
        ("Acciones de seguimiento pendientes", ["Socio", "Operación", "Detalle"] + extra,
         [gestion(g, f"{fecha_txt(g.fecha_proxima_accion)}: {escape(g.proxima_accion or g.tipo)}")
          for g in datos["acciones"]]),
    ]


def enviar_agenda_diaria(fecha=None, forzar=False):
    """Envía la agenda a cada responsable y el resumen a los administradores. Devuelve un resumen."""
    fecha = fecha or hoy()
    por_usuario = pendientes_del_dia(fecha)
    enviados = errores = sin_correo = 0
    usuarios = {u.id: u for u in User.query.filter(User.id.in_([k for k in por_usuario if k]))}
    for uid, datos in por_usuario.items():
        u = usuarios.get(uid)
        if not u or not u.activo:
            continue
        clave = f"agenda:{uid}:{fecha.isoformat()}"
        if not forzar and EnvioCorreo.query.filter_by(clave=clave, estado="enviado").first():
            continue
        n_hoy, n_venc = len(datos["hoy"]), len(datos["vencidas"])
        html = _plantilla(f"Su agenda de cobranza del {fecha_txt(fecha)}",
                          f"Hola {escape(u.nombre)}: estos son los socios/clientes que requieren su seguimiento hoy.",
                          _secciones(datos))
        asunto = f"Agenda de cobranza {fecha_txt(fecha)}: {n_hoy} pago(s) hoy, {n_venc} vencido(s)"
        reg = enviar(u.email, asunto, html, "agenda_diaria", clave=clave, usuario=u)
        enviados += reg.estado == "enviado"
        errores += reg.estado == "error"
        sin_correo += reg.estado == "sin_correo"
    # Resumen general para administradores (y copias configuradas)
    destinos = [u.email for u in User.query.filter_by(rol="admin", activo=True) if u.email]
    destinos += [c for c in (current_app.config.get("CORREO_COPIA") or "").split(",") if c.strip()]
    clave = f"resumen:{fecha.isoformat()}"
    if destinos and por_usuario and (forzar or not EnvioCorreo.query.filter_by(clave=clave, estado="enviado").first()):
        total = defaultdict(list)
        for datos in por_usuario.values():
            for k, v in datos.items():
                total[k] += v
        html = _plantilla(f"Resumen general de cobranza del {fecha_txt(fecha)}",
                          "Seguimiento de toda la cartera con pagos programados, promesas y acciones pendientes.",
                          _secciones(total, con_responsable=True))
        enviar(destinos, f"Resumen de cobranza {fecha_txt(fecha)}: {len(total['hoy'])} pago(s) hoy, "
                         f"{len(total['vencidas'])} vencido(s)", html, "resumen_admin", clave=clave)
    try:  # abandono (4 y 5 meses), audiencias, plazos y gastos judiciales pendientes
        from .abandono import enviar_alertas_judiciales

        enviados += enviar_alertas_judiciales(fecha)
    except Exception as exc:  # nunca detener la agenda por esto
        current_app.logger.error(f"Error en las alertas judiciales: {exc}")
    try:  # alivios financieros: aviso mensual, antes de concluir y antes de la primera cuota
        from .alivios import enviar_avisos

        enviados += enviar_avisos(fecha)["usuarios"]
    except Exception as exc:  # nunca detener la agenda por esto
        db.session.rollback()
        current_app.logger.error(f"Error en los avisos de alivios financieros: {exc}")
    try:  # reclamos: recordatorios, plazos de cumplimiento y cuotas del acuerdo del reclamo
        from .reclamos import enviar_avisos as avisos_de_reclamos

        enviados += avisos_de_reclamos(fecha)["usuarios"]
    except Exception as exc:  # nunca detener la agenda por esto
        db.session.rollback()
        current_app.logger.error(f"Error en los avisos de reclamos: {exc}")
    try:  # acuerdos: registrado, recordatorio, día del pago e incumplido
        from .avisos_acuerdo import enviar_automaticas as avisos_de_acuerdos

        avisos_de_acuerdos(fecha)
    except Exception as exc:  # nunca detener la agenda por esto
        db.session.rollback()
        current_app.logger.error(f"Error en los avisos de acuerdos al socio: {exc}")
    try:  # meses de gracia: aviso de cada mes y antes de la primera cuota, al socio y al responsable
        from .gracia import enviar_automaticas as avisos_de_gracia

        avisos_de_gracia(fecha)
    except Exception as exc:  # nunca detener la agenda por esto
        db.session.rollback()
        current_app.logger.error(f"Error en los avisos de meses de gracia: {exc}")
    try:  # recordatorios de pago (preventiva) y avisos de mora temprana al socio
        from .notificaciones import enviar_automaticas

        enviar_automaticas(fecha)
    except Exception as exc:  # nunca detener la agenda por esto
        db.session.rollback()
        current_app.logger.error(f"Error en las notificaciones al socio: {exc}")
    db.session.add(EnvioCorreo(tipo="corrida", clave=f"corrida:{fecha.isoformat()}", estado="enviado",
                               asunto="Ejecución de la agenda diaria",
                               detalle=f"{enviados} enviados, {errores} con error, {sin_correo} sin correo"))
    db.session.commit()
    return {"enviados": enviados, "errores": errores, "sin_correo": sin_correo, "responsables": len(por_usuario)}


# --------------------------------------------------------------------------
# Programador (envía la agenda cada día a la hora indicada mientras la aplicación está encendida)
# --------------------------------------------------------------------------
def iniciar_programador(app):
    hora_txt = app.config.get("HORA_CORREOS", "07:00")
    try:
        hh, mm = (int(x) for x in hora_txt.split(":"))
    except ValueError:
        hh, mm = 7, 0

    def ciclo():
        while True:
            try:
                with app.app_context():
                    momento = ahora()
                    if (momento.hour, momento.minute) >= (hh, mm):
                        clave = f"corrida:{momento.date().isoformat()}"
                        if not EnvioCorreo.query.filter_by(clave=clave).first():
                            enviar_agenda_diaria(momento.date())
            except Exception as exc:  # nunca detener el servidor por un error de correo
                app.logger.error(f"Error en la agenda diaria por correo: {exc}")
            try:  # gestión automática diaria (socios que el asesor no gestionó): planifica y envía
                with app.app_context():
                    from .gestion_automatica import ciclo as ciclo_gestion_automatica

                    ciclo_gestion_automatica()
            except Exception as exc:  # nunca detener el servidor por esto
                app.logger.error(f"Error en la gestión automática: {exc}")
            time.sleep(60)

    hilo = threading.Thread(target=ciclo, name="agenda-correos", daemon=True)
    hilo.start()
    return hilo
