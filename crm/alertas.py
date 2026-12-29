"""Alertas calculadas en el momento (siempre al día, no hay que 'cerrarlas' a mano).

Tipos:
  * Acción pendiente     – la última gestión dejó una próxima acción con fecha de hoy o pasada.
  * Promesa incumplida   – la última gestión fue una promesa de pago con fecha vencida y sin pago.
  * Cuota vencida        – cuota de un acuerdo vigente sin pagar después de su fecha.
  * Cuota por vencer     – cuota de un acuerdo vigente que vence en los próximos días.
  * Pago próximo         – crédito al día cuya próxima cuota (del core) vence en los próximos días.
  * Nueva asignación     – operación asignada en los últimos 3 días y aún sin gestión.
  * Sin gestión          – operación activa sin gestión en los últimos N días.
  * Alivio financiero    – diferimiento por concluir, retoma de pagos o registrado sin documento de sustento.
  * Meses de gracia      – primera cuota en los próximos 30 días (novación, refinanciamiento, reestructuración).
  * Reclamo              – recordatorio del reclamo, plazo para cumplir lo acordado u ordenado, cuotas del acuerdo.
"""
from datetime import datetime, time, timedelta

from flask import Blueprint, current_app, g, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import and_, func, or_

from .auth import operaciones_visibles
from .models import Acuerdo, CuotaAcuerdo, Gestion, Operacion, Pago, db
from .utils import hoy

bp = Blueprint("alertas", __name__)
LIMITE = 300


def _ops_visibles_ids(usuario):
    return operaciones_visibles(usuario, db.session.query(Operacion.id).filter(Operacion.estado == "activa"))


def calcular_alertas(usuario):
    h = hoy()
    dias_sin = current_app.config["DIAS_SIN_GESTION"]
    dias_cuota = current_app.config["DIAS_AVISO_CUOTA"]
    visibles = _ops_visibles_ids(usuario).subquery()
    alertas = []

    # Última gestión de cada operación visible
    ultima = (
        db.session.query(func.max(Gestion.id).label("id"))
        .filter(Gestion.operacion_id.in_(db.session.query(visibles.c.id)))
        .group_by(Gestion.operacion_id)
        .subquery()
    )
    ultimas = Gestion.query.filter(Gestion.id.in_(db.session.query(ultima.c.id)))

    for gst in ultimas.filter(Gestion.fecha_proxima_accion <= h).order_by(Gestion.fecha_proxima_accion).limit(LIMITE):
        alertas.append(_alerta(
            "accion", "warning" if gst.fecha_proxima_accion == h else "danger", "Acción pendiente",
            gst.proxima_accion or f"Seguimiento de: {gst.tipo}", gst.fecha_proxima_accion, gst.socio, gst.operacion,
        ))

    for gst in ultimas.filter(Gestion.fecha_promesa < h, Gestion.resultado.ilike("%promesa%")).limit(LIMITE):
        pagado = Pago.query.filter(Pago.operacion_id == gst.operacion_id, Pago.fecha >= gst.fecha.date()).count()
        if not pagado:
            alertas.append(_alerta(
                "promesa", "danger", "Promesa de pago incumplida",
                f"Prometió {current_app.jinja_env.filters['dinero'](gst.monto_promesa or 0)}",
                gst.fecha_promesa, gst.socio, gst.operacion,
            ))

    cuotas = (
        CuotaAcuerdo.query.join(Acuerdo)
        .filter(
            Acuerdo.estado == "vigente",
            Acuerdo.operacion_id.in_(db.session.query(visibles.c.id)),
            CuotaAcuerdo.fecha_vencimiento <= h + timedelta(days=dias_cuota),
            func.coalesce(CuotaAcuerdo.monto_pagado, 0) < CuotaAcuerdo.monto,
        )
        .order_by(CuotaAcuerdo.fecha_vencimiento)
        .limit(LIMITE)
    )
    # Cartera preventiva: próxima cuota del crédito (dato del core) en los próximos días
    from .notificaciones import _lista_numeros, config as config_avisos

    dias_prev = max(_lista_numeros(config_avisos()["notif_preventiva_dias"]) + [dias_cuota])
    proximos = operaciones_visibles(usuario, Operacion.query).filter(
        Operacion.estado == "activa", Operacion.fecha_proximo_pago >= h,
        Operacion.fecha_proximo_pago <= h + timedelta(days=dias_prev),
        or_(Operacion.dias_mora.is_(None), Operacion.dias_mora <= 0),
    ).order_by(Operacion.fecha_proximo_pago).limit(LIMITE)
    for op in proximos:
        alertas.append(_alerta("pago_proximo", "info", "Pago próximo",
                               f"Cuota de {current_app.jinja_env.filters['dinero'](op.valor_cuota)} del crédito {op.numero}",
                               op.fecha_proximo_pago, op.socio, op))
    for c in cuotas:
        vencida = c.fecha_vencimiento < h
        alertas.append(_alerta(
            "cuota_vencida" if vencida else "cuota_por_vencer", "danger" if vencida else "info",
            "Cuota vencida" if vencida else "Cuota por vencer",
            f"{c.acuerdo.tipo_nombre}: {c.nombre.lower()} de "
            f"{current_app.jinja_env.filters['dinero'](c.monto)}",
            c.fecha_vencimiento, c.acuerdo.socio, c.acuerdo.operacion,
        ))

    # Escritos por ingresar, audiencias y plazos: desde sus días de aviso y, vencidos, hasta revisarlos
    from .abandono import cuando_txt, plazos_por_avisar
    from .models import Plazo

    for p in plazos_por_avisar(h, Plazo.query.filter(Plazo.operacion_id.in_(db.session.query(visibles.c.id))))[:LIMITE]:
        vencido = p.vence.date() < h
        alertas.append(_alerta(
            "plazo", "danger" if vencido or p.vence.date() <= h + timedelta(days=1) else "warning",
            ("Sin revisar · " if vencido else "") + p.titulo,
            f"{p.vence:%d/%m/%Y %H:%M} · {cuando_txt(p, h)}" + (f" · {p.lugar}" if p.lugar else "")
            + (f" · {p.detalle[:120]}" if p.detalle else ""), p.vence.date(), p.operacion.socio, p.operacion,
        ))

    # Gastos judiciales (peritajes…) por pagar que vencen en 3 días o ya vencieron
    from .models import GastoJudicial

    for gj in GastoJudicial.query.filter(GastoJudicial.pagado.is_(False), GastoJudicial.fecha_limite.isnot(None),
                                         GastoJudicial.fecha_limite <= h + timedelta(days=3),
                                         GastoJudicial.operacion_id.in_(db.session.query(visibles.c.id))).limit(LIMITE):
        alertas.append(_alerta("gasto", "danger" if gj.fecha_limite < h else "warning", f"Pago pendiente: {gj.concepto}",
                               f"{current_app.jinja_env.filters['dinero'](gj.valor)} hasta {gj.fecha_limite:%d/%m/%Y}",
                               gj.fecha_limite, gj.operacion.socio, gj.operacion))

    # Riesgo de abandono: juicios sin sentencia con un mes o más sin avance procesal útil (COGEP arts. 245-247)
    from .abandono import diario_desde, juicios_sin_impulso, texto_tiempo, tiempo_sin_gestion

    for op, ultimo, meses, limite in juicios_sin_impulso(operaciones_visibles(usuario, Operacion.query), h)[:LIMITE]:
        restan = (limite - h).days
        alertas.append(_alerta("abandono", "danger" if meses >= diario_desde() else ("warning" if meses >= 3 else "info"),
                               f"Riesgo de abandono: {texto_tiempo(*tiempo_sin_gestion(ultimo, h))} sin avance procesal",
                               f"Último avance útil {ultimo:%d/%m/%Y}; "
                               + (f"faltan {restan} días para el abandono ({limite:%d/%m/%Y})" if restan > 0
                                  else f"el plazo de abandono se cumplió el {limite:%d/%m/%Y}"),
                               limite, op.socio, op))

    # Alivios financieros (diferimientos): por concluir, retoma de pagos y sin documento de sustento
    from .alivios import alertas_alivios

    for tipo, nivel, titulo, detalle, fecha, socio, op in alertas_alivios(usuario, h):
        alertas.append(_alerta(tipo, nivel, titulo, detalle, fecha, socio, op))

    # Meses de gracia (novaciones, refinanciamientos, reestructuraciones): primera cuota cerca
    from .gracia import alertas_gracia

    for tipo, nivel, titulo, detalle, fecha, socio, op in alertas_gracia(usuario, h):
        alertas.append(_alerta(tipo, nivel, titulo, detalle, fecha, socio, op))

    # Reclamos: recordatorios, plazos de cumplimiento y cuotas del acuerdo del reclamo
    from .reclamos import alertas_reclamos

    for tipo, nivel, titulo, detalle, fecha, socio, op in alertas_reclamos(usuario, h):
        alertas.append(_alerta(tipo, nivel, titulo, detalle, fecha, socio, op))

    nuevas = Operacion.query.filter(
        Operacion.estado == "activa", Operacion.asignado_a_id == usuario.id,
        Operacion.fecha_asignacion >= h - timedelta(days=3), Operacion.ultima_gestion.is_(None),
    ).limit(LIMITE)
    for op in nuevas:
        alertas.append(_alerta("nueva", "info", "Nueva asignación", f"{op.tipo_nombre} · {op.dias_mora or 0} días de mora",
                               op.fecha_asignacion.date(), op.socio, op))

    limite = h - timedelta(days=dias_sin)
    sin_gestion = operaciones_visibles(usuario, Operacion.query.filter(Operacion.estado == "activa")).filter(
        or_(
            and_(Operacion.ultima_gestion.is_(None), Operacion.fecha_asignacion < limite),
            Operacion.ultima_gestion < limite,
        )
    )
    total_sin = sin_gestion.count()
    for op in sin_gestion.order_by(Operacion.dias_mora.desc()).limit(50):
        alertas.append(_alerta(
            "sin_gestion", "secondary", f"Sin gestión hace más de {dias_sin} días",
            f"{op.tipo_nombre} · {op.dias_mora or 0} días de mora", (op.ultima_gestion or op.fecha_asignacion).date()
            if (op.ultima_gestion or op.fecha_asignacion) else None, op.socio, op,
        ))
    orden = {"danger": 0, "warning": 1, "info": 2, "secondary": 3}
    alertas.sort(key=lambda a: (orden[a["nivel"]], a["fecha"] or h))
    return alertas, total_sin


def _alerta(tipo, nivel, titulo, detalle, fecha, socio, operacion):
    return {
        "tipo": tipo, "nivel": nivel, "titulo": titulo, "detalle": detalle, "fecha": fecha,
        "socio": socio, "operacion": operacion,
        "url": url_for("main.ficha", socio_id=socio.id) if socio else "#",
    }


def contar_alertas(usuario):
    if "_alertas" not in g:
        alertas, _ = calcular_alertas(usuario)
        g._alertas = alertas
    return sum(1 for a in g._alertas if a["nivel"] in ("danger", "warning"))


def alertas_de_socio(usuario, socio_id):
    if "_alertas" not in g:
        g._alertas, _ = calcular_alertas(usuario)
    return [a for a in g._alertas if a["socio"] and a["socio"].id == socio_id]


@bp.route("/alertas")
@login_required
def lista():
    alertas, total_sin = calcular_alertas(current_user)
    g._alertas = alertas
    if request.args.get("exportar"):
        from . import exportar

        niveles = {"danger": "Urgente", "warning": "Para hoy", "info": "Próximo / nuevo", "secondary": "Sin gestión"}
        return exportar.excel("alertas", "Alertas", [
            "Prioridad", "Alerta", "Detalle", "Fecha", "Socio", "Cédula", "Operación", "Responsable"], [
            [niveles.get(a["nivel"], a["nivel"]), a["titulo"], a["detalle"], a["fecha"],
             a["socio"].nombre if a["socio"] else "", a["socio"].cedula if a["socio"] else "",
             a["operacion"].numero if a["operacion"] else "",
             a["operacion"].asignado_a.nombre if a["operacion"] and a["operacion"].asignado_a else ""]
            for a in alertas])
    return render_template("alertas.html", alertas=alertas, total_sin=total_sin,
                           dias_sin=current_app.config["DIAS_SIN_GESTION"])
