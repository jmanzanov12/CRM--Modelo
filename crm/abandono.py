"""Alertas judiciales: abandono del proceso (COGEP arts. 245-247), escritos, audiencias, plazos y gastos.

Abandono: se declara cuando las partes dejan de impulsar el proceso durante SEIS meses. No cabe en la etapa
de ejecución (art. 247), así que solo se vigilan los juicios activos SIN sentencia. El CRM cuenta desde la
última gestión judicial marcada como «avance procesal útil» (o, si no hay, la fecha de la última etapa).

Regla de José (19-12-2026):
  * cada mes sin avance útil se envía un correo al responsable y a los administradores con el tiempo que va
    sin gestión y cuánto falta para el abandono;
  * desde los 5 meses el aviso es DIARIO, hasta que se registre otra gestión útil (que reinicia el conteo).

Escritos, audiencias y plazos: aviso diario desde N días antes (3 por defecto) hasta que el usuario o el
administrador revise si se cumplió o no.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from html import escape

from sqlalchemy import func, or_

from . import normas
from .models import Catalogo, Configuracion, EnvioCorreo, Gestion, Operacion, User, db
from .utils import fecha_txt, hoy

MESES_ABANDONO = 6


def meses_abandono():
    return normas.valor("abandono", MESES_ABANDONO)


def diario_desde():
    """El aviso pasa a diario un mes antes del abandono."""
    return max(meses_abandono() - 1, 0)


# Etapas en las que ya no corre el abandono: hay sentencia (o auto con fuerza de cosa juzgada) o el juicio terminó.
_CON_SENTENCIA = ("sentencia", "cosa juzgada")
_TERMINADO = ("terminado", "desistimiento", "abandono", "archivado", "suspendido")


def sumar_meses(fecha, meses):
    anio, mes = divmod(fecha.month - 1 + meses, 12)
    anio, mes = fecha.year + anio, mes + 1
    dias = [31, 29 if anio % 4 == 0 and (anio % 100 != 0 or anio % 400 == 0) else 28, 31, 30, 31, 30, 31, 31,
            30, 31, 30, 31][mes - 1]
    return date(anio, mes, min(fecha.day, dias))


def tiempo_sin_gestion(ultimo, fecha):
    """(meses completos, días adicionales) entre el último avance útil y `fecha`."""
    meses = max((m for m in range(0, 241) if sumar_meses(ultimo, m) <= fecha), default=0)
    return meses, (fecha - sumar_meses(ultimo, meses)).days


def texto_tiempo(meses, dias):
    partes = []
    if meses:
        partes.append(f"{meses} {'mes' if meses == 1 else 'meses'}")
    if dias or not meses:
        partes.append(f"{dias} {'día' if dias == 1 else 'días'}")
    return " y ".join(partes)


def etapas_de_ejecucion():
    return {c.valor.lower() for c in Catalogo.query.filter_by(grupo="estado_procesal", categoria="ejecucion")}


def sin_sentencia(op, etapas_registradas, etapas_ejecucion):
    """True si el juicio sigue en trámite (sin sentencia, sin ejecución y sin terminar)."""
    if op.tipo_proceso == "ejecucion":
        return False
    actual = (op.estado_procesal or "").lower()
    if actual in etapas_ejecucion or actual.startswith(_TERMINADO):
        return False
    return not any(s in (e or "").lower() for e in list(etapas_registradas) + [actual] for s in _CON_SENTENCIA)


def juicios_sin_impulso(q_operaciones=None, fecha=None, desde_meses=1):
    """[(operación, último avance útil, meses cumplidos, fecha de posible abandono)] de los juicios sin
    sentencia que llevan `desde_meses` o más sin avance procesal útil, del más urgente al menos urgente."""
    fecha = fecha or hoy()
    q = q_operaciones if q_operaciones is not None else Operacion.query
    ops = q.filter(Operacion.estado == "activa", Operacion.tipo_cartera == "judicial",
                   or_(Operacion.numero_juicio.isnot(None), Operacion.estado_procesal.isnot(None))).all()
    if not ops:
        return []
    ids = [o.id for o in ops]
    ultimos = dict(db.session.query(Gestion.operacion_id, func.max(Gestion.fecha))
                   .filter(Gestion.operacion_id.in_(ids), Gestion.categoria == "judicial",
                           or_(Gestion.impulso.is_(None), Gestion.impulso.is_(True)))
                   .group_by(Gestion.operacion_id))
    etapas = defaultdict(set)
    for op_id, etapa in (db.session.query(Gestion.operacion_id, Gestion.estado_procesal).distinct()
                         .filter(Gestion.operacion_id.in_(ids), Gestion.categoria == "judicial",
                                 Gestion.estado_procesal.isnot(None))):
        etapas[op_id].add(etapa)
    ejecucion = etapas_de_ejecucion()
    salida = []
    for op in ops:
        if not sin_sentencia(op, etapas[op.id], ejecucion):
            continue
        ultimo = ultimos.get(op.id)
        ultimo = ultimo.date() if isinstance(ultimo, datetime) else (op.fecha_estado_procesal or None)
        if not ultimo:
            continue
        meses, _ = tiempo_sin_gestion(ultimo, fecha)
        if meses >= desde_meses:
            salida.append((op, ultimo, meses, sumar_meses(ultimo, meses_abandono())))
    return sorted(salida, key=lambda x: x[3])


def avisos_de_abandono(fecha=None):
    """Juicios que hoy deben avisarse: los que cumplieron un mes más sin avance útil desde el último envío
    (cada mes) y todos los que llevan diario_desde() meses o más (cada día). La primera vez, todos."""
    fecha = fecha or hoy()
    cfg = db.session.get(Configuracion, "abandono_ultimo_envio")
    anterior = date.fromisoformat(cfg.valor) if cfg and cfg.valor else None
    salida = []
    for op, ultimo, meses, limite in juicios_sin_impulso(fecha=fecha):
        aniversario = sumar_meses(ultimo, meses)
        if meses >= diario_desde() or anterior is None or anterior < aniversario <= fecha:
            salida.append((op, ultimo, meses, limite))
    return salida


def _destinos_admin():
    return [u.email for u in User.query.filter_by(rol="admin", activo=True) if u.email]


def _fila_abandono(op, ultimo, meses, limite, fecha, con_responsable):
    from .correo import _enlace_socio

    m, d = tiempo_sin_gestion(ultimo, fecha)
    restan = (limite - fecha).days
    falta = (f"<strong style='color:#b00020'>{restan} días</strong>" if meses >= diario_desde() else f"{restan} días") \
        if restan > 0 else "<strong style='color:#b00020'>Plazo cumplido</strong>"
    fila = [_enlace_socio(op.socio), escape(op.numero_juicio or op.numero), escape(op.estado_procesal or ""),
            fecha_txt(ultimo), texto_tiempo(m, d), f"{falta}<br><small>{fecha_txt(limite)}</small>"]
    if con_responsable:
        fila.append(escape(op.asignado_a.nombre if op.asignado_a else "Sin responsable"))
    return fila


def enviar_alertas_abandono(fecha=None):
    """Un correo por responsable con sus juicios por avisar y un consolidado a los administradores."""
    from .correo import _plantilla, enviar

    fecha = fecha or hoy()
    avisos = avisos_de_abandono(fecha)
    enviados, error = 0, False
    enc = ["Socio", "Juicio", "Última etapa", "Último avance útil", "Tiempo sin gestión útil", "Falta para el abandono"]
    intro = ("Estos juicios sin sentencia no registran un avance procesal útil. El abandono se declara a los "
             f"<strong>{meses_abandono()} meses</strong> sin impulso (COGEP arts. 245 y 246). El aviso es mensual y, "
             f"desde los {diario_desde()} meses, diario hasta que registre otra gestión útil en el CRM.")

    def asunto(lista):
        urgentes = sum(1 for a in lista if a[2] >= diario_desde())
        menor = min((a[3] - fecha).days for a in lista)
        return (("URGENTE · " if urgentes else "") + f"Riesgo de abandono: {len(lista)} juicio(s) sin avance "
                f"procesal útil · el más próximo en {max(menor, 0)} días")

    por_usuario = defaultdict(list)
    for a in avisos:
        if a[0].asignado_a and a[0].asignado_a.activo and a[0].asignado_a.email:
            por_usuario[a[0].asignado_a].append(a)
    for u, lista in por_usuario.items():
        clave = f"abandono:u{u.id}:{fecha.isoformat()}"
        if EnvioCorreo.query.filter_by(clave=clave, estado="enviado").first():
            continue
        html = _plantilla("Juicios en riesgo de abandono", f"Hola {escape(u.nombre)}. " + intro,
                          [("Juicios sin avance procesal útil", enc,
                            [_fila_abandono(*a, fecha, False) for a in lista])])
        reg = enviar(u.email, asunto(lista), html, "abandono", clave=clave, usuario=u)
        enviados += reg.estado == "enviado"
        error |= reg.estado == "error"
    admins = _destinos_admin()
    clave = f"abandono:admin:{fecha.isoformat()}"
    if avisos and admins and not EnvioCorreo.query.filter_by(clave=clave, estado="enviado").first():
        html = _plantilla("Juicios en riesgo de abandono (toda la cartera)", intro,
                          [("Juicios sin avance procesal útil", enc + ["Responsable"],
                            [_fila_abandono(*a, fecha, True) for a in avisos])])
        reg = enviar(admins, asunto(avisos), html, "abandono", clave=clave)
        enviados += reg.estado == "enviado"
        error |= reg.estado == "error"
    if not error:  # si el correo falló, se reintenta al día siguiente con los mismos juicios
        db.session.merge(Configuracion(clave="abandono_ultimo_envio", valor=fecha.isoformat()))
    db.session.commit()
    return enviados


# --------------------------------------------------------------------------
# Escritos, audiencias, plazos y gastos judiciales
# --------------------------------------------------------------------------
def plazos_por_avisar(fecha=None, q=None):
    """Escritos, audiencias y plazos sin revisar que ya entraron en su periodo de aviso o están vencidos."""
    from .models import Plazo

    fecha = fecha or hoy()
    q = q if q is not None else Plazo.query
    candidatos = q.filter(Plazo.cumplido.is_(False), Plazo.vence < datetime.combine(fecha + timedelta(days=31),
                                                                                     time.min)).order_by(Plazo.vence)
    return [p for p in candidatos if p.vence.date() - timedelta(days=p.dias_aviso if p.dias_aviso is not None else 3)
            <= fecha]


def cuando_txt(p, fecha):
    dias = (p.vence.date() - fecha).days
    if dias < 0:
        return f"Venció hace {-dias} día(s): indique si se cumplió o no"
    return "Hoy" if dias == 0 else ("Mañana" if dias == 1 else f"En {dias} días")


def enviar_alertas_judiciales(fecha=None):
    """Avisos diarios por correo: abandono, escritos/audiencias/plazos por revisar y gastos por pagar.
    Un correo por responsable y un consolidado a los administradores."""
    from .correo import _enlace_socio, _plantilla, enviar
    from .lideres import TIPOS_PLAZO
    from .models import GastoJudicial
    from .utils import dinero

    fecha = fecha or hoy()
    enviados = enviar_alertas_abandono(fecha)
    plazos = plazos_por_avisar(fecha)
    gastos = GastoJudicial.query.filter(GastoJudicial.pagado.is_(False), GastoJudicial.fecha_limite.isnot(None),
                                        GastoJudicial.fecha_limite <= fecha + timedelta(days=3)).all()
    if not plazos and not gastos:
        return enviados

    def fila_plazo(p, resp):
        op = p.operacion
        fila = [f"<strong>{escape(TIPOS_PLAZO.get(p.tipo, p.tipo))}</strong>",
                f"<strong>{escape(p.descripcion)}</strong>" + (f"<br><small>{escape(p.detalle)}</small>" if p.detalle else ""),
                f"{p.vence:%d/%m/%Y %H:%M}<br><small>{cuando_txt(p, fecha)}</small>",
                escape(p.lugar or ""), _enlace_socio(op.socio),
                escape(op.numero_juicio or op.numero) + (f"<br><small>{escape(op.juzgado)}</small>" if op.juzgado else "")]
        if resp:
            fila.append(escape(op.asignado_a.nombre if op.asignado_a else ""))
        return fila

    def fila_gasto(g, resp):
        fila = [escape(g.concepto), dinero(g.valor), fecha_txt(g.fecha_limite), _enlace_socio(g.operacion.socio),
                escape(g.operacion.numero_juicio or g.operacion.numero)]
        if resp:
            fila.append(escape(g.operacion.asignado_a.nombre if g.operacion.asignado_a else ""))
        return fila

    enc_p = ["Tipo", "Qué es", "Fecha y hora", "Lugar", "Socio", "Juicio"]
    enc_g = ["Gasto", "Valor", "Pagar hasta", "Socio", "Juicio"]

    def correo(destinos, nombre, ps, gs, clave, resp, usuario=None):
        if not destinos or EnvioCorreo.query.filter_by(clave=clave, estado="enviado").first():
            return 0
        vencidos = sum(1 for p in ps if p.vence.date() < fecha)
        html = _plantilla("Escritos, audiencias y plazos judiciales",
                          (f"Hola {escape(nombre)}. " if nombre else "") +
                          "Estos son los escritos por ingresar, audiencias y plazos próximos o vencidos. "
                          "Cuando ocurran, márquelos en el CRM como <strong>cumplidos</strong> o "
                          "<strong>no cumplidos</strong>; mientras tanto el aviso se repite cada día.",
                          [("Escritos, audiencias y plazos", enc_p + (["Responsable"] if resp else []),
                            [fila_plazo(p, resp) for p in ps]),
                           ("Gastos judiciales por pagar", enc_g + (["Responsable"] if resp else []),
                            [fila_gasto(g, resp) for g in gs])])
        partes = []
        escritos = sum(1 for p in ps if p.tipo == "escrito")
        audiencias = sum(1 for p in ps if p.tipo == "audiencia")
        if escritos:
            partes.append(f"{escritos} escrito(s) por ingresar")
        if audiencias:
            partes.append(f"{audiencias} audiencia(s)")
        otros = len(ps) - escritos - audiencias
        if otros:
            partes.append(f"{otros} plazo(s)")
        if gs:
            partes.append(f"{len(gs)} gasto(s) por pagar")
        asunto = ("Vencidos sin revisar · " if vencidos else "") + "Agenda judicial: " + ", ".join(partes)
        if len(ps) == 1 and not gs:
            asunto = f"{ps[0].titulo} · {ps[0].vence:%d/%m/%Y %H:%M} · {ps[0].operacion.socio.nombre}"
        reg = enviar(destinos, asunto, html, "judicial", clave=clave, usuario=usuario)
        return int(reg.estado == "enviado")

    por_usuario = defaultdict(lambda: ([], []))
    for p in plazos:
        if p.operacion.asignado_a:
            por_usuario[p.operacion.asignado_a][0].append(p)
    for g in gastos:
        if g.operacion.asignado_a:
            por_usuario[g.operacion.asignado_a][1].append(g)
    for u, (ps, gs) in por_usuario.items():
        if u.activo and u.email:
            enviados += correo(u.email, u.nombre, ps, gs, f"judicial:u{u.id}:{fecha.isoformat()}", False, u)
    enviados += correo(_destinos_admin(), "", plazos, gastos, f"judicial:admin:{fecha.isoformat()}", True)
    db.session.commit()
    return enviados
