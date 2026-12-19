"""Notificaciones automáticas al socio sobre su acuerdo de pago o compromiso.

1. **Acuerdo registrado:** al registrarlo se le avisa que tiene un acuerdo o compromiso de pago, con el
   valor, el número de pagos y el primer pago. Si se registra fuera del horario permitido, sale la mañana
   siguiente (día hábil).
2. **Recordatorio (preventivo):** unos días antes de cada pago (por defecto 3 y 1 día antes).
3. **Día del pago:** el mismo día del vencimiento, «hoy vence su pago».
4. **Acuerdo incumplido:** si un pago vence sin cumplirse, a los días de atraso elegidos (por defecto 1 y 5),
   con el valor no cumplido **y el saldo total de la deuda**.

Respetan la norma de contacto (horario, una gestión diaria por medio, medios que el socio entregó y los que
pidió no usar), van al correo y teléfonos elegidos en la ficha para notificaciones y quedan en el historial.
"""
from datetime import timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from .auth import rol_requerido
from .models import Acuerdo, Configuracion, CuotaAcuerdo, Notificacion, Operacion, db
from .notificaciones import CANALES, _canales, _lista_numeros, config as config_avisos, notificar
from .utils import auditar, dinero, fecha_txt, hoy

bp = Blueprint("avisos_acuerdo", __name__)

TIPOS = {
    "acuerdo_registro": "Acuerdo registrado",
    "acuerdo_preventiva": "Recordatorio de pago del acuerdo",
    "acuerdo_dia": "Hoy vence el pago del acuerdo",
    "acuerdo_incumplido": "Acuerdo incumplido",
}
_FIRMA = " {{institucion}}. Si ya pagó, por favor no considere este mensaje."
_SALUDO = "Buenos días. Le saluda el asistente virtual de {{institucion}}. Este mensaje es para {{nombre}}. "
POR_DEFECTO = {
    "notif_acuerdo_registro_activa": "1",
    "notif_acuerdo_registro_canales": "correo,whatsapp,sms",
    "notif_acuerdo_registro_asunto": "Registramos su {{acuerdo_tipo}}",
    "notif_acuerdo_registro_texto": (
        "Estimado(a) {{nombre}}: registramos su {{acuerdo_tipo}} del crédito {{operacion}} por {{acuerdo_total}}, "
        "en {{numero_pagos}} pago(s). Su primer pago es de {{cuota_valor}} el {{cuota_fecha}}. Le recordaremos cada "
        "fecha de pago. Gracias por su compromiso. {{institucion}}."),
    "notif_acuerdo_registro_guion": (
        _SALUDO + "Registramos su compromiso de pago del crédito, por {{acuerdo_total}}, en {{numero_pagos}} pagos. "
        "Su primer pago es de {{cuota_valor}} el {{cuota_fecha}}. Gracias por su compromiso."),
    "notif_acuerdo_preventiva_activa": "1",
    "notif_acuerdo_preventiva_dias": "3,1",
    "notif_acuerdo_preventiva_canales": "correo,whatsapp,sms",
    "notif_acuerdo_preventiva_asunto": "Recordatorio: el {{cuota_fecha}} vence su pago de {{cuota_valor}}",
    "notif_acuerdo_preventiva_texto": (
        "Estimado(a) {{nombre}}: le recordamos que el {{cuota_fecha}} vence el pago de {{cuota_valor}} de su "
        "{{acuerdo_tipo}} del crédito {{operacion}}. Cumplir su compromiso mantiene vigente el acuerdo." + _FIRMA),
    "notif_acuerdo_preventiva_guion": (
        _SALUDO + "Le recordamos que el {{cuota_fecha}} vence el pago de {{cuota_valor}} de su acuerdo de pago. "
        "Cumplir su compromiso mantiene vigente el acuerdo. Si ya pagó, por favor no considere esta llamada."),
    "notif_acuerdo_dia_activa": "1",
    "notif_acuerdo_dia_canales": "correo,whatsapp,sms",
    "notif_acuerdo_dia_asunto": "Hoy vence su pago de {{cuota_valor}}",
    "notif_acuerdo_dia_texto": (
        "Estimado(a) {{nombre}}: hoy {{cuota_fecha}} vence el pago de {{cuota_valor}} de su {{acuerdo_tipo}} del "
        "crédito {{operacion}}. Por favor realice su pago hoy para cumplir su compromiso." + _FIRMA),
    "notif_acuerdo_dia_guion": (
        _SALUDO + "Hoy vence el pago de {{cuota_valor}} de su acuerdo de pago. Por favor realice su pago hoy para "
        "cumplir su compromiso. Si ya pagó, por favor no considere esta llamada."),
    "notif_acuerdo_incumplido_activa": "1",
    "notif_acuerdo_incumplido_dias": "1,5",
    "notif_acuerdo_incumplido_canales": "correo,whatsapp,sms",
    "notif_acuerdo_incumplido_asunto": "Su {{acuerdo_tipo}} está incumplido",
    "notif_acuerdo_incumplido_texto": (
        "Estimado(a) {{nombre}}: su {{acuerdo_tipo}} del crédito {{operacion}} está incumplido. No registramos el "
        "pago de {{valor_incumplido}} que vencía el {{cuota_fecha}} ({{cuotas_incumplidas}} pago(s) pendiente(s)). "
        "El saldo total de su deuda es {{deuda_total}}. Comuníquese al {{institucion_telefono}} para regularizar "
        "su compromiso." + _FIRMA),
    "notif_acuerdo_incumplido_guion": (
        _SALUDO + "Su acuerdo de pago está incumplido. No registramos el pago de {{valor_incumplido}} que vencía el "
        "{{cuota_fecha}}. El saldo total de su deuda es {{deuda_total}}. Comuníquese al {{institucion_telefono}} "
        "para regularizar su compromiso. Si ya pagó, por favor no considere esta llamada."),
}
CAMPOS = ["nombre", "operacion", "acuerdo_tipo", "acuerdo_total", "numero_pagos", "cuota_valor", "cuota_fecha",
          "valor_incumplido", "cuotas_incumplidas", "saldo_acuerdo", "deuda_total", "saldo_total", "institucion",
          "institucion_telefono"]


def config():
    guardado = {k: v for k, v in Configuracion.valores().items() if k.startswith("notif_acuerdo_") and v is not None}
    return {**config_avisos(), **POR_DEFECTO, **guardado}


def _operacion(acuerdo):
    return acuerdo.operacion or Operacion.query.filter_by(socio_id=acuerdo.socio_id).order_by(Operacion.id).first()


def datos_acuerdo(acuerdo, cuota=None, fecha=None):
    """Campos propios del aviso (se suman a los del caso)."""
    fecha = fecha or hoy()
    pendientes = [c for c in acuerdo.cuotas if not c.pagada]
    vencidas = [c for c in pendientes if c.fecha_vencimiento < fecha]
    cuota = cuota or (vencidas[0] if vencidas else (pendientes[0] if pendientes else None))
    deuda = sum((o.saldo_total or 0) for o in Operacion.query.filter_by(socio_id=acuerdo.socio_id, estado="activa"))
    return {
        "acuerdo_tipo": acuerdo.tipo_nombre.lower() if acuerdo.formalidad_efectiva != "verbal"
        else "compromiso de pago",
        "acuerdo_total": dinero(acuerdo.monto_total), "numero_pagos": len(acuerdo.cuotas),
        "cuota_valor": dinero(cuota.pendiente) if cuota else "", "cuota_fecha": fecha_txt(cuota.fecha_vencimiento)
        if cuota else "",
        "valor_incumplido": dinero(sum(c.pendiente for c in vencidas)), "cuotas_incumplidas": len(vencidas),
        "saldo_acuerdo": dinero(acuerdo.saldo), "deuda_total": dinero(deuda or acuerdo.saldo),
    }


def _ya_enviado(prefijo):
    return Notificacion.query.filter(Notificacion.clave.like(prefijo + "%"),
                                     Notificacion.estado.in_(("enviado", "simulado"))).first() is not None


def _enviar(acuerdo, tipo, prefijo, fecha, c, cuota=None, momento=None):
    op = _operacion(acuerdo)
    if not op or c[f"notif_{tipo}_activa"] != "1" or _ya_enviado(prefijo):
        return 0
    canales = _canales(c[f"notif_{tipo}_canales"])
    if not canales:
        return 0
    creadas = notificar(op, tipo, canales, clave=f"{prefijo}{fecha.isoformat()}", c=c, momento=momento,
                        extra=datos_acuerdo(acuerdo, cuota, fecha))
    return sum(n.estado in ("enviado", "simulado") for n in creadas)


def avisar_registro(acuerdo, momento=None):
    """Al registrar el acuerdo: avisa al socio que tiene un acuerdo o compromiso de pago."""
    from .utils import ahora

    momento = momento or ahora()
    return _enviar(acuerdo, "acuerdo_registro", f"acuerdo:registro:{acuerdo.id}:", momento.date(), config(),
                   momento=momento)


def enviar_automaticas(fecha=None):
    """Avisos del día de todos los acuerdos vigentes (lo llama la agenda diaria). Devuelve {tipo: enviados}."""
    from .reclamos import reclamo_del_caso

    c = config()
    fecha = fecha or hoy()
    resumen = {t: 0 for t in TIPOS}
    previos = _lista_numeros(c["notif_acuerdo_preventiva_dias"])
    atrasos = _lista_numeros(c["notif_acuerdo_incumplido_dias"])
    for a in Acuerdo.query.filter(Acuerdo.estado.in_(("vigente", "incumplido"))):
        op = _operacion(a)
        r = reclamo_del_caso(op) if op else None
        if r and r.solo_administracion and r.calificacion != "infundado":
            continue
        if a.estado == "vigente" and a.creado and a.creado.date() >= fecha - timedelta(days=5):
            resumen["acuerdo_registro"] += _enviar(a, "acuerdo_registro", f"acuerdo:registro:{a.id}:", fecha, c)
        pendientes = [x for x in a.cuotas if not x.pagada]
        vencidas = [x for x in pendientes if x.fecha_vencimiento < fecha]
        if vencidas:
            atraso = (fecha - vencidas[0].fecha_vencimiento).days
            if atraso in atrasos:
                resumen["acuerdo_incumplido"] += _enviar(
                    a, "acuerdo_incumplido", f"acuerdo:incumplido:{vencidas[0].id}:{atraso}:", fecha, c, vencidas[0])
        for cuota in pendientes:
            faltan = (cuota.fecha_vencimiento - fecha).days
            if faltan == 0:
                resumen["acuerdo_dia"] += _enviar(a, "acuerdo_dia", f"acuerdo:dia:{cuota.id}:", fecha, c, cuota)
            elif faltan in previos and a.estado == "vigente":
                resumen["acuerdo_preventiva"] += _enviar(
                    a, "acuerdo_preventiva", f"acuerdo:preventiva:{cuota.id}:{faltan}:", fecha, c, cuota)
    db.session.commit()
    return resumen


def casos_de_hoy(c=None):
    """Cuántos pagos de acuerdos vencen hoy y cuántos acuerdos tienen pagos vencidos (para la pantalla)."""
    h = hoy()
    q = CuotaAcuerdo.query.join(Acuerdo).filter(Acuerdo.estado.in_(("vigente", "incumplido")))
    hoy_ = sum(1 for x in q.filter(CuotaAcuerdo.fecha_vencimiento == h) if not x.pagada)
    vencidos = len({x.acuerdo_id for x in q.filter(CuotaAcuerdo.fecha_vencimiento < h) if not x.pagada})
    return hoy_, vencidos


@bp.route("/admin/avisos-acuerdos", methods=["GET", "POST"])
@rol_requerido("admin")
def configurar():
    if request.method == "POST":
        if request.form.get("accion") == "enviar_hoy":
            r = enviar_automaticas()
            flash("Avisos de acuerdos de hoy: " + ", ".join(f"{TIPOS[k].lower()}: {v}" for k, v in r.items()) + ".",
                  "success")
        else:
            for clave in POR_DEFECTO:
                if clave.endswith("_activa"):
                    valor = "1" if request.form.get(clave) else "0"
                elif clave.endswith("_canales"):
                    valor = ",".join(_canales(",".join(request.form.getlist(clave))))
                else:
                    valor = request.form.get(clave)
                    if valor is None:
                        continue
                    valor = valor.strip()
                db.session.merge(Configuracion(clave=clave, valor=valor))
            auditar("configuracion", "Notificaciones de acuerdos al socio")
            db.session.commit()
            flash("Notificaciones de acuerdos guardadas.", "success")
        return redirect(url_for("avisos_acuerdo.configurar"))
    hoy_, vencidos = casos_de_hoy()
    return render_template("notificaciones/acuerdos.html", c=config(), TIPOS=TIPOS, CANALES=CANALES, CAMPOS=CAMPOS,
                           pagos_hoy=hoy_, acuerdos_vencidos=vencidos)
