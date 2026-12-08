"""Alerta de abandono del proceso (COGEP arts. 245 y 246).

El abandono se declara cuando las partes dejan de impulsar el proceso durante seis meses, contados desde
la notificación de la última providencia. El CRM toma como referencia la última gestión judicial marcada
como «avance procesal útil» (o, si no hay, la fecha de la última etapa registrada) y avisa por correo al
responsable del caso y a los administradores a los 4 y a los 5 meses, una sola vez por cada umbral.
"""
from datetime import date, datetime, time
from html import escape

from sqlalchemy import func, or_

from .models import EnvioCorreo, Gestion, Operacion, User, db
from .utils import fecha_txt, hoy

UMBRALES = (4, 5)  # meses sin avance útil en los que se avisa
MESES_ABANDONO = 6


def sumar_meses(fecha, meses):
    anio, mes = divmod(fecha.month - 1 + meses, 12)
    anio, mes = fecha.year + anio, mes + 1
    dias = [31, 29 if anio % 4 == 0 and (anio % 100 != 0 or anio % 400 == 0) else 28, 31, 30, 31, 30, 31, 31,
            30, 31, 30, 31][mes - 1]
    return date(anio, mes, min(fecha.day, dias))


def juicios_sin_impulso(q_operaciones=None, fecha=None):
    """[(operación, fecha del último avance útil, meses cumplidos, fecha de posible abandono)] con 4 meses o más."""
    fecha = fecha or hoy()
    q = q_operaciones if q_operaciones is not None else Operacion.query
    ops = q.filter(Operacion.estado == "activa", Operacion.tipo_cartera == "judicial",
                   or_(Operacion.numero_juicio.isnot(None), Operacion.estado_procesal.isnot(None))).all()
    if not ops:
        return []
    ultimos = dict(db.session.query(Gestion.operacion_id, func.max(Gestion.fecha))
                   .filter(Gestion.operacion_id.in_([o.id for o in ops]), Gestion.categoria == "judicial",
                           or_(Gestion.impulso.is_(None), Gestion.impulso.is_(True)))
                   .group_by(Gestion.operacion_id))
    salida = []
    for op in ops:
        ultimo = ultimos.get(op.id)
        ultimo = ultimo.date() if isinstance(ultimo, datetime) else (op.fecha_estado_procesal or None)
        if not ultimo:
            continue
        meses = max((m for m in range(0, 121) if sumar_meses(ultimo, m) <= fecha), default=0)
        if meses >= UMBRALES[0]:
            salida.append((op, ultimo, meses, sumar_meses(ultimo, MESES_ABANDONO)))
    return sorted(salida, key=lambda x: x[3])


def enviar_alertas_abandono(fecha=None):
    """Correo al responsable y a los administradores al cumplir 4 y 5 meses sin avance procesal útil."""
    from .correo import _enlace_socio, _plantilla, enviar

    fecha = fecha or hoy()
    admins = [u.email for u in User.query.filter_by(rol="admin", activo=True) if u.email]
    enviados = 0
    for op, ultimo, meses, limite in juicios_sin_impulso(fecha=fecha):
        umbral = max((u for u in UMBRALES if meses >= u), default=None)
        if umbral is None:
            continue
        clave = f"abandono:{op.id}:{umbral}:{ultimo.isoformat()}"
        if EnvioCorreo.query.filter_by(clave=clave, estado="enviado").first():
            continue
        destinos = list(admins)
        if op.asignado_a and op.asignado_a.activo and op.asignado_a.email:
            destinos.insert(0, op.asignado_a.email)
        if not destinos:
            continue
        restan = (limite - fecha).days
        html = _plantilla(
            f"Riesgo de abandono: {meses} meses sin avance procesal",
            f"El juicio de {escape(op.socio.nombre)} no registra un avance procesal útil desde el "
            f"{fecha_txt(ultimo)}. El abandono (COGEP arts. 245 y 246) podría declararse desde el "
            f"<strong>{fecha_txt(limite)}</strong> ({restan} días). Impulse el proceso y regístrelo en el CRM.",
            [("Caso", ["Socio", "Operación", "Juicio", "Judicatura", "Última etapa", "Responsable"],
              [[_enlace_socio(op.socio), escape(op.numero), escape(op.numero_juicio or ""),
                escape(op.juzgado or ""), escape(op.estado_procesal or ""),
                escape(op.asignado_a.nombre if op.asignado_a else "Sin responsable")]])])
        reg = enviar(destinos, f"Riesgo de abandono ({meses} meses): {op.socio.nombre} · juicio "
                               f"{op.numero_juicio or op.numero}", html, "abandono", clave=clave)
        enviados += reg.estado == "enviado"
    db.session.commit()
    return enviados


def enviar_alertas_judiciales(fecha=None):
    """Avisos por correo de lo judicial: abandono (4 y 5 meses), audiencias y plazos de los próximos 3 días
    y gastos (peritajes, publicaciones…) pendientes de pago que vencen en 3 días o ya vencieron."""
    from datetime import timedelta

    from .correo import _enlace_socio, _plantilla, enviar
    from .models import GastoJudicial, Plazo
    from .utils import dinero

    fecha = fecha or hoy()
    enviados = enviar_alertas_abandono(fecha)
    admins = [u.email for u in User.query.filter_by(rol="admin", activo=True) if u.email]
    limite = datetime.combine(fecha + timedelta(days=4), time.min)
    avisos = []
    for p in Plazo.query.filter(Plazo.cumplido.is_(False), Plazo.vence < limite):
        avisos.append((p.operacion, f"plazo:{p.id}:{p.vence:%Y%m%d%H%M}",
                       f"{'Vencido' if p.vence.date() < fecha else 'Próximo'}: {p.descripcion}",
                       f"{p.vence:%d/%m/%Y %H:%M}" + (f" · {p.lugar}" if p.lugar else "")))
    for g in GastoJudicial.query.filter(GastoJudicial.pagado.is_(False), GastoJudicial.fecha_limite.isnot(None),
                                        GastoJudicial.fecha_limite <= fecha + timedelta(days=3)):
        avisos.append((g.operacion, f"gasto:{g.id}:{g.fecha_limite.isoformat()}",
                       f"Pago pendiente: {g.concepto} ({dinero(g.valor)})", f"Hasta el {fecha_txt(g.fecha_limite)}"))
    for op, clave, titulo, detalle in avisos:
        if EnvioCorreo.query.filter_by(clave=clave, estado="enviado").first():
            continue
        destinos = ([op.asignado_a.email] if op.asignado_a and op.asignado_a.activo and op.asignado_a.email else []) \
            + admins
        if not destinos:
            continue
        html = _plantilla(titulo, f"Juicio {escape(op.numero_juicio or op.numero)} · {escape(detalle)}",
                          [("Caso", ["Socio", "Operación", "Judicatura", "Responsable"],
                            [[_enlace_socio(op.socio), escape(op.numero), escape(op.juzgado or ""),
                              escape(op.asignado_a.nombre if op.asignado_a else "")]])])
        reg = enviar(destinos, f"{titulo} · {op.socio.nombre}", html, "judicial", clave=clave)
        enviados += reg.estado == "enviado"
    db.session.commit()
    return enviados
