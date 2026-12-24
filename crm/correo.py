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
  CRM_URL_PUBLICA (para los enlaces), CRM_CORREO_COPIA (correos que reciben copia del resumen).
Sin MAIL_SERVER el sistema funciona igual y los avisos quedan registrados como "no configurado".
"""
import smtplib
import threading
import time
from collections import defaultdict
from datetime import timedelta
from email.message import EmailMessage
from html import escape

from flask import current_app

from .models import Acuerdo, CuotaAcuerdo, EnvioCorreo, Gestion, Operacion, User, db
from .utils import ahora, dinero, fecha_txt, hoy


# --------------------------------------------------------------------------
# Envío
# --------------------------------------------------------------------------
def correo_configurado():
    return bool(current_app.config.get("MAIL_SERVER"))


def enviar(destinatarios, asunto, html, tipo, clave=None, usuario=None):
    """Envía un correo y lo registra. Devuelve el registro EnvioCorreo."""
    if destinatarios is None:
        destinatarios = []
    elif isinstance(destinatarios, str):
        destinatarios = [destinatarios]
    destinatarios = [d.strip() for d in destinatarios if d and d.strip()]
    reg = EnvioCorreo(usuario_id=usuario.id if usuario else None, destinatario=", ".join(destinatarios)[:300],
                      asunto=asunto[:300], tipo=tipo, clave=clave)
    db.session.add(reg)
    cfg = current_app.config
    if not destinatarios:
        reg.estado, reg.detalle = "sin_correo", "El usuario no tiene correo registrado."
    elif cfg.get("MAIL_SUPPRESS_SEND"):  # pruebas automáticas
        current_app.extensions.setdefault("correos_enviados", []).append(
            {"para": destinatarios, "asunto": asunto, "html": html})
        reg.estado = "enviado"
    elif not correo_configurado():
        reg.estado, reg.detalle = "no_configurado", "Configure MAIL_SERVER en el archivo .env."
    else:
        msg = EmailMessage()
        msg["Subject"] = asunto
        msg["From"] = cfg.get("MAIL_FROM") or cfg.get("MAIL_USERNAME")
        msg["To"] = ", ".join(destinatarios)
        msg.set_content("Abra este correo en un programa que muestre HTML.")
        msg.add_alternative(html, subtype="html")
        try:
            clase = smtplib.SMTP_SSL if cfg.get("MAIL_USE_SSL") else smtplib.SMTP
            with clase(cfg["MAIL_SERVER"], cfg.get("MAIL_PORT", 587), timeout=30) as smtp:
                if cfg.get("MAIL_USE_TLS") and not cfg.get("MAIL_USE_SSL"):
                    smtp.starttls()
                if cfg.get("MAIL_USERNAME"):
                    smtp.login(cfg["MAIL_USERNAME"], cfg.get("MAIL_PASSWORD") or "")
                smtp.send_message(msg)
            reg.estado = "enviado"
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
