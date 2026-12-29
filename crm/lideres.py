"""Funciones que tienen los CRM de cobranza líderes del mercado:

- Mi lista de hoy: a quién gestionar primero, ponderado en porcentajes (ver crm/prelacion.py), y «Siguiente socio».
- Plazos y audiencias judiciales con cálculo de días hábiles y alertas.
- Gastos judiciales (peritajes, descerrajamientos, copias, depositarios…) con tablero de cuánto cuesta cada juicio
  y toda la cartera, y alertas de pago. Son un indicador interno: nunca se cargan al socio.
- Metas mensuales y comparativo de abogados, empresas y gestores.
- WhatsApp con modelos, respetando la norma de contacto y registrando la gestión.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from urllib.parse import quote

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from . import exportar, normas, prelacion
from .auth import operaciones_visibles, puede_ver_operacion, rol_requerido
from .cumplimiento import es_dia_habil, reglas, verificar_contacto
from .models import (CARTERA_POR_DEFECTO, ROLES, TIPOS_GASTO, Acuerdo, clasificar_gasto, Carga, CargaDetalle, Configuracion, Gestion, GastoJudicial, Meta,
                     Operacion, Pago, Plantilla, Plazo, Reclamo, User, db)
from .reclamos import caso_reservado
from .riesgo import COLOR_ESTADO, NOMBRES_ESTADO, NOMBRES_RIESGO
from .utils import a_decimal, a_fecha, a_fecha_hora, ahora, auditar, hoy

bp = Blueprint("lideres", __name__)
CERO = Decimal("0")


# ==========================================================================
# Mi lista de hoy
# ==========================================================================
MAXIMO_POR_BLOQUE = 100  # en pantalla; el Excel lleva la lista completa


def _responsable():
    return request.args.get("responsable", type=int) if current_user.ve_todo else None


@bp.route("/mi-lista")
@login_required
def mi_lista():
    resp = _responsable()
    r = prelacion.lista(current_user, resp)
    pendientes = prelacion.por_gestionar(r)
    if request.args.get("exportar"):
        return _exportar_lista(r)
    usuarios = User.query.filter(User.activo.is_(True), User.recibe_cartera != "ninguna").order_by(User.nombre) \
        .all() if current_user.ve_todo else []
    return render_template("lideres/mi_lista.html", r=r, pendientes=len(pendientes), criterios=prelacion.CRITERIOS,
                           hechos=len(r["hechos"]) + sum(1 for f in r["fija"] if f["hecho"]), usuarios=usuarios,
                           responsable=resp, maximo=MAXIMO_POR_BLOQUE, NOMBRES_ESTADO=NOMBRES_ESTADO,
                           COLOR_ESTADO=COLOR_ESTADO, reparto=reparto_por_responsable(r) if len(usuarios) > 1 and not resp else [])


def reparto_por_responsable(r):
    """[(responsable, pendientes, gestionados hoy, fuera)] para que el administrador vea la lista de cada uno."""
    d = defaultdict(lambda: [0, 0, 0])
    for f in r["fija"] + r["hechos"] + r["fuera"] + [x for _, filas in r["estados"] for x in filas]:
        i = 2 if f["bloque"] == "fuera" else 1 if f["hecho"] else 0
        d[f["op"].asignado_a][i] += 1
    return sorted(((u, *v) for u, v in d.items()), key=lambda x: (x[0] is None, -x[1], x[0].nombre if x[0] else ""))


def _exportar_lista(r):
    nombres = {"fija": "Fecha fija", "hechos": "Gestionado hoy", "fuera": "Fuera de la lista", **NOMBRES_ESTADO}
    filas, n = [], 0
    todas = r["fija"] + [f for _, fs in r["estados"] for f in fs] + r["hechos"] + r["fuera"]
    for f in todas:
        n += 1
        op, partes = f["op"], f["partes"] or {}
        filas.append([n, f["socio"].nombre, f["socio"].cedula, nombres[f["bloque"]], op.numero, op.numero_juicio or "",
                      op.tipo_nombre, NOMBRES_ESTADO[f["estado"]], op.asignado_a.nombre if op.asignado_a else "",
                      op.dias_mora or 0, op.saldo_capital, op.saldo_total, f.get("calif") or "",
                      f.get("prov_hoy"), f.get("prov_prox"), *[partes.get(k) for k in prelacion.CRITERIOS], f["total"],
                      f["motivo"], f["hacer"], "; ".join(f["avisos"]), "Sí" if f["hecho"] else "No"])
    return exportar.excel("mi_lista", "Mi lista de hoy", [
        "Orden", "Socio", "Cédula", "Dónde sale", "Operación", "Juicio", "Tipo de cartera", "Estado de cartera",
        "Responsable", "Días de mora", "Saldo de capital", "Saldo total", "Calificación", "Provisión estimada hoy",
        "Provisión estimada si no paga", *[f"{v} %" for v in prelacion.CRITERIOS.values()], "Prioridad %", "Motivo",
        "Gestión a realizar", "Avisos", "Gestionado hoy"], filas)


@bp.route("/mi-lista/siguiente")
@login_required
def siguiente():
    """Abre la ficha del socio con mayor prioridad que aún no se gestionó hoy (se puede saltar)."""
    clave = "saltados_" + hoy().isoformat()
    saltados = set(session.get(clave, []))
    if request.args.get("saltar", type=int):
        saltados.add(request.args.get("saltar", type=int))
        session[clave] = sorted(saltados)
    for f in prelacion.por_gestionar(prelacion.lista(current_user, _responsable())):
        if f["socio"].id not in saltados:
            return redirect(url_for("main.ficha", socio_id=f["socio"].id, lista=1))
    flash("¡Terminó su lista de hoy! No quedan socios pendientes.", "success")
    return redirect(url_for("lideres.mi_lista"))


@bp.route("/mi-lista/porcentajes", methods=["GET", "POST"])
@login_required
@rol_requerido("admin")
def porcentajes_lista():
    """Qué porcentaje tiene cada criterio en cada estado de cartera, y la tabla de provisión."""
    if request.method == "POST":
        try:
            if request.form.get("restablecer"):
                for clave in (prelacion.CLAVE_PORCENTAJES, prelacion.CLAVE_PROVISION):
                    c = db.session.get(Configuracion, clave)
                    if c:
                        c.valor = None
                auditar("mi_lista_porcentajes", "Vuelve a los porcentajes iniciales", current_user)
            else:
                pct, tabla = prelacion.guardar(request.form)
                auditar("mi_lista_porcentajes", f"Porcentajes: {pct}; provisión: {tabla}", current_user)
            db.session.commit()
            flash("Porcentajes guardados. La lista ya usa los nuevos valores.", "success")
            return redirect(url_for("lideres.porcentajes_lista"))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "danger")
    return render_template("lideres/porcentajes.html", pct=prelacion.porcentajes(), tabla=prelacion.tabla_provision(),
                           criterios=prelacion.CRITERIOS, estados=prelacion.ORDEN_ESTADOS, NOMBRES_ESTADO=NOMBRES_ESTADO,
                           NOMBRES_RIESGO=NOMBRES_RIESGO, COLOR_ESTADO=COLOR_ESTADO, norma=normas.vigente("provision"))


# ==========================================================================
# Plazos y audiencias
# ==========================================================================
TIPOS_PLAZO = {"escrito": "Escrito por ingresar", "audiencia": "Audiencia", "termino": "Término / plazo",
               "diligencia": "Diligencia"}
ESTADOS_PLAZO = {"pendiente": "Pendiente", "vencido": "Vencido sin revisar", "cumplido": "Cumplido",
                 "incumplido": "No se cumplió"}
# Sugerencias para «qué escrito» y «de qué es la audiencia» (se puede escribir cualquier otro)
ESCRITOS_SUGERIDOS = ["Escrito de impulso / insistencia", "Solicitud de citación", "Pago de copias para citar",
                      "Citación por la prensa (declaración juramentada)", "Contestación a excepciones",
                      "Anuncio de prueba", "Solicitud de medidas cautelares", "Solicitud de embargo",
                      "Liquidación / designación de perito", "Objeción al informe pericial", "Solicitud de remate",
                      "Recurso de apelación", "Fundamentación de apelación", "Desistimiento / acuerdo de pago"]
AUDIENCIAS_SUGERIDAS = ["Audiencia única (ejecutivo/monitorio/sumario)", "Audiencia preliminar (ordinario)",
                        "Audiencia de juicio (ordinario)", "Audiencia de ejecución", "Audiencia de calificación de posturas",
                        "Audiencia de apelación", "Audiencia de conciliación / mediación"]


def sumar_dias_habiles(inicio, dias):
    """Fecha en que vence un término de `dias` días hábiles contados desde el día siguiente a `inicio`
    (sin sábados, domingos ni feriados configurados en Cumplimiento normativo)."""
    r = reglas()
    r_judicial = dict(r, dias={0, 1, 2, 3, 4})
    fecha, contados = inicio, 0
    while contados < dias:
        fecha += timedelta(days=1)
        if es_dia_habil(fecha, r_judicial):
            contados += 1
    return fecha


@bp.route("/operacion/<int:op_id>/plazo", methods=["POST"])
@login_required
def nuevo_plazo(op_id):
    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        abort(403)
    f = request.form
    tipo = f.get("tipo") if f.get("tipo") in TIPOS_PLAZO else "termino"
    descripcion = (f.get("descripcion") or "").strip()[:200]
    detalle = (f.get("detalle") or "").strip()[:4000] or None
    try:
        dias_aviso = min(max(int(f.get("dias_aviso") or 3), 0), 30)
    except ValueError:
        dias_aviso = 3
    try:
        if not descripcion:
            raise ValueError({"escrito": "Escriba qué escrito hay que ingresar.",
                              "audiencia": "Escriba de qué es la audiencia."}.get(
                tipo, "Escriba qué término o diligencia es."))
        if tipo in ("termino", "escrito") and f.get("dias"):
            inicio = a_fecha(f.get("fecha_inicio")) or hoy()
            dias = int(f.get("dias"))
            habiles = f.get("habiles", "1") == "1"
            fin = sumar_dias_habiles(inicio, dias) if habiles else inicio + timedelta(days=dias)
            vence = datetime.combine(fin, time(23, 59))
            plazo = Plazo(operacion_id=op.id, tipo=tipo, descripcion=descripcion, fecha_inicio=inicio, dias=dias,
                          habiles=habiles, vence=vence, usuario_id=current_user.id)
            if f.get("vence"):  # hora exacta (p. ej. hasta las 23:59 o la hora límite del sistema judicial)
                plazo.vence = a_fecha_hora(f.get("vence")) or plazo.vence
        else:
            vence = a_fecha_hora(f.get("vence"))
            if not vence:
                raise ValueError("Indique la fecha y hora (o el término en días).")
            plazo = Plazo(operacion_id=op.id, tipo=tipo, descripcion=descripcion, vence=vence,
                          lugar=(f.get("lugar") or "").strip()[:200] or None, usuario_id=current_user.id)
        plazo.detalle, plazo.dias_aviso = detalle, dias_aviso
        db.session.add(plazo)
        auditar("Plazo judicial", f"{op.numero}: {TIPOS_PLAZO[tipo]} · {descripcion} · {plazo.vence:%d/%m/%Y %H:%M}")
        db.session.commit()
        flash(f"{TIPOS_PLAZO[tipo]} registrado: {descripcion}, el {plazo.vence:%d/%m/%Y a las %H:%M}. Se avisará "
              f"desde {dias_aviso} día(s) antes, cada día, hasta que se marque si se cumplió o no.", "success")
    except (ValueError, TypeError) as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("main.ficha", socio_id=op.socio_id) + "#plazos")


@bp.route("/plazo/<int:plazo_id>/cumplido", methods=["POST"])
@login_required
def cumplir_plazo(plazo_id):
    """Revisión del usuario o del administrador: se cumplió, no se cumplió o reabrir. Queda en la bitácora."""
    from .servicios import registrar_gestion

    p = db.get_or_404(Plazo, plazo_id)
    op = p.operacion
    if not puede_ver_operacion(current_user, op):
        abort(403)
    f = request.form
    accion = f.get("resultado") or ("reabrir" if p.cumplido else "cumplido")
    obs = (f.get("observacion") or "").strip()[:400] or None
    if accion == "reabrir":
        p.cumplido, p.resultado, p.fecha_cumplido, p.cerrado_por_id = False, None, None, None
        auditar("Plazo judicial reabierto", f"{op.numero}: {p.titulo}" + (f" · {obs}" if obs else ""))
        flash("Se reabrió: vuelve a avisarse hasta que se revise.", "info")
    elif accion in ("cumplido", "incumplido"):
        if accion == "incumplido" and not obs:
            flash("Indique por qué no se cumplió.", "danger")
            return redirect(request.referrer or url_for("lideres.plazos"))
        p.cumplido, p.resultado, p.fecha_cumplido = True, accion, ahora()
        p.observacion_cierre, p.cerrado_por_id = obs, current_user.id
        auditar("Plazo judicial revisado", f"{op.numero}: {p.titulo} · {ESTADOS_PLAZO[accion]}"
                + (f" · {obs}" if obs else ""))
        # Un escrito ingresado o una audiencia realizada impulsa el proceso: reinicia el conteo de abandono
        if accion == "cumplido" and f.get("avance") == "1" and op.tipo_cartera == "judicial":
            hecho = {"escrito": "Escrito ingresado", "audiencia": "Audiencia realizada"}.get(p.tipo, "Actuación cumplida")
            registrar_gestion(op, current_user, categoria="judicial", tipo="Actuación procesal",
                              estado_procesal=op.estado_procesal, impulso=True,
                              observacion=f"{hecho}: {p.descripcion}" + (f". {obs}" if obs else ""))
        flash(f"Marcado como «{ESTADOS_PLAZO[accion].lower()}».", "success")
    db.session.commit()
    return redirect(request.referrer or url_for("lideres.plazos"))


@bp.route("/plazos")
@login_required
def plazos():
    visibles = operaciones_visibles(current_user, db.session.query(Operacion.id))
    q = Plazo.query.filter(Plazo.operacion_id.in_(visibles))
    ver = request.args.get("ver", "pendientes")
    tipo = request.args.get("tipo") if request.args.get("tipo") in TIPOS_PLAZO else ""
    if tipo:
        q = q.filter(Plazo.tipo == tipo)
    if ver == "pendientes":
        q = q.filter(Plazo.cumplido.is_(False)).order_by(Plazo.vence)
    elif ver == "vencidos":
        q = q.filter(Plazo.cumplido.is_(False), Plazo.vence < ahora()).order_by(Plazo.vence)
    elif ver in ("cumplido", "incumplido"):
        q = q.filter(Plazo.cumplido.is_(True), func.coalesce(Plazo.resultado, "cumplido") == ver) \
            .order_by(Plazo.vence.desc())
    else:
        ver = "todos"
        q = q.order_by(Plazo.vence.desc())
    if request.args.get("exportar"):
        return exportar.excel("plazos_audiencias", "Plazos", [
            "Fecha / vence", "Tipo", "Qué es", "Detalle", "Lugar", "Socio", "Cédula", "Operación", "Juicio", "Juzgado",
            "Responsable", "Estado", "Revisado el", "Revisado por", "Observación"], [
            [p.vence, TIPOS_PLAZO.get(p.tipo, p.tipo), p.descripcion, p.detalle, p.lugar, p.operacion.socio.nombre,
             p.operacion.socio.cedula, p.operacion.numero, p.operacion.numero_juicio, p.operacion.juzgado,
             p.operacion.asignado_a.nombre if p.operacion.asignado_a else "", ESTADOS_PLAZO[p.estado],
             p.fecha_cumplido, p.cerrado_por.nombre if p.cerrado_por else "", p.observacion_cierre]
            for p in q.limit(50000)])
    base = Plazo.query.filter(Plazo.operacion_id.in_(visibles))
    conteo = {"pendientes": base.filter(Plazo.cumplido.is_(False)).count(),
              "vencidos": base.filter(Plazo.cumplido.is_(False), Plazo.vence < ahora()).count(),
              "cumplido": base.filter(Plazo.cumplido.is_(True), func.coalesce(Plazo.resultado, "cumplido") == "cumplido").count(),
              "incumplido": base.filter(Plazo.resultado == "incumplido").count()}
    filas = q.limit(500).all()
    return render_template("lideres/plazos.html", filas=filas, ver=ver, tipo=tipo, conteo=conteo, ahora=ahora(),
                           TIPOS_PLAZO=TIPOS_PLAZO, ESTADOS_PLAZO=ESTADOS_PLAZO)


@bp.route("/abandono")
@login_required
def abandono():
    """Juicios sin sentencia y cuánto llevan sin avance procesal útil (COGEP arts. 245-247)."""
    from .abandono import diario_desde, juicios_sin_impulso, meses_abandono, texto_tiempo, tiempo_sin_gestion

    h = hoy()
    filas = []
    for op, ultimo, meses, limite in juicios_sin_impulso(operaciones_visibles(current_user, Operacion.query), h,
                                                         desde_meses=0):
        m, d = tiempo_sin_gestion(ultimo, h)
        filas.append({"op": op, "ultimo": ultimo, "meses": meses, "limite": limite, "tiempo": texto_tiempo(m, d),
                      "restan": (limite - h).days})
    if request.args.get("exportar"):
        return exportar.excel("riesgo_abandono", "Abandono", [
            "Socio", "Cédula", "Operación", "Juicio", "Juzgado", "Última etapa", "Último avance útil",
            "Tiempo sin gestión útil", "Abandono posible desde", "Días que faltan", "Responsable"], [
            [f["op"].socio.nombre, f["op"].socio.cedula, f["op"].numero, f["op"].numero_juicio, f["op"].juzgado,
             f["op"].estado_procesal, f["ultimo"], f["tiempo"], f["limite"], f["restan"],
             f["op"].asignado_a.nombre if f["op"].asignado_a else ""] for f in filas])
    return render_template("lideres/abandono.html", filas=filas, DIARIO_DESDE=diario_desde(),
                           MESES_ABANDONO=meses_abandono())


# ==========================================================================
# Gastos judiciales (peritajes, publicaciones, citaciones…)
# ==========================================================================
@bp.route("/operacion/<int:op_id>/gasto", methods=["POST"])
@login_required
def nuevo_gasto(op_id):
    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        abort(403)
    valor = a_decimal(request.form.get("valor"))
    concepto = (request.form.get("concepto") or "").strip()[:150]
    tipo = request.form.get("tipo")
    if tipo not in TIPOS_GASTO:
        tipo = clasificar_gasto(concepto) if concepto else None
    if not tipo or not valor or valor <= 0:
        flash("Indique el tipo de gasto y un valor mayor que cero.", "danger")
    else:
        concepto = concepto or TIPOS_GASTO[tipo]
        limite = a_fecha(request.form.get("fecha_limite")) if request.form.get("pendiente") == "1" else None
        # Indicador interno: el gasto NUNCA se carga al socio o deudor (reembolsable siempre en No).
        db.session.add(GastoJudicial(operacion_id=op.id, concepto=concepto, valor=valor, tipo=tipo,
                                     fecha=a_fecha(request.form.get("fecha")) or hoy(),
                                     comprobante=(request.form.get("comprobante") or "").strip()[:100] or None,
                                     reembolsable=False, usuario_id=current_user.id,
                                     pagado=request.form.get("pendiente") != "1", fecha_limite=limite))
        auditar("Gasto judicial", f"{op.numero}: {TIPOS_GASTO[tipo]} · {concepto} {valor}")
        db.session.commit()
        flash("Gasto registrado.", "success")
    return redirect(url_for("main.ficha", socio_id=op.socio_id) + "#gastos")


def _mes(texto):
    try:
        anio, mes = (int(x) for x in (texto or "").split("-"))
        return date(anio, mes, 1)
    except ValueError:
        return hoy().replace(day=1)


def _fin_de_mes(inicio):
    return (inicio.replace(day=28) + timedelta(days=4)).replace(day=1)


def recuperacion_por_responsable(desde, hasta_excl):
    """Recuperación (baja de saldo + salidas) y pagos registrados de cada responsable en el período."""
    datos = defaultdict(lambda: {"reduccion": CERO, "retirado": CERO, "pagos": CERO})
    dets = CargaDetalle.query.join(Carga).filter(Carga.fecha >= desde, Carga.fecha < hasta_excl)
    for d in dets.with_entities(CargaDetalle.resultado, CargaDetalle.saldo_total, CargaDetalle.saldo_anterior,
                                CargaDetalle.asignado_a_id):
        if d.resultado == "retirado":
            datos[d.asignado_a_id]["retirado"] += d.saldo_anterior or 0
        elif d.resultado == "continua" and d.saldo_anterior is not None and d.saldo_total is not None \
                and d.saldo_anterior > d.saldo_total:
            datos[d.asignado_a_id]["reduccion"] += d.saldo_anterior - d.saldo_total
    pagos = db.session.query(func.coalesce(Pago.responsable_id, Operacion.asignado_a_id), func.sum(Pago.monto)) \
        .join(Operacion, Pago.operacion_id == Operacion.id) \
        .filter(Pago.fecha >= desde, Pago.fecha < hasta_excl).group_by(func.coalesce(Pago.responsable_id,
                                                                                       Operacion.asignado_a_id))
    for uid, monto in pagos:
        datos[uid]["pagos"] += monto or 0
    for v in datos.values():
        v["recuperado"] = v["reduccion"] + v["retirado"]
    return datos


@bp.route("/gasto/<int:gasto_id>/pagado", methods=["POST"])
@login_required
def gasto_pagado(gasto_id):
    g = db.get_or_404(GastoJudicial, gasto_id)
    if not puede_ver_operacion(current_user, g.operacion):
        abort(403)
    g.pagado = not g.pagado
    auditar("Gasto judicial", f"{g.operacion.numero}: {g.concepto} {'pagado' if g.pagado else 'pendiente'}")
    db.session.commit()
    return redirect(request.referrer or url_for("lideres.gastos"))


@bp.route("/gastos")
@login_required
def gastos():
    """Tablero de gastos judiciales: cuánto se ha gastado por socio, por juicio y en toda la cartera,
    separado por tipo (peritajes, descerrajamientos, copias, depositarios…), y los pendientes de pago."""
    from . import gastos_judiciales as gj

    filtrados = gj.filtrar(current_user, request.args)
    R = gj.resumir(filtrados)
    if request.args.get("exportar"):
        return exportar.libro("gastos_judiciales", gj.hojas_excel(R, filtrados))
    visibles = operaciones_visibles(current_user, db.session.query(Operacion.id))
    pendientes = GastoJudicial.query.filter(GastoJudicial.operacion_id.in_(visibles), GastoJudicial.pagado.is_(False)) \
        .order_by(GastoJudicial.fecha_limite).all()
    usuarios = []
    if current_user.ve_todo or current_user.rol == "jefe_agencia":
        usuarios = User.query.filter(User.activo.is_(True), User.rol != "admin").order_by(User.nombre).all()
    filtrado = any(request.args.get(k) for k in ("q", "tipo", "responsable", "desde", "hasta"))
    return render_template("lideres/gastos.html", R=R, gastos=filtrados[:300], pendientes=pendientes, h=hoy(),
                           cartera=gj.total_cartera(current_user), filtrado=filtrado, usuarios=usuarios,
                           TIPOS_GASTO=TIPOS_GASTO, meses=gj.meses_grafico(R["meses"]))


# ==========================================================================
# Metas y comparativo de responsables (abogados, empresas, gestores, oficiales)
# ==========================================================================
@bp.route("/comparativo", methods=["GET", "POST"])
@rol_requerido("admin", "lider", "jefe_agencia")
def comparativo():
    inicio = _mes(request.values.get("mes"))
    fin = _fin_de_mes(inicio)
    mes = f"{inicio:%Y-%m}"
    if request.method == "POST" and current_user.rol in ("admin", "lider"):
        for u in User.query.filter(User.rol.in_(list(CARTERA_POR_DEFECTO))):
            rec, acu, ges = (request.form.get(f"{campo}_{u.id}") for campo in ("rec", "acu", "ges"))
            if not any((rec, acu, ges)):
                continue
            m = Meta.query.filter_by(usuario_id=u.id, mes=mes).first() or Meta(usuario_id=u.id, mes=mes)
            m.recuperacion = a_decimal(rec) if rec else None
            m.acuerdos = int(acu) if acu else None
            m.gestiones = int(ges) if ges else None
            db.session.add(m)
        auditar("Metas", f"Metas de {mes} actualizadas")
        db.session.commit()
        flash("Metas guardadas.", "success")
        return redirect(url_for("lideres.comparativo", mes=mes))
    usuarios = User.query.filter(User.rol.in_(list(CARTERA_POR_DEFECTO)), User.activo.is_(True))
    if current_user.rol == "jefe_agencia":
        usuarios = usuarios.filter(User.agencia == current_user.agencia)
    usuarios = usuarios.order_by(User.nombre).all()
    ids = [u.id for u in usuarios] or [0]
    rec = recuperacion_por_responsable(inicio, fin)
    metas = {m.usuario_id: m for m in Meta.query.filter(Meta.mes == mes, Meta.usuario_id.in_(ids))}
    gq = Gestion.query.filter(Gestion.fecha >= inicio, Gestion.fecha < fin, Gestion.usuario_id.in_(ids))

    def por_usuario(query):
        return dict(query.with_entities(Gestion.usuario_id, func.count(Gestion.id)).group_by(Gestion.usuario_id))

    gest = por_usuario(gq)
    contactos = por_usuario(gq.filter(Gestion.interlocutor.in_(("titular", "codeudor", "garante"))))
    promesas = por_usuario(gq.filter(Gestion.resultado.ilike("%promesa%")))
    observadas = por_usuario(gq.filter(Gestion.cumplimiento.isnot(None),
                                       Gestion.cumplimiento != "Contacto iniciado por el socio"))
    acuerdos = dict(db.session.query(Acuerdo.usuario_id, func.count(Acuerdo.id))
                    .filter(Acuerdo.creado >= inicio, Acuerdo.creado < fin, Acuerdo.usuario_id.in_(ids))
                    .group_by(Acuerdo.usuario_id))
    cartera = dict(db.session.query(Operacion.asignado_a_id, func.count(Operacion.id))
                   .filter(Operacion.estado == "activa", Operacion.asignado_a_id.in_(ids)).group_by(Operacion.asignado_a_id))
    saldo = dict(db.session.query(Operacion.asignado_a_id, func.sum(Operacion.saldo_total))
                 .filter(Operacion.estado == "activa", Operacion.asignado_a_id.in_(ids)).group_by(Operacion.asignado_a_id))
    reclamos = dict(db.session.query(Operacion.asignado_a_id, func.count(func.distinct(Reclamo.id)))
                    .join(Reclamo, Reclamo.socio_id == Operacion.socio_id)
                    .filter(Reclamo.fecha >= inicio, Reclamo.fecha < fin, Operacion.asignado_a_id.in_(ids))
                    .group_by(Operacion.asignado_a_id))
    filas = []
    for u in usuarios:
        r = rec.get(u.id, {"recuperado": CERO, "pagos": CERO})
        m = metas.get(u.id)
        avance = round(float(r["recuperado"]) * 100 / float(m.recuperacion), 1) if m and m.recuperacion else None
        g = gest.get(u.id, 0)
        filas.append({"u": u, "cartera": cartera.get(u.id, 0), "saldo": saldo.get(u.id) or CERO, "gestiones": g,
                      "contactabilidad": round(contactos.get(u.id, 0) * 100 / g, 1) if g else 0.0,
                      "promesas": promesas.get(u.id, 0), "acuerdos": acuerdos.get(u.id, 0),
                      "recuperado": r["recuperado"], "pagos": r["pagos"], "meta": m, "avance": avance,
                      "reclamos": reclamos.get(u.id, 0), "observadas": observadas.get(u.id, 0)})
    filas.sort(key=lambda x: (x["avance"] if x["avance"] is not None else -1, x["recuperado"]), reverse=True)
    if request.args.get("exportar"):
        return exportar.excel(f"comparativo_{mes}", "Comparativo", [
            "Responsable", "Rol", "Operaciones", "Saldo", "Gestiones", "Contactabilidad %", "Promesas", "Acuerdos",
            "Recuperado", "Pagos", "Meta de recuperación", "Avance %", "Reclamos", "Gestiones con observación"],
            [[f["u"].nombre, ROLES.get(f["u"].rol), f["cartera"], f["saldo"], f["gestiones"], f["contactabilidad"],
              f["promesas"], f["acuerdos"], f["recuperado"], f["pagos"], f["meta"].recuperacion if f["meta"] else None,
              f["avance"], f["reclamos"], f["observadas"]] for f in filas])
    return render_template("lideres/comparativo.html", filas=filas, mes=mes)


# ==========================================================================
# WhatsApp con modelos
# ==========================================================================
def numero_whatsapp(celular):
    num = "".join(ch for ch in (celular or "") if ch.isdigit())
    if num.startswith("0") and len(num) == 10:
        num = "593" + num[1:]
    return num if len(num) >= 11 else None


@bp.route("/operacion/<int:op_id>/whatsapp", methods=["GET", "POST"])
@login_required
def whatsapp(op_id):
    from .documentos import componer_correo
    from .servicios import registrar_gestion

    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        abort(403)
    socio = op.socio
    numero = numero_whatsapp(socio.celular)
    modelos = Plantilla.query.filter(Plantilla.tipo == "whatsapp", Plantilla.activo.is_(True),
                                     Plantilla.cartera.in_(("todas", op.tipo_cartera))).order_by(Plantilla.nombre).all()
    problemas = verificar_contacto(socio, "mensaje", ahora(), "titular")
    if request.method == "POST":
        texto = (request.form.get("texto") or "").strip()
        if caso_reservado(current_user, op):
            flash("Este socio tiene un reclamo con la cobranza suspendida: solo el administrador puede contactarlo.", "danger")
        elif problemas:
            flash("No se puede enviar ahora según la norma de contacto: " + " ".join(problemas), "danger")
        elif not numero:
            flash("El socio no tiene un celular válido registrado.", "danger")
        elif not texto:
            flash("Escriba el mensaje.", "danger")
        else:
            registrar_gestion(op, current_user, categoria="prejudicial", tipo="Mensaje de WhatsApp",
                              resultado="Mensaje enviado", contacto=numero, observacion=texto[:4000], medio="mensaje",
                              interlocutor="titular", fecha_contacto=ahora())
            db.session.commit()
            return redirect(f"https://wa.me/{numero}?text={quote(texto)}")
        return redirect(url_for("lideres.whatsapp", op_id=op.id))
    modelo = next((m for m in modelos if m.id == request.args.get("modelo_id", type=int)), modelos[0] if modelos else None)
    texto = componer_correo(modelo, op, current_user)[1] if modelo else ""
    return render_template("lideres/whatsapp.html", op=op, socio=socio, numero=numero, modelos=modelos, modelo=modelo,
                           texto=texto, problemas=problemas)
