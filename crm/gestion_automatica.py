"""Gestión automática diaria: si el asesor no gestionó al socio, el CRM lo hace.

Cada día hábil, a la **hora límite** (por defecto 15:00), el CRM revisa los socios en mora que hoy no
tienen ninguna gestión registrada por una persona (asesor, abogado, oficial, gestor…). A cada uno le
programa hasta **3 gestiones** (configurable) por canales sorteados al azar entre correo, llamada con bot,
SMS y WhatsApp, a horas también al azar entre la hora límite y la última hora permitida.

Reglas que siempre se respetan:
- Norma de contacto (LODC art. 49): solo días y horas permitidos y máximo una gestión diaria por medio.
  WhatsApp y SMS son el mismo medio («mensaje»), así que las 3 gestiones del día salen por correo,
  llamada y mensaje. Si un canal no se puede usar, se prueba con otro canal sorteado que quede libre.
- Solo al titular y solo a los medios que él entregó (norma SPDP), nunca a terceros.
- Si el asesor registra una gestión antes de que salga una automática, las pendientes se cancelan solas.
- Socios con un reclamo abierto no se contactan (el bot no puede leer lo establecido en el reclamo).
- Cada gestión automática queda en el historial del socio (nunca se borra) y en el historial de avisos.
"""
import random
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from . import exportar
from .auth import rol_requerido
from .cumplimiento import es_dia_habil, reglas
from .models import Acuerdo, Configuracion, Gestion, GestionProgramada, Operacion, User, db
from .notificaciones import CANALES, MEDIO_DEL_CANAL, componer, config as config_avisos, intentar
from .utils import ahora, auditar, hoy

bp = Blueprint("gestion_automatica", __name__)

CARTERAS = {"extrajudicial": "Extrajudicial", "judicial": "Judicial", "ambas": "Judicial y extrajudicial"}
ESTADOS = {"pendiente": "Programada", "en_curso": "Enviándose", "hecha": "Realizada", "cancelada": "Cancelada",
           "omitida": "No se pudo", "error": "Error"}

POR_DEFECTO = {
    "gauto_activa": "0",
    "gauto_hora_limite": "15:00",
    "gauto_hora_fin": "19:30",
    "gauto_cantidad": "3",
    "gauto_canales": "correo,llamada,sms,whatsapp",
    "gauto_cartera": "extrajudicial",
    "gauto_mora_desde": "1",
    "gauto_con_acuerdo": "0",
    "gauto_maximo_socios": "1000",
    "notif_gestion_asunto": "Su crédito {{operacion}} requiere su atención",
    "notif_gestion_texto": (
        "Estimado(a) {{nombre}}: su crédito {{operacion}} registra {{dias_mora}} días de atraso y un valor vencido "
        "de {{valor_vencido}}. Comuníquese con nosotros al {{institucion_telefono}} para ponerse al día o acordar "
        "un plan de pagos. {{institucion}}. Si ya pagó, por favor no considere este mensaje."),
    "notif_gestion_guion": (
        "Buenos días. Le saluda el asistente virtual de {{institucion}}. Este mensaje es para {{nombre}}. "
        "Su crédito registra {{dias_mora}} días de atraso, con un valor vencido de {{valor_vencido}}. "
        "Le invitamos a ponerse al día o a acordar un plan de pagos llamando al {{institucion_telefono}}. "
        "Si ya pagó, por favor no considere esta llamada. Muchas gracias."),
}
CASILLAS = {"gauto_activa", "gauto_con_acuerdo"}


def config():
    guardado = {k: v for k, v in Configuracion.valores().items()
                if (k.startswith("gauto_") or k.startswith("notif_gestion_")) and v is not None}
    return {**config_avisos(), **POR_DEFECTO, **guardado}


def _hora(texto, defecto):
    try:
        hh, mm = (int(x) for x in str(texto).split(":"))
        return time(hh, mm)
    except (TypeError, ValueError):
        return defecto


def _entero(texto, defecto, minimo=0, maximo=100000):
    try:
        return min(maximo, max(minimo, int(texto)))
    except (TypeError, ValueError):
        return defecto


def canales_elegidos(c):
    return [x for x in (c.get("gauto_canales") or "").split(",") if x in CANALES]


def ventana(fecha, c=None, r=None):
    """(inicio, fin) del día en que pueden salir gestiones automáticas, dentro del horario legal."""
    c, r = c or config(), r or reglas()
    inicio = max(_hora(c["gauto_hora_limite"], time(15)), r["desde"])
    fin = min(_hora(c["gauto_hora_fin"], time(19, 30)), r["hasta"])
    return datetime.combine(fecha, inicio), datetime.combine(fecha, fin)


def _inicio_dia(fecha):
    return datetime.combine(fecha, time.min)


def socios_gestionados_por_personas(fecha, socio_ids=None):
    """Socios con alguna gestión registrada hoy por una persona (no por el CRM)."""
    q = db.session.query(Gestion.socio_id).filter(
        Gestion.fecha >= _inicio_dia(fecha), Gestion.fecha < _inicio_dia(fecha) + timedelta(days=1),
        db.or_(Gestion.origen.is_(None), Gestion.origen != "automatico"),
        Gestion.tipo != "Actualización de datos")
    if socio_ids is not None:
        q = q.filter(Gestion.socio_id.in_(socio_ids))
    return {x for (x,) in q.distinct()}


def candidatos(fecha, c=None):
    """{socio_id: operación con más mora} de los socios que hoy necesitan gestión automática."""
    from .reclamos import condonacion_por_aplicar, reclamo_del_caso

    c = c or config()
    q = Operacion.query.filter(Operacion.estado == "activa",
                               Operacion.dias_mora >= _entero(c["gauto_mora_desde"], 1, 0))
    if c["gauto_cartera"] in ("extrajudicial", "judicial"):
        q = q.filter(Operacion.tipo_cartera == c["gauto_cartera"])
    por_socio = {}
    for op in q.order_by(Operacion.dias_mora.desc()):
        por_socio.setdefault(op.socio_id, op)
    if not por_socio:
        return {}
    excluir = socios_gestionados_por_personas(fecha)
    excluir |= {x for (x,) in db.session.query(GestionProgramada.socio_id).filter(GestionProgramada.fecha == fecha)}
    if c["gauto_con_acuerdo"] != "1":
        excluir |= {x for (x,) in db.session.query(Acuerdo.socio_id).filter(Acuerdo.estado == "vigente")}
    elegidos = {}
    for socio_id, op in por_socio.items():
        if socio_id in excluir:
            continue
        if reclamo_del_caso(op) or condonacion_por_aplicar(op):
            continue  # con reclamo abierto no se hacen gestiones automáticas: el bot no puede leer lo establecido
        elegidos[socio_id] = op
    return elegidos


def planificar(fecha=None, momento=None, c=None, aleatorio=None):
    """Programa las gestiones automáticas del día. Devuelve cuántos socios se programaron."""
    c = c or config()
    aleatorio = aleatorio or random.Random()
    fecha = fecha or hoy()
    momento = momento or ahora()
    r = reglas()
    if not es_dia_habil(fecha, r):
        return 0
    canales = canales_elegidos(c)
    cantidad = _entero(c["gauto_cantidad"], 3, 1, len(canales) or 1)
    if not canales:
        return 0
    inicio, fin = ventana(fecha, c, r)
    inicio = max(inicio, momento.replace(second=0, microsecond=0) + timedelta(minutes=1))
    if inicio >= fin:
        return 0
    lista = list(candidatos(fecha, c).items())
    aleatorio.shuffle(lista)
    lista = lista[:_entero(c["gauto_maximo_socios"], 1000, 1)]
    segundos = int((fin - inicio).total_seconds())
    for socio_id, op in lista:
        sorteo = _sortear_canales(canales, cantidad, aleatorio)
        horas = sorted(inicio + timedelta(seconds=aleatorio.randint(0, segundos)) for _ in sorteo)
        for orden, (canal, hora) in enumerate(zip(sorteo, horas), start=1):
            db.session.add(GestionProgramada(fecha=fecha, socio_id=socio_id, operacion_id=op.id, orden=orden,
                                             canal=canal, programada=hora.replace(microsecond=0)))
    db.session.merge(Configuracion(clave="gauto_planificado", valor=fecha.isoformat()))
    db.session.commit()
    return len(lista)


def _sortear_canales(canales, cantidad, aleatorio):
    """Canales al azar, sin repetir medio mientras se pueda (WhatsApp y SMS son el mismo medio)."""
    mezcla = canales[:]
    aleatorio.shuffle(mezcla)
    elegidos, medios = [], set()
    for canal in mezcla:
        if MEDIO_DEL_CANAL[canal] not in medios:
            elegidos.append(canal)
            medios.add(MEDIO_DEL_CANAL[canal])
    elegidos += [x for x in mezcla if x not in elegidos]
    return elegidos[:cantidad]


def ejecutar_pendientes(momento=None, c=None, aleatorio=None, limite=200):
    """Envía las gestiones programadas cuya hora ya llegó. Devuelve un Counter con los resultados."""
    c = c or config()
    aleatorio = aleatorio or random.Random()
    momento = momento or ahora()
    resultado = Counter()
    pendientes = (GestionProgramada.query.filter(GestionProgramada.estado == "pendiente",
                                                 GestionProgramada.programada <= momento)
                  .order_by(GestionProgramada.programada).limit(limite).all())
    if not pendientes:
        return resultado
    _, fin = ventana(momento.date(), c)
    gestionados = socios_gestionados_por_personas(momento.date(), {p.socio_id for p in pendientes})
    canales = canales_elegidos(c) or list(CANALES)
    for p in pendientes:
        # Se toma la gestión de forma atómica para que dos procesos no la envíen dos veces.
        tomada = db.session.execute(db.update(GestionProgramada).where(
            GestionProgramada.id == p.id, GestionProgramada.estado == "pendiente").values(estado="en_curso"))
        db.session.commit()
        if tomada.rowcount != 1:
            continue
        db.session.refresh(p)
        p.ejecutada = momento
        if p.fecha != momento.date() or momento > fin:
            p.estado, p.detalle = "omitida", "Pasó la hora permitida del día; no se envió."
        elif p.socio_id in gestionados:
            p.estado, p.detalle = "cancelada", "El asesor registró una gestión hoy: no hizo falta la automática."
        elif p.operacion.estado != "activa":
            p.estado, p.detalle = "cancelada", "La operación ya no está activa."
        else:
            _enviar(p, c, momento, canales, aleatorio)
        resultado[p.estado] += 1
        db.session.commit()
    return resultado


def _enviar(p, c, momento, canales, aleatorio):
    """Prueba el canal sorteado y, si no se puede, otro canal libre del día (sorteado)."""
    usados_hoy = {g.canal_usado for g in GestionProgramada.query.filter(
        GestionProgramada.socio_id == p.socio_id, GestionProgramada.fecha == p.fecha,
        GestionProgramada.estado == "hecha", GestionProgramada.id != p.id)}
    reservados = {g.canal for g in GestionProgramada.query.filter(
        GestionProgramada.socio_id == p.socio_id, GestionProgramada.fecha == p.fecha,
        GestionProgramada.estado == "pendiente", GestionProgramada.id != p.id)}
    alternos = [x for x in canales if x != p.canal and x not in usados_hoy and x not in reservados]
    aleatorio.shuffle(alternos)
    if "correo" not in {p.canal, *alternos} | usados_hoy | reservados:
        alternos.append("correo")  # medio mínimo: si no hay proveedor de mensajes ni llamadas, sale por correo
    compuesto = componer(p.operacion, "gestion", c)
    motivos = []
    for canal in [p.canal] + alternos:
        n = intentar(p.operacion, "gestion", canal, c, momento, compuesto=compuesto,
                     clave=f"gauto:{p.id}:{canal}",
                     observacion_extra=f"Gestión automática {p.orden} del día: el asesor no registró gestión "
                                       f"hasta las {c['gauto_hora_limite']}. ")
        db.session.flush()
        if n.estado in ("enviado", "simulado"):
            p.estado, p.canal_usado, p.destino, p.notificacion_id = "hecha", canal, n.destino, n.id
            p.detalle = ("Simulada (prueba). " if n.estado == "simulado" else "") + (
                f"Se usó {CANALES[canal]} en lugar de {CANALES[p.canal]}. " if canal != p.canal else "") + \
                "; ".join(motivos)[:300]
            return
        motivos.append(f"{CANALES[canal]}: {n.detalle or n.estado}")
        if n.estado == "error":
            p.estado = "error"
    p.estado = "error" if p.estado == "error" else "omitida"
    p.detalle = "; ".join(motivos)[:500]


def ciclo(momento=None):
    """Lo llama el programador cada minuto: planifica a la hora límite y envía lo que toque."""
    c = config()
    momento = momento or ahora()
    if c["gauto_activa"] == "1" and c.get("gauto_planificado") != momento.date().isoformat():
        if momento.time() >= _hora(c["gauto_hora_limite"], time(15)):
            planificar(momento.date(), momento, c)
    return ejecutar_pendientes(momento, c)


# --------------------------------------------------------------------------
# Pantalla
# --------------------------------------------------------------------------
@bp.route("/gestion-automatica", methods=["GET", "POST"])
@rol_requerido("admin", "lider")
def pantalla():
    c = config()
    if request.method == "POST":
        if current_user.rol != "admin":
            flash("Solo la administración cambia la gestión automática.", "danger")
            return redirect(url_for("gestion_automatica.pantalla"))
        accion = request.form.get("accion", "guardar")
        if accion == "guardar":
            for clave in POR_DEFECTO:
                if clave in CASILLAS:
                    valor = "1" if request.form.get(clave) else "0"
                elif clave == "gauto_canales":
                    valor = ",".join(x for x in request.form.getlist(clave) if x in CANALES)
                else:
                    valor = request.form.get(clave)
                    if valor is None:
                        continue
                    valor = valor.strip()
                db.session.merge(Configuracion(clave=clave, valor=valor))
            auditar("configuracion", "Gestión automática diaria")
            db.session.commit()
            flash("Gestión automática guardada.", "success")
        elif accion == "planificar":
            n = planificar(hoy(), ahora())
            flash(f"Se programaron gestiones automáticas para {n} socio(s) sin gestión del asesor hoy." if n else
                  "No hay socios para programar ahora (día u hora no permitidos, o todos ya fueron gestionados).",
                  "success" if n else "info")
        elif accion == "enviar":
            r = ejecutar_pendientes(ahora())
            flash("Gestiones de la hora: " + (", ".join(f"{ESTADOS[k].lower()}: {v}" for k, v in r.items())
                                              or "ninguna pendiente por ahora") + ".", "success")
        elif accion == "enviar_todo":
            # Para pruebas: envía ya todas las de hoy, sin esperar su hora (respeta igual la norma).
            pend = GestionProgramada.query.filter_by(fecha=hoy(), estado="pendiente").all()
            for p in pend:
                p.programada = min(p.programada, ahora())
            db.session.commit()
            r = ejecutar_pendientes(ahora(), limite=5000)
            flash("Gestiones de hoy enviadas: " + (", ".join(f"{ESTADOS[k].lower()}: {v}" for k, v in r.items())
                                                   or "ninguna pendiente") + ".", "success")
        return redirect(url_for("gestion_automatica.pantalla"))

    fecha = request.args.get("fecha", type=lambda x: datetime.strptime(x, "%Y-%m-%d").date()) or hoy()
    q = GestionProgramada.query.filter_by(fecha=fecha).order_by(GestionProgramada.programada)
    if request.args.get("exportar"):
        return exportar.excel(f"gestion_automatica_{fecha.isoformat()}", "Gestión automática", [
            "Hora programada", "Socio", "Cédula", "Operación", "Responsable", "N.º del día", "Canal sorteado",
            "Canal usado", "Destino", "Estado", "Detalle"],
            [[p.programada, p.socio.nombre, p.socio.cedula, p.operacion.numero,
              p.operacion.asignado_a.nombre if p.operacion.asignado_a else "", p.orden, CANALES.get(p.canal),
              CANALES.get(p.canal_usado, ""), p.destino, ESTADOS.get(p.estado, p.estado), p.detalle]
             for p in q.limit(50000)])
    filas = q.limit(500).all()
    todos = q.all() if len(filas) == 500 else filas
    por_estado = Counter(p.estado for p in todos)
    por_canal = Counter(p.canal_usado for p in todos if p.estado == "hecha")
    por_responsable = defaultdict(set)
    for p in todos:
        resp = p.operacion.asignado_a
        por_responsable[resp.nombre if resp else "Sin responsable"].add(p.socio_id)
    inicio, fin = ventana(fecha, c)
    return render_template(
        "gestion_automatica.html", c=c, CANALES=CANALES, CARTERAS=CARTERAS, ESTADOS=ESTADOS, filas=filas,
        fecha=fecha, por_estado=por_estado, por_canal=por_canal, total_socios=len({p.socio_id for p in todos}),
        por_responsable=sorted(((k, len(v)) for k, v in por_responsable.items()), key=lambda x: -x[1]),
        inicio=inicio, fin=fin, hoy_habil=es_dia_habil(fecha), es_hoy=fecha == hoy(),
        candidatos_ahora=len(candidatos(hoy(), c)) if fecha == hoy() else None)
