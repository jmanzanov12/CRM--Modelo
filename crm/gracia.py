"""Meses de gracia: novaciones, refinanciamientos y reestructuraciones (cobranza preventiva).

**Identificar.** La base de carga trae el origen de la operación, los meses de gracia y, si la tiene, una columna
«Novación». Cada caso se muestra con su nombre: novación, refinanciamiento o reestructuración. Una operación
RENOVADA (o sin origen) con meses de gracia sale como «Novación probable» hasta que la administración lo confirme.

**Cuánto falta.** Fin de la gracia y primera cuota, en la ficha, en la pantalla «Meses de gracia» y en cada aviso.
La primera cuota queda fija cuando llega: el core sigue moviendo su próximo pago y no por eso continúa la gracia.

**Avisos automáticos** (los activa la administración): uno por cada mes de gracia, con la invitación a hacer abonos
anticipados voluntarios, y otros antes de la primera cuota. Van al socio por todos los medios disponibles (si no hay
proveedor de mensajes o llamadas, por correo) y al responsable del caso le llega a su correo institucional la lista
de los socios avisados y de los que no se pudo contactar. Respetan la norma de contacto y no se repiten.
"""
import calendar
from collections import defaultdict
from datetime import date, timedelta
from html import escape
from types import SimpleNamespace

from flask import Blueprint, abort, flash, g, has_app_context, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .models import AlivioFinanciero, Configuracion, Notificacion, Operacion, Socio, User, db
from .utils import ahora, auditar, fecha_txt, hoy, normalizar

bp = Blueprint("gracia", __name__)

TIPOS = {
    "novacion": "Novación",
    "probable": "Novación probable",
    "refinanciamiento": "Refinanciamiento",
    "reestructuracion": "Reestructuración",
    "renovada": "Renovación (no es novación)",
    "nueva": "Crédito nuevo con gracia",
}
COLORES = {"novacion": "primary", "probable": "info", "refinanciamiento": "primary", "reestructuracion": "primary",
           "renovada": "secondary", "nueva": "secondary"}
# Los créditos nuevos con gracia se ven, pero no reciben estos avisos.
TIPOS_CON_AVISO = ("novacion", "probable", "refinanciamiento", "reestructuracion")
AVISOS = {
    "gracia_mensual": "Aviso de cada mes de gracia (gracia total)",
    "gracia_capital": "Aviso de cada mes de gracia (solo capital: el interés se sigue pagando)",
    "gracia_fin": "Se acerca la primera cuota",
}
REINTENTO = 5  # días para volver a intentar un aviso que cayó en feriado, fin de semana o sin canal

_ABONO = ("Si lo desea, puede hacer abonos anticipados: deposite o transfiera a su cuenta de ahorros y envíe el comprobante "
          "a {{gracia_comprobante}} para que se aplique a su crédito. Abonar antes puede reducir los intereses. ")
_CIERRE = "{{institucion}}. Nunca le pediremos claves ni códigos."
_SALUDO = "Buenos días. Le saluda el asistente virtual de {{institucion}}. Este mensaje es para {{nombre}}. "
_FALTA = ("El periodo de gracia concluye el {{gracia_fin}} ({{gracia_falta}}) y su primera cuota vence el "
          "{{gracia_primera_cuota}}. ")
POR_DEFECTO = {
    "notif_gracia_activa": "0",
    "notif_gracia_canales": "correo,whatsapp,sms,llamada",
    "notif_gracia_dias_fin": "60,30,15,5",
    "notif_gracia_comprobante": "",
    "notif_gracia_renovadas": "0",
    "notif_gracia_mensual_asunto": "Su crédito está en el mes {{gracia_mes}} de {{gracia_total}} de gracia",
    "notif_gracia_mensual_texto": (
        "Estimado(a) {{nombre}}: su crédito {{operacion}} está en el mes {{gracia_mes}} de {{gracia_total}} de gracia. "
        + _FALTA + _ABONO + _CIERRE),
    "notif_gracia_mensual_guion": (
        _SALUDO + "Su crédito está en el mes {{gracia_mes}} de {{gracia_total}} de gracia. Su primera cuota vence el "
        "{{gracia_primera_cuota}}. Si lo desea, puede hacer abonos anticipados a su cuenta de ahorros y enviar el "
        "comprobante a la institución para que se aplique a su crédito. Nunca le pediremos claves ni códigos. Gracias."),
    "notif_gracia_capital_asunto": "Su crédito está en el mes {{gracia_mes}} de {{gracia_total}} de gracia de capital",
    "notif_gracia_capital_texto": (
        "Estimado(a) {{nombre}}: su crédito {{operacion}} está en el mes {{gracia_mes}} de {{gracia_total}} de gracia de "
        "capital. En este periodo solo paga el interés: su próximo pago vence el {{fecha_proximo_pago}}. " + _FALTA
        + _ABONO + _CIERRE),
    "notif_gracia_capital_guion": (
        _SALUDO + "Su crédito está en el mes {{gracia_mes}} de {{gracia_total}} de gracia de capital. Su próximo pago de "
        "interés vence el {{fecha_proximo_pago}} y su primera cuota completa el {{gracia_primera_cuota}}. Si lo desea, "
        "puede hacer abonos anticipados a su cuenta de ahorros y enviar el comprobante. Nunca le pediremos claves ni "
        "códigos. Gracias."),
    "notif_gracia_fin_asunto": "Su primera cuota vence el {{gracia_primera_cuota}}",
    "notif_gracia_fin_texto": (
        "Estimado(a) {{nombre}}: faltan {{gracia_dias}} días para la primera cuota de su crédito {{operacion}}, que vence "
        "el {{gracia_primera_cuota}}. Le invitamos a tener listos los fondos en su cuenta de ahorros. Si prevé alguna "
        "dificultad, comuníquese antes de esa fecha con {{gracia_comprobante}}. " + _CIERRE),
    "notif_gracia_fin_guion": (
        _SALUDO + "Faltan {{gracia_dias}} días para la primera cuota de su crédito, que vence el "
        "{{gracia_primera_cuota}}. Le invitamos a tener listos los fondos en su cuenta de ahorros. Nunca le pediremos "
        "claves ni códigos. Gracias."),
    "notif_meta_plantilla_gracia": "",
}
CAMPOS = ["nombre", "operacion", "gracia_tipo", "gracia_mes", "gracia_total", "gracia_fin", "gracia_falta", "gracia_dias",
          "gracia_primera_cuota", "gracia_comprobante", "fecha_proximo_pago", "valor_cuota", "responsable",
          "responsable_email", "institucion", "institucion_telefono"]


# --------------------------------------------------------------------------
# Lectura de la base de carga
# --------------------------------------------------------------------------
def normalizar_origen(valor):
    """Texto del core → clave. «RESTRUCTURACION» y «REESTRUCTURADA» son lo mismo. None si no se reconoce."""
    t = normalizar(str(valor)) if valor not in (None, "") else ""
    for parte, clave in (("structur", "reestructuracion"), ("refinanc", "refinanciamiento"), ("renov", "renovada"),
                         ("novac", "novacion"), ("novad", "novacion"), ("nuev", "nueva"), ("original", "nueva")):
        if parte in t:
            return clave
    return None


def leer_novacion(valor):
    """Columna «Novación»: SÍ/NO (o X, 1, 0, «Novación»). None si viene vacía o no se entiende."""
    if isinstance(valor, bool):
        return valor
    t = normalizar(str(valor)) if valor not in (None, "") else ""
    if t in ("no", "n", "0", "0_0", "false", "falso"):
        return False
    if t in ("si", "s", "x", "1", "1_0", "true", "verdadero") or t.startswith("nova"):
        return True
    return None


def sumar_meses(f, meses):
    m = f.month - 1 + meses
    anio, mes = f.year + m // 12, m % 12 + 1
    return date(anio, mes, min(f.day, calendar.monthrange(anio, mes)[1]))


def primera_teorica(op):
    """Concesión + meses de gracia + 1: la primera cuota se paga un mes después de concluida la gracia."""
    return sumar_meses(op.fecha_concesion, op.gracia_meses + 1) if op.gracia_meses and op.fecha_concesion else None


def actualizar(op, fecha=None):
    """Recalcula la primera cuota después de la gracia. Lo llama cada carga de cartera."""
    fecha = fecha or hoy()
    if not op.gracia_meses or op.gracia_meses < 0:
        op.gracia_primera_cuota = None
        return
    actual = op.gracia_primera_cuota
    if actual and actual <= fecha and not (op.fecha_concesion and op.fecha_concesion > actual):
        return  # ya llegó la primera cuota: queda fija aunque el core siga moviendo el próximo pago
    teorica = primera_teorica(op)
    capital = op.fecha_proximo_pago_capital
    if teorica and teorica <= fecha:
        op.gracia_primera_cuota = actual if actual and actual > fecha else teorica
    elif capital and capital > fecha:
        op.gracia_primera_cuota = capital
    else:
        op.gracia_primera_cuota = teorica


# --------------------------------------------------------------------------
# Datos de cada operación
# --------------------------------------------------------------------------
def _renovadas_confirmadas():
    """True si la administración confirmó que toda RENOVADA con meses de gracia es una novación."""
    if not has_app_context():
        return False
    if "gracia_renovadas" not in g:
        reg = db.session.get(Configuracion, "notif_gracia_renovadas")
        g.gracia_renovadas = bool(reg and reg.valor == "1")
    return g.gracia_renovadas


def tipo(op):
    """Clave de TIPOS, o None si es una operación común (sin gracia ni origen especial)."""
    if op.origen_operacion in ("refinanciamiento", "reestructuracion"):
        return op.origen_operacion
    if op.novacion or op.origen_operacion == "novacion" and op.novacion is None:
        return "novacion"
    if not op.gracia_meses:
        return None
    if op.origen_operacion == "nueva":
        return "nueva"
    if op.novacion is False:
        return "renovada"
    return "novacion" if _renovadas_confirmadas() else "probable"


def tipo_nombre(op):
    return TIPOS.get(tipo(op), "")


def _plural(n, uno, varios):
    return f"{n} {uno if n == 1 else varios}"


def periodo_txt(desde, hasta):
    """«2 meses y 5 días» entre dos fechas."""
    if hasta <= desde:
        return "0 días"
    m = (hasta.year - desde.year) * 12 + hasta.month - desde.month
    if sumar_meses(desde, m) > hasta:
        m -= 1
    dias = (hasta - sumar_meses(desde, m)).days
    partes = ([_plural(m, "mes", "meses")] if m else []) + ([_plural(dias, "día", "días")] if dias else [])
    return " y ".join(partes)


def info(op, fecha=None):
    """Datos de la gracia en curso, o None si no tiene o ya llegó la primera cuota."""
    fecha = fecha or hoy()
    primera = op.gracia_primera_cuota
    if not op.gracia_meses or not primera or primera <= fecha or op.estado != "activa":
        return None
    total = op.gracia_meses
    fin = sumar_meses(primera, -1)
    inicio = op.fecha_concesion or sumar_meses(primera, -(total + 1))
    transcurridos = (fecha.year - inicio.year) * 12 + fecha.month - inicio.month
    if sumar_meses(inicio, transcurridos) > fecha:
        transcurridos -= 1
    teorica = primera_teorica(op)
    clave = tipo(op)
    return SimpleNamespace(
        op=op, tipo=clave, tipo_nombre=TIPOS[clave], color=COLORES[clave], total=total, mes=max(1, min(total, transcurridos + 1)),
        inicio=inicio, fin=fin, primera=primera, dias=(primera - fecha).days, dias_fin=(fin - fecha).days,
        concluida=fin <= fecha, falta=periodo_txt(fecha, fin), falta_cuota=periodo_txt(fecha, primera),
        solo_capital=bool(op.fecha_proximo_pago and op.fecha_proximo_pago < primera),
        avance=max(0, min(100, round(100 * (fecha - inicio).days / max(1, (primera - inicio).days)))),
        revisar=bool(teorica and abs((primera - teorica).days) > 31), teorica=teorica)


def en_curso(consulta=None, fecha=None):
    q = consulta if consulta is not None else Operacion.query
    return q.filter(Operacion.estado == "activa", Operacion.gracia_meses > 0,
                    Operacion.gracia_primera_cuota > (fecha or hoy()))


def de_operaciones(operaciones):
    """Gracias en curso de un socio, primero la que tiene más cerca la primera cuota."""
    return sorted((i for i in (info(o) for o in operaciones) if i), key=lambda i: i.primera)


def ultimos_avisos(operaciones):
    """{operacion_id: (fecha, medios, simulado) del último día en que salió un aviso de gracia al socio}"""
    from .notificaciones import CANALES

    ids = [o.id for o in operaciones]
    res = {}
    for n in Notificacion.query.filter(Notificacion.operacion_id.in_(ids or [0]), Notificacion.tipo.in_(AVISOS),
                                       Notificacion.estado.in_(("enviado", "simulado"))).order_by(Notificacion.fecha):
        previo = res.get(n.operacion_id)
        if not previo or previo.fecha.date() != n.fecha.date():
            previo = res[n.operacion_id] = SimpleNamespace(fecha=n.fecha, lista=[], simulado=n.estado == "simulado")
        if CANALES.get(n.canal, n.canal) not in previo.lista:
            previo.lista.append(CANALES.get(n.canal, n.canal))
        previo.medios = ", ".join(previo.lista)
    return res


# --------------------------------------------------------------------------
# Avisos automáticos
# --------------------------------------------------------------------------
def config():
    from .notificaciones import config as config_avisos

    guardado = {k: v for k, v in Configuracion.valores().items() if k in POR_DEFECTO and v is not None}
    return {**config_avisos(), **POR_DEFECTO, **guardado}


def eventos(i, c):
    """[(clave, fecha, tipo de aviso, mes)] de una operación en gracia."""
    from .notificaciones import _lista_numeros

    fin = [(f"fin{d}", i.primera - timedelta(days=d), "gracia_fin", i.total) for d in _lista_numeros(c["notif_gracia_dias_fin"])]
    fin = [e for e in fin if e[1] >= i.inicio]
    mensual = "gracia_capital" if i.solo_capital else "gracia_mensual"
    meses = []
    for n in range(1, i.total + 1):
        dia = sumar_meses(i.inicio, n - 1)
        # si cae junto a un aviso de primera cuota, sale solo ese: no dos mensajes seguidos
        if dia < i.primera and not any(abs((dia - e[1]).days) <= REINTENTO for e in fin):
            meses.append((f"mes{n}", dia, mensual, n))
    return sorted(fin + meses, key=lambda e: e[1])


def datos_aviso(i, c=None, mes=None):
    c = c or config()
    resp = i.op.asignado_a
    comprobante = c["notif_gracia_comprobante"].strip() or (
        f"{resp.nombre} ({resp.email})" if resp and resp.activo and resp.email else "su oficina de la institución")
    return {"gracia_tipo": i.tipo_nombre.lower(), "gracia_mes": mes or i.mes, "gracia_total": i.total,
            "gracia_fin": fecha_txt(i.fin), "gracia_falta": "ya concluyó" if i.concluida else f"faltan {i.falta}",
            "gracia_dias": i.dias, "gracia_primera_cuota": fecha_txt(i.primera), "gracia_comprobante": comprobante}


def avisos_del_dia(fecha=None, c=None):
    """[(info, evento, día, tipo de aviso, mes)] que corresponden hoy y aún no salen."""
    from .reclamos import frena_automaticos

    c = c or config()
    fecha = fecha or hoy()
    hechos = {":".join((n or "").split(":")[:4]) for (n,) in db.session.query(Notificacion.clave).filter(
        Notificacion.tipo.in_(AVISOS), Notificacion.estado.in_(("enviado", "simulado")),
        Notificacion.fecha >= ahora() - timedelta(days=40))}
    diferidos = {x for (x,) in db.session.query(AlivioFinanciero.operacion_id).filter(
        AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_inicio <= fecha, AlivioFinanciero.fecha_fin >= fecha)}
    res = []
    for op in en_curso(fecha=fecha).filter(Operacion.tipo_cartera == "extrajudicial",
                                           db.func.coalesce(Operacion.dias_mora, 0) <= 0).order_by(Operacion.id):
        i = info(op, fecha)
        if i.tipo not in TIPOS_CON_AVISO or op.id in diferidos:
            continue  # con un alivio vigente rige el aviso del alivio
        for evento, dia, aviso, mes in reversed(eventos(i, c)):
            if dia <= fecha <= dia + timedelta(days=REINTENTO):
                if f"gracia:{op.id}:{evento}:{dia.isoformat()}" not in hechos and not frena_automaticos(op):
                    res.append((i, evento, dia, aviso, mes))
                break
    return res


def enviar_automaticas(fecha=None):
    """Lo llama la agenda diaria. Avisa al socio y manda a cada responsable la lista de lo que salió."""
    from .cumplimiento import problemas_de_horario
    from .notificaciones import CANALES, _canales, notificar

    c = config()
    fecha = fecha or hoy()
    res = {"socios": 0, "sin_contacto": 0, "responsables": 0}
    if c["notif_gracia_activa"] != "1" or problemas_de_horario(ahora()):
        return res  # en feriado, fin de semana o fuera de horario se reintenta el siguiente día hábil
    canales = _canales(c["notif_gracia_canales"]) or ["correo"]
    informe = []
    for i, evento, dia, aviso, mes in avisos_del_dia(fecha, c):
        base = f"gracia:{i.op.id}:{evento}:{dia.isoformat()}"
        ya_fallo = Notificacion.query.filter(Notificacion.clave.like(base + ":%")).first() is not None
        creadas = notificar(i.op, aviso, canales, clave=f"{base}:{fecha.isoformat()}", c=c, extra=datos_aviso(i, c, mes))
        salio = [n for n in creadas if n.estado in ("enviado", "simulado")]
        if salio:
            res["socios"] += 1
            informe.append((i, aviso, mes, "Avisado por " + ", ".join(
                CANALES[n.canal] + (" (simulado)" if n.estado == "simulado" else "") for n in salio), True))
        elif creadas and not ya_fallo:  # se informa una vez, no en cada reintento
            res["sin_contacto"] += 1
            motivos = list(dict.fromkeys(n.detalle or n.estado for n in creadas))
            informe.append((i, aviso, mes, "No se pudo avisar: " + " ".join(motivos)[:250], False))
        db.session.commit()
    res["responsables"] = _avisar_responsables(informe, fecha)
    db.session.commit()
    return res


def _avisar_responsables(informe, fecha):
    """Correo a cada oficial, gestor, empresa o abogado con los socios suyos avisados hoy. Lo que no tiene
    responsable va a la administración."""
    from .correo import _enlace_socio, _plantilla, enviar

    por_usuario, admins = defaultdict(list), User.query.filter_by(rol="admin", activo=True).all()
    for fila in informe:
        op = fila[0].op
        destinos = [u for u in (op.asignado_a, op.corresponsable) if u and u.activo] or admins
        for u in {u.id: u for u in destinos}.values():
            por_usuario[u].append(fila)
    enviados = 0
    enc = ["Socio", "Operación", "Tipo", "Mes de gracia", "Falta para concluir", "Primera cuota", "Aviso"]
    for u, filas in por_usuario.items():
        def celdas(salio):
            return [[_enlace_socio(i.op.socio), escape(i.op.numero), escape(i.tipo_nombre), f"{mes} de {i.total}",
                     "Concluida" if i.concluida else i.falta, fecha_txt(i.primera), escape(texto)]
                    for i, _, mes, texto, ok in filas if ok == salio]
        html = _plantilla(
            f"Créditos en meses de gracia: avisos del {fecha_txt(fecha)}",
            f"Hola {escape(u.nombre)}: el CRM avisó hoy a estos socios de su cartera cuánto falta para concluir su "
            "periodo de gracia y que pueden hacer abonos anticipados. Si alguno le envía un comprobante, gestione que se "
            "aplique a su crédito.",
            [("Socios avisados", enc, celdas(True)),
             ("No se pudo avisar: contáctelos o complete sus datos", enc, celdas(False))])
        reg = enviar(u.email, f"Meses de gracia {fecha_txt(fecha)}: {len(filas)} socio(s) de su cartera", html, "gracia",
                     clave=f"gracia:resp:{u.id}:{fecha.isoformat()}", usuario=u)
        enviados += reg.estado == "enviado"
    return enviados


def alertas_gracia(usuario, fecha):
    """[(tipo, nivel, título, detalle, fecha, socio, operación)]: primera cuota en los próximos 30 días."""
    from .auth import operaciones_visibles

    q = en_curso(operaciones_visibles(usuario, Operacion.query), fecha).filter(
        Operacion.gracia_primera_cuota <= fecha + timedelta(days=30)).order_by(Operacion.gracia_primera_cuota).limit(300)
    res = []
    for op in q:
        i = info(op, fecha)
        res.append(("gracia_fin", "warning" if i.dias <= 15 else "info",
                    f"{i.tipo_nombre}: termina la gracia", f"Primera cuota en {_plural(i.dias, 'día', 'días')}, crédito {op.numero}",
                    i.primera, op.socio, op))
    return res


# --------------------------------------------------------------------------
# Pantallas
# --------------------------------------------------------------------------
PLAZOS = {"30": "Primera cuota en 30 días", "90": "En 3 meses", "180": "En 6 meses", "365": "En 12 meses"}
ENCABEZADOS = ["Cédula", "Socio", "Operación", "Agencia", "Tipo", "Gracia", "Meses de gracia", "Mes actual", "Inicio",
               "Concluye la gracia", "Falta para concluir", "Primera cuota", "Días para la primera cuota",
               "Próximo pago", "Valor cuota", "Saldo capital", "Saldo total", "Responsable", "Rol", "Correo del socio",
               "Celular", "Último aviso", "Medio", "Revisar fecha"]


def _visibles():
    from .auth import operaciones_visibles

    return operaciones_visibles(current_user, Operacion.query)


def _filtrar(f):
    q = en_curso(_visibles()).join(Socio).options(db.contains_eager(Operacion.socio), db.joinedload(Operacion.asignado_a))
    if f.get("q"):
        patron = f"%{f['q'].strip()}%"
        q = q.filter(db.or_(Socio.nombre.ilike(patron), Socio.cedula.ilike(patron), Operacion.numero.ilike(patron)))
    if f.get("agencia"):
        q = q.filter(Operacion.agencia == f["agencia"])
    if f.get("responsable", type=int):
        q = q.filter(Operacion.asignado_a_id == f.get("responsable", type=int))
    if f.get("plazo") in PLAZOS:
        q = q.filter(Operacion.gracia_primera_cuota <= hoy() + timedelta(days=int(f["plazo"])))
    lista = [info(o) for o in q.order_by(Operacion.gracia_primera_cuota, Socio.nombre)]
    if f.get("tipo") in TIPOS:
        lista = [i for i in lista if i.tipo == f["tipo"]]
    if f.get("gracia") in ("total", "capital"):
        lista = [i for i in lista if i.solo_capital == (f["gracia"] == "capital")]
    return lista


def resumen(infos):
    por_tipo = {k: 0 for k in TIPOS}
    for i in infos:
        por_tipo[i.tipo] += 1
    return {"total": len(infos), "por_tipo": por_tipo, "saldo": sum((i.op.saldo_capital or 0) for i in infos),
            "plazos": {k: sum(i.dias <= int(k) for i in infos) for k in PLAZOS},
            "solo_capital": sum(i.solo_capital for i in infos), "revisar": sum(i.revisar for i in infos)}


@bp.route("/meses-de-gracia")
@login_required
def lista():
    from . import exportar

    f = request.args
    filtrados = _filtrar(f)
    if f.get("exportar"):
        ult = {}
        for k in range(0, len(filtrados), 500):
            ult.update(ultimos_avisos([i.op for i in filtrados[k:k + 500]]))
        return exportar.excel("meses_de_gracia", "Meses de gracia", ENCABEZADOS, [
            [i.op.socio.cedula, i.op.socio.nombre, i.op.numero, i.op.agencia, i.tipo_nombre,
             "Solo capital" if i.solo_capital else "Total", i.total, i.mes, i.inicio, i.fin,
             "Concluida" if i.concluida else i.falta, i.primera, i.dias, i.op.fecha_proximo_pago, i.op.valor_cuota,
             i.op.saldo_capital, i.op.saldo_total, i.op.asignado_a.nombre if i.op.asignado_a else "",
             i.op.asignado_a.rol_nombre if i.op.asignado_a else "", i.op.socio.email, i.op.socio.celular,
             ult[i.op.id].fecha if i.op.id in ult else None, ult[i.op.id].medios if i.op.id in ult else "",
             "Sí" if i.revisar else ""] for i in filtrados])
    por_pagina = 100
    paginas = max(1, -(-len(filtrados) // por_pagina))
    pagina = max(1, min(f.get("page", 1, type=int), paginas))
    visibles = filtrados[(pagina - 1) * por_pagina:pagina * por_pagina]
    con_filtro = any(f.get(k) for k in ("q", "agencia", "responsable", "plazo", "tipo", "gracia"))
    todos = [info(o) for o in en_curso(_visibles())] if con_filtro else filtrados
    ids = {i.op.asignado_a_id for i in todos}
    return render_template(
        "gracia/lista.html", infos=visibles, total=len(filtrados), pagina=pagina, paginas=paginas, R=resumen(todos), f=f,
        TIPOS=TIPOS, PLAZOS=PLAZOS, COLORES=COLORES, ultimos=ultimos_avisos([i.op for i in visibles]), c=config(),
        agencias=sorted({i.op.agencia for i in todos if i.op.agencia}),
        responsables=User.query.filter(User.id.in_([x for x in ids if x] or [0])).order_by(User.nombre).all(),
        sin_fecha=_visibles().filter(Operacion.estado == "activa", Operacion.gracia_meses > 0,
                                     Operacion.gracia_primera_cuota.is_(None)).count())


@bp.route("/meses-de-gracia/<int:op_id>/novacion", methods=["POST"])
@login_required
def confirmar(op_id):
    """La administración confirma o descarta que una operación con gracia sea novación."""
    if current_user.rol != "admin":
        abort(403)
    op = db.get_or_404(Operacion, op_id)
    es = request.form.get("novacion") == "1"
    op.novacion = es
    auditar("novacion", f"Operación {op.numero}: {'confirmada como novación' if es else 'no es novación'}")
    db.session.commit()
    flash(f"Operación {op.numero}: " + ("queda identificada como novación." if es else
                                         "no es novación; no recibirá los avisos de meses de gracia."), "success")
    return redirect(url_for("main.ficha", socio_id=op.socio_id))


@bp.route("/admin/avisos-gracia", methods=["GET", "POST"])
@login_required
def configurar():
    from .notificaciones import CANALES, PROVEEDORES, _canales, _lista_numeros, simulando

    if current_user.rol != "admin":
        abort(403)
    if request.method == "POST":
        if request.form.get("accion") == "enviar_hoy":
            r = enviar_automaticas()
            flash(f"Socios avisados: {r['socios']}. No se pudo avisar: {r['sin_contacto']}. Correos a responsables: "
                  f"{r['responsables']}." + ("" if config()["notif_gracia_activa"] == "1" else " Los avisos están apagados."),
                  "success")
            return redirect(url_for("gracia.configurar"))
        for clave in POR_DEFECTO:
            if clave in ("notif_gracia_activa", "notif_gracia_renovadas"):
                valor = "1" if request.form.get(clave) else "0"
            elif clave == "notif_gracia_canales":
                valor = ",".join(_canales(",".join(request.form.getlist(clave)))) or "correo"
            elif clave == "notif_gracia_dias_fin":
                valor = ",".join(str(x) for x in reversed(_lista_numeros(request.form.get(clave))))
            else:
                valor = request.form.get(clave)
                if valor is None:
                    continue
                valor = valor.strip()
                if not valor and POR_DEFECTO[clave]:
                    valor = POR_DEFECTO[clave]  # un mensaje vacío vuelve al texto de fábrica
            db.session.merge(Configuracion(clave=clave, valor=valor))
        auditar("configuracion", "Avisos de meses de gracia: "
                + ("activados" if request.form.get("notif_gracia_activa") else "apagados"))
        db.session.commit()
        g.pop("gracia_renovadas", None)
        flash("Avisos de meses de gracia guardados.", "success")
        return redirect(url_for("gracia.configurar"))
    c = config()
    return render_template("gracia/configurar.html", c=c, AVISOS=AVISOS, CANALES=CANALES, CAMPOS=CAMPOS,
                           hoy_salen=len(avisos_del_dia(c=c)), simulando=simulando(c),
                           sin_proveedor=[CANALES[k] for k in ("whatsapp", "sms", "llamada")
                                          if c[f"notif_{k}_proveedor"] not in PROVEEDORES
                                          or c[f"notif_{k}_proveedor"] == "ninguno"])
