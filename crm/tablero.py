"""Tablero de indicadores (recuperación y gestión) y exportación del histórico.

Cómo se mide la recuperación (todo sale de las cargas de cartera y de los pagos):
  * Baja de saldo: en cada carga, cuánto bajó el saldo de las operaciones que continúan
    respecto de la carga anterior.
  * Salidas de cartera: saldo que tenían las operaciones que dejaron de venir en una carga
    completa (normalmente canceladas; también pueden ser castigos o refinanciamientos).
  * Pagos registrados: pagos ingresados en el CRM o informados por el core vía API.
Para agregar un indicador: calcúlelo en `indicadores()`, muéstrelo en templates/tablero.html
y agréguelo a la exportación en `exportar_tablero()`.
"""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from flask import Blueprint, abort, current_app, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from . import exportar, riesgo
from .auth import operaciones_visibles, puede_ver_socio
from .models import (FORMALIDADES, TIPOS_CARTERA, TIPOS_PROCESO, Reclamo, Acuerdo, Carga, CargaDetalle, Catalogo, CuotaAcuerdo, Documento, Gestion,
                     HistorialAsignacion, Operacion, Pago, Socio, User, db)
from .servicios import PALABRAS_CONTACTO, TIPO_ACTUALIZACION_DATOS
from .utils import a_fecha, hoy

bp = Blueprint("tablero", __name__)

TRAMOS_MORA = [(0, 30, "0 a 30"), (31, 90, "31 a 90"), (91, 180, "91 a 180"), (181, 360, "181 a 360"),
               (361, None, "Más de 360")]
CERO = Decimal("0")


# --------------------------------------------------------------------------
# Filtros comunes
# --------------------------------------------------------------------------
def _filtros():
    h = hoy()
    f = request.args
    try:
        desde = a_fecha(f.get("desde")) or h - timedelta(days=30)
        hasta = a_fecha(f.get("hasta")) or h
    except ValueError:
        desde, hasta = h - timedelta(days=30), h
    return {
        "desde": desde, "hasta": hasta, "tipo": f.get("tipo") or "",
        "responsable": f.get("responsable", type=int), "agencia": f.get("agencia") or "",
    }


def _operaciones(flt):
    """Operaciones (activas y retiradas) que el usuario puede ver, con los filtros del tablero."""
    q = operaciones_visibles(current_user, Operacion.query)
    if flt["tipo"]:
        q = q.filter(Operacion.tipo_cartera == flt["tipo"])
    if flt["responsable"]:
        q = q.filter(Operacion.asignado_a_id == flt["responsable"])
    if flt["agencia"]:
        q = q.filter(Operacion.agencia == flt["agencia"])
    return q


def _rango(q, columna, flt):
    return q.filter(columna >= flt["desde"], columna < flt["hasta"] + timedelta(days=1))


def _pct(a, b):
    return round(float(a) * 100 / float(b), 1) if b else 0.0


# --------------------------------------------------------------------------
# Cálculo de indicadores
# --------------------------------------------------------------------------
def indicadores(flt):
    ops = _operaciones(flt)
    ids = ops.with_entities(Operacion.id).subquery()
    en_scope = db.session.query(ids.c.id)
    activas = ops.filter(Operacion.estado == "activa")
    nombres = {u.id: u.nombre for u in User.query.all()}
    r = {}

    # ---------------- Cartera actual ----------------
    r["activas"] = activas.count()
    r["saldo_activo"] = activas.with_entities(func.coalesce(func.sum(Operacion.saldo_total), 0)).scalar() or CERO
    r["socios_activos"] = activas.with_entities(func.count(func.distinct(Operacion.socio_id))).scalar()
    r["en_mora"], r["saldo_en_mora"] = (activas.filter(Operacion.dias_mora > 0).order_by(None)
                                        .with_entities(func.count(Operacion.id),
                                                       func.coalesce(func.sum(Operacion.saldo_total), 0)).one())
    r["judicial"] = activas.filter(Operacion.tipo_cartera == "judicial").count()
    r["extrajudicial"] = activas.filter(Operacion.tipo_cartera == "extrajudicial").count()

    # ---------------- Recuperación por cargas ----------------
    dets = _rango(CargaDetalle.query.join(Carga).filter(CargaDetalle.operacion_id.in_(en_scope)), Carga.fecha, flt)
    reduccion = retirado = aumento = CERO
    n_bajaron = n_retiradas = n_subieron = 0
    por_resp = defaultdict(lambda: {"reduccion": CERO, "retirado": CERO, "pagos": CERO})
    for d in dets.with_entities(CargaDetalle.resultado, CargaDetalle.saldo_total, CargaDetalle.saldo_anterior,
                                CargaDetalle.asignado_a_id):
        if d.resultado == "retirado":
            retirado += d.saldo_anterior or 0
            n_retiradas += 1
            por_resp[d.asignado_a_id]["retirado"] += d.saldo_anterior or 0
        elif d.resultado == "continua" and d.saldo_anterior is not None and d.saldo_total is not None:
            dif = d.saldo_anterior - d.saldo_total
            if dif > 0:
                reduccion += dif
                n_bajaron += 1
                por_resp[d.asignado_a_id]["reduccion"] += dif
            elif dif < 0:
                aumento += -dif
                n_subieron += 1
    pagos_q = _rango(Pago.query.filter(Pago.operacion_id.in_(en_scope)), Pago.fecha, flt)
    pagos_total = pagos_q.with_entities(func.coalesce(func.sum(Pago.monto), 0)).scalar() or CERO
    for op_resp, monto in pagos_q.join(Operacion, Pago.operacion_id == Operacion.id) \
            .with_entities(Operacion.asignado_a_id, func.sum(Pago.monto)).group_by(Operacion.asignado_a_id):
        por_resp[op_resp]["pagos"] += monto or 0
    recuperado = reduccion + retirado
    r.update(reduccion=reduccion, retirado=retirado, aumento=aumento, recuperado=recuperado,
             n_bajaron=n_bajaron, n_retiradas=n_retiradas, n_subieron=n_subieron, pagos=pagos_total,
             tasa_recuperacion=_pct(recuperado, r["saldo_activo"] + recuperado))

    saldo_resp = dict(activas.with_entities(Operacion.asignado_a_id, func.sum(Operacion.saldo_total))
                      .group_by(Operacion.asignado_a_id).all())
    ops_resp = dict(activas.with_entities(Operacion.asignado_a_id, func.count(Operacion.id))
                    .group_by(Operacion.asignado_a_id).all())
    filas = []
    for uid in set(por_resp) | set(saldo_resp):
        v = por_resp[uid]
        rec = v["reduccion"] + v["retirado"]
        saldo = saldo_resp.get(uid) or CERO
        filas.append({"responsable": nombres.get(uid, "Sin asignar"), "operaciones": ops_resp.get(uid, 0),
                      "saldo": saldo, "reduccion": v["reduccion"], "retirado": v["retirado"], "recuperado": rec,
                      "pagos": v["pagos"], "tasa": _pct(rec, saldo + rec)})
    r["recuperacion_responsable"] = sorted(filas, key=lambda x: x["recuperado"], reverse=True)

    # Evolución del saldo de la cartera en las cargas completas
    cargas = Carga.query.filter(Carga.modo == "completa", Carga.fecha < flt["hasta"] + timedelta(days=1))
    if flt["tipo"]:
        cargas = cargas.filter(Carga.tipo_cartera == flt["tipo"])
    cargas = list(reversed(cargas.order_by(Carga.fecha.desc()).limit(24).all()))
    sumas = dict(
        db.session.query(CargaDetalle.carga_id, func.sum(CargaDetalle.saldo_total))
        .filter(CargaDetalle.carga_id.in_([c.id for c in cargas]), CargaDetalle.operacion_id.in_(en_scope),
                CargaDetalle.resultado.notin_(["retirado", "error"]))
        .group_by(CargaDetalle.carga_id).all()
    ) if cargas else {}
    r["evolucion"] = [{"fecha": c.fecha, "tipo": c.tipo_cartera, "saldo": sumas.get(c.id) or CERO,
                       "carga": c.id} for c in cargas]

    # Tramos de mora
    tramos = []
    for minimo, maximo, etiqueta in TRAMOS_MORA:
        q = activas.filter(func.coalesce(Operacion.dias_mora, 0) >= minimo)
        if maximo is not None:
            q = q.filter(func.coalesce(Operacion.dias_mora, 0) <= maximo)
        n, saldo = q.with_entities(func.count(Operacion.id), func.coalesce(func.sum(Operacion.saldo_total), 0)).one()
        tramos.append({"tramo": etiqueta, "operaciones": n, "saldo": saldo or CERO})
    r["tramos_mora"] = tramos

    # ---------------- Acuerdos y actas ----------------
    acuerdos = _rango(Acuerdo.query.filter(Acuerdo.operacion_id.in_(en_scope)), Acuerdo.fecha, flt) \
        .options(joinedload(Acuerdo.cuotas)).all()
    por_estado = Counter(a.estado for a in acuerdos)
    r["acuerdos_periodo"] = len(acuerdos)
    r["acuerdos_estado"] = {e: por_estado.get(e, 0) for e in ("vigente", "cumplido", "incumplido", "anulado")}
    r["acuerdos_monto"] = sum((a.monto_total or 0 for a in acuerdos), CERO)
    r["acuerdos_pagado"] = sum((a.total_pagado for a in acuerdos), CERO)
    actas = [a for a in acuerdos if a.tipo == "acta"]
    r["actas"] = len(actas)
    r["actas_monto"] = sum((a.monto_total or 0 for a in actas), CERO)
    r["tasa_cumplimiento_acuerdos"] = _pct(por_estado.get("cumplido", 0),
                                           por_estado.get("cumplido", 0) + por_estado.get("incumplido", 0))
    vigentes = Acuerdo.query.filter(Acuerdo.operacion_id.in_(en_scope), Acuerdo.estado == "vigente")
    r["vigentes_total"] = vigentes.count()
    r["vigentes_en_riesgo"] = vigentes.join(CuotaAcuerdo).filter(
        CuotaAcuerdo.fecha_vencimiento < hoy(),
        func.coalesce(CuotaAcuerdo.monto_pagado, 0) < CuotaAcuerdo.monto).distinct().count()
    r["casos_con_acuerdo"] = vigentes.with_entities(func.count(func.distinct(Acuerdo.operacion_id))).scalar()

    # ---------------- Promesas de pago ----------------
    promesas = _rango(Gestion.query.filter(Gestion.operacion_id.in_(en_scope), Gestion.fecha_promesa.isnot(None)),
                      Gestion.fecha, flt).all()
    pagos_por_op = defaultdict(list)
    for op_id, fecha in db.session.query(Pago.operacion_id, Pago.fecha).filter(
            Pago.operacion_id.in_([p.operacion_id for p in promesas] or [0])):
        pagos_por_op[op_id].append(fecha)
    bajas_por_op = defaultdict(list)
    for op_id, fecha in db.session.query(CargaDetalle.operacion_id, Carga.fecha).join(Carga).filter(
            CargaDetalle.operacion_id.in_([p.operacion_id for p in promesas] or [0]),
            CargaDetalle.saldo_total < CargaDetalle.saldo_anterior):
        bajas_por_op[op_id].append(fecha.date())
    cumplidas = incumplidas = pendientes = 0
    monto_prometido = CERO
    for p in promesas:
        monto_prometido += p.monto_promesa or 0
        desde_promesa = p.fecha.date()
        pago = any(f >= desde_promesa for f in pagos_por_op[p.operacion_id] + bajas_por_op[p.operacion_id])
        if pago:
            cumplidas += 1
        elif p.fecha_promesa < hoy():
            incumplidas += 1
        else:
            pendientes += 1
    r.update(promesas=len(promesas), promesas_cumplidas=cumplidas, promesas_incumplidas=incumplidas,
             promesas_pendientes=pendientes, monto_prometido=monto_prometido,
             tasa_promesas=_pct(cumplidas, cumplidas + incumplidas))

    # ---------------- Gestión ----------------
    gest = _rango(Gestion.query.filter(Gestion.operacion_id.in_(en_scope)), Gestion.fecha, flt)
    r["gestiones"] = gest.count()
    gest_activas = gest.join(Operacion, Gestion.operacion_id == Operacion.id).filter(Operacion.estado == "activa")
    r["ops_gestionadas"] = gest_activas.with_entities(func.count(func.distinct(Gestion.operacion_id))).scalar()
    r["cobertura"] = _pct(r["ops_gestionadas"], r["activas"])
    con_resultado = gest.filter(Gestion.resultado.isnot(None), Gestion.tipo != TIPO_ACTUALIZACION_DATOS)
    efectivas = con_resultado.filter(db.or_(*[Gestion.resultado.ilike(f"%{p}%") for p in PALABRAS_CONTACTO]))
    r["contactos_efectivos"] = efectivas.count()
    r["contactabilidad"] = _pct(r["contactos_efectivos"], con_resultado.count())
    actualizaciones = gest.filter(Gestion.tipo == TIPO_ACTUALIZACION_DATOS)
    r["datos_nuevos"] = actualizaciones.count()
    r["socios_datos_nuevos"] = actualizaciones.with_entities(func.count(func.distinct(Gestion.socio_id))).scalar()
    limite = hoy() - timedelta(days=current_app.config["DIAS_SIN_GESTION"])
    r["sin_gestion"] = activas.filter(db.or_(Operacion.ultima_gestion.is_(None),
                                             Operacion.ultima_gestion < limite)).count()
    r["gestiones_dia"] = [{"fecha": a_fecha(d) if isinstance(d, str) else d, "gestiones": n} for d, n in
                          gest.with_entities(func.date(Gestion.fecha), func.count(Gestion.id))
                          .group_by(func.date(Gestion.fecha)).order_by(func.date(Gestion.fecha))]
    r["gestiones_tipo"] = [{"tipo": t, "gestiones": n} for t, n in
                           gest.with_entities(Gestion.tipo, func.count(Gestion.id)).group_by(Gestion.tipo)
                           .order_by(func.count(Gestion.id).desc())]
    r["gestiones_resultado"] = [{"resultado": t or "Sin resultado", "gestiones": n} for t, n in
                                gest.filter(Gestion.categoria == "prejudicial").with_entities(Gestion.resultado, func.count(Gestion.id))
                                .group_by(Gestion.resultado).order_by(func.count(Gestion.id).desc())]
    acuerdos_usuario = Counter(a.usuario_id for a in acuerdos)
    gestion_usuario = []
    ops_activas_usuario = dict(gest_activas.filter(Operacion.asignado_a_id == Gestion.usuario_id)
                               .with_entities(Gestion.usuario_id, func.count(func.distinct(Gestion.operacion_id)))
                               .group_by(Gestion.usuario_id).all())
    for uid, total, ops_n in gest.with_entities(Gestion.usuario_id, func.count(Gestion.id),
                                                func.count(func.distinct(Gestion.operacion_id))) \
            .group_by(Gestion.usuario_id):
        efect = efectivas.filter(Gestion.usuario_id == uid).count()
        con_res = con_resultado.filter(Gestion.usuario_id == uid).count()
        promesas_u = sum(1 for p in promesas if p.usuario_id == uid)
        asignadas = ops_resp.get(uid, 0)
        gestion_usuario.append({"responsable": nombres.get(uid, "?"), "gestiones": total, "operaciones": ops_n,
                                "asignadas": asignadas,
                                "cobertura": _pct(ops_activas_usuario.get(uid, 0), asignadas) if asignadas else None,
                                "contactabilidad": _pct(efect, con_res), "promesas": promesas_u,
                                "acuerdos": acuerdos_usuario.get(uid, 0)})
    r["gestion_responsable"] = sorted(gestion_usuario, key=lambda x: x["gestiones"], reverse=True)

    # ---------------- Judicial ----------------
    judiciales = activas.filter(Operacion.tipo_cartera == "judicial")
    conteo = dict(judiciales.with_entities(Operacion.estado_procesal, func.count(Operacion.id))
                  .group_by(Operacion.estado_procesal).all())
    orden = Catalogo.valores("estado_procesal")
    etapas = [{"estado": e, "operaciones": conteo.pop(e)} for e in orden if e in conteo]
    etapas += [{"estado": e or "Sin estado registrado", "operaciones": n} for e, n in conteo.items()]
    r["etapas_procesales"] = etapas
    r["avances_procesales"] = gest.filter(Gestion.categoria == "judicial", Gestion.estado_procesal.isnot(None)).count()
    r["juicios_sin_avance"] = judiciales.filter(db.or_(
        Operacion.fecha_estado_procesal.is_(None), Operacion.fecha_estado_procesal < hoy() - timedelta(days=60))).count()
    r["juicios_con_acuerdo"] = vigentes.join(Operacion, Acuerdo.operacion_id == Operacion.id) \
        .filter(Operacion.tipo_cartera == "judicial").count()

    r.update(_casos(activas, nombres))
    r.update(_riesgo(flt, en_scope, activas, acuerdos))
    return r


def _tramo(dias):
    dias = dias or 0
    for minimo, maximo, etiqueta in TRAMOS_MORA:
        if dias >= minimo and (maximo is None or dias <= maximo):
            return etiqueta
    return TRAMOS_MORA[-1][2]


def _distribucion(filas, clave, orden=None):
    """Agrupa casos: [{grupo, casos, socios, saldo, vencido, pct}] ordenado por `orden` o por saldo."""
    g = defaultdict(lambda: {"casos": 0, "socios": set(), "saldo": CERO, "vencido": CERO})
    total = CERO
    for f in filas:
        k = clave(f) or "Sin dato"
        g[k]["casos"] += 1
        g[k]["socios"].add(f["socio_id"])
        g[k]["saldo"] += f["saldo"]
        g[k]["vencido"] += f["vencido"]
        total += f["saldo"]
    claves = [k for k in orden if k in g] + [k for k in g if k not in orden] if orden else \
        sorted(g, key=lambda k: g[k]["saldo"], reverse=True)
    return [{"grupo": k, "casos": g[k]["casos"], "socios": len(g[k]["socios"]), "saldo": g[k]["saldo"],
             "vencido": g[k]["vencido"], "pct": _pct(g[k]["saldo"], total)} for k in claves]


def _casos(activas, nombres):
    """Conteos de la cartera activa: con o sin acuerdo, con o sin juicio, formales o verbales, etc."""
    hoy_ = hoy()
    vig = {}
    for op_id, tipo, formalidad in db.session.query(Acuerdo.operacion_id, Acuerdo.tipo, Acuerdo.formalidad) \
            .filter(Acuerdo.estado == "vigente"):
        vig[op_id] = "formal" if tipo == "acta" else (formalidad or "sin_clasificar"), tipo
    promesas = {op_id for (op_id,) in db.session.query(Gestion.operacion_id)
                .filter(Gestion.fecha_promesa >= hoy_).distinct()}
    reclamos_socio = {sid for (sid,) in db.session.query(Reclamo.socio_id).filter(Reclamo.cerrado.isnot(True))}
    filas = []
    for o in activas.with_entities(Operacion.id, Operacion.socio_id, Operacion.tipo_cartera, Operacion.numero_juicio,
                                   Operacion.tipo_proceso, Operacion.estado_procesal, Operacion.agencia,
                                   Operacion.producto, Operacion.asignado_a_id, Operacion.saldo_total,
                                   Operacion.saldo_vencido, Operacion.dias_mora, Operacion.cuotas_vencidas,
                                   Operacion.calificacion):
        ac = vig.get(o.id)
        filas.append({
            "id": o.id, "socio_id": o.socio_id, "tipo_cartera": o.tipo_cartera, "juicio": bool(o.numero_juicio),
            "tipo_proceso": o.tipo_proceso, "estado_procesal": o.estado_procesal, "agencia": o.agencia,
            "producto": o.producto, "responsable": nombres.get(o.asignado_a_id, "Sin asignar"),
            "saldo": o.saldo_total or CERO, "vencido": o.saldo_vencido or CERO, "dias": o.dias_mora or 0,
            "cuotas": o.cuotas_vencidas or 0, "calif": riesgo.calificacion(o.dias_mora, o.producto, o.calificacion),
            "acuerdo": ac[0] if ac else None, "acta": bool(ac and ac[1] == "acta"),
            "promesa": o.id in promesas, "reclamo": o.socio_id in reclamos_socio,
        })
    n = len(filas)
    cuenta = lambda cond: sum(1 for f in filas if cond(f))  # noqa: E731
    con_acuerdo = cuenta(lambda f: f["acuerdo"])
    judiciales = [f for f in filas if f["tipo_cartera"] == "judicial"]
    conteos = [
        ("Casos activos", n),
        ("Casos con acuerdo vigente", con_acuerdo),
        ("Casos sin acuerdo", n - con_acuerdo),
        ("Acuerdos vigentes formales (escritos y firmados)", cuenta(lambda f: f["acuerdo"] == "formal")),
        ("Acuerdos vigentes verbales", cuenta(lambda f: f["acuerdo"] == "verbal")),
        ("Acuerdos vigentes sin clasificar", cuenta(lambda f: f["acuerdo"] == "sin_clasificar")),
        ("Actas transaccionales vigentes", cuenta(lambda f: f["acta"])),
        ("Casos con número de juicio", cuenta(lambda f: f["juicio"])),
        ("Casos judiciales sin número de juicio", sum(1 for f in judiciales if not f["juicio"])),
        ("Casos extrajudiciales", n - len(judiciales)),
        ("Casos con juicio y acuerdo", cuenta(lambda f: f["juicio"] and f["acuerdo"])),
        ("Casos con juicio sin acuerdo", cuenta(lambda f: f["juicio"] and not f["acuerdo"])),
        ("Casos con saldo vencido", cuenta(lambda f: f["vencido"] > 0)),
        ("Casos con cuotas atrasadas", cuenta(lambda f: f["cuotas"] > 0)),
        ("Casos al día (0 días de mora)", cuenta(lambda f: f["dias"] == 0)),
        ("Casos con promesa de pago pendiente", cuenta(lambda f: f["promesa"])),
        ("Casos con reclamo abierto", cuenta(lambda f: f["reclamo"])),
    ]
    situacion = lambda f: ("Con juicio" if f["juicio"] else ("Judicial sin número" if f["tipo_cartera"] == "judicial"  # noqa: E731
                           else "Extrajudicial")) + (" · con acuerdo" if f["acuerdo"] else " · sin acuerdo")
    dimensiones = {
        "situacion": ("Situación (juicio y acuerdo)", _distribucion(filas, situacion)),
        "acuerdo": ("Forma del acuerdo vigente", _distribucion(
            filas, lambda f: FORMALIDADES.get(f["acuerdo"], "Sin acuerdo").split(" (")[0] if f["acuerdo"] else "Sin acuerdo")),
        "calificacion": ("Calificación de riesgo", _distribucion(filas, lambda f: f["calif"], riesgo.CALIFICACIONES)),
        "tramo": ("Tramo de mora", _distribucion(filas, lambda f: _tramo(f["dias"]), [t[2] for t in TRAMOS_MORA])),
        "cartera": ("Tipo de cartera", _distribucion(filas, lambda f: TIPOS_CARTERA.get(f["tipo_cartera"], f["tipo_cartera"]))),
        "tipo_proceso": ("Tipo de proceso", _distribucion(
            judiciales, lambda f: TIPOS_PROCESO.get(f["tipo_proceso"], f["tipo_proceso"] or "Sin tipo").split(" (")[0])),
        "etapa": ("Etapa procesal", _distribucion(judiciales, lambda f: f["estado_procesal"] or "Sin etapa registrada")),
        "agencia": ("Agencia", _distribucion(filas, lambda f: f["agencia"])),
        "producto": ("Producto", _distribucion(filas, lambda f: f["producto"])),
        "responsable": ("Responsable", _distribucion(filas, lambda f: f["responsable"])),
    }
    return {"conteos_casos": conteos, "dimensiones": dimensiones}


def _riesgo(flt, en_scope, activas, acuerdos):
    """Calificación de riesgo: cartera actual y en qué calificación pagaron los socios."""
    pagos = _rango(Pago.query.filter(Pago.operacion_id.in_(en_scope)), Pago.fecha, flt) \
        .join(Operacion, Pago.operacion_id == Operacion.id) \
        .with_entities(Pago.calificacion, Pago.dias_mora, Pago.monto, Pago.socio_id, Operacion.producto).all()
    g = defaultdict(lambda: {"pagos": 0, "monto": CERO, "socios": set(), "dias": 0})
    total = CERO
    for p in pagos:
        c = riesgo.normalizar_calificacion(p.calificacion) or riesgo.calcular(p.dias_mora, p.producto)
        g[c]["pagos"] += 1
        g[c]["monto"] += p.monto or 0
        g[c]["socios"].add(p.socio_id)
        g[c]["dias"] += p.dias_mora or 0
        total += p.monto or 0
    pagos_calif = [{"calificacion": c, "riesgo": riesgo.NOMBRES_RIESGO[c], "pagos": g[c]["pagos"],
                    "monto": g[c]["monto"], "socios": len(g[c]["socios"]), "pct": _pct(g[c]["monto"], total),
                    "dias_promedio": round(g[c]["dias"] / g[c]["pagos"]) if g[c]["pagos"] else 0}
                   for c in riesgo.CALIFICACIONES if c in g]

    # Recuperación por baja de saldo y salidas, según la calificación que tenía la operación antes de la carga.
    rec = defaultdict(lambda: {"bajas": 0, "reduccion": CERO, "salidas": 0, "retirado": CERO})
    dets = _rango(CargaDetalle.query.join(Carga).filter(CargaDetalle.operacion_id.in_(en_scope)), Carga.fecha, flt) \
        .join(Operacion, CargaDetalle.operacion_id == Operacion.id) \
        .with_entities(CargaDetalle.resultado, CargaDetalle.saldo_total, CargaDetalle.saldo_anterior,
                       CargaDetalle.dias_mora_anterior, Operacion.producto)
    for d in dets:
        c = riesgo.calcular(d.dias_mora_anterior, d.producto)
        if d.resultado == "retirado":
            rec[c]["salidas"] += 1
            rec[c]["retirado"] += d.saldo_anterior or 0
        elif d.resultado == "continua" and d.saldo_anterior is not None and d.saldo_total is not None \
                and d.saldo_anterior > d.saldo_total:
            rec[c]["bajas"] += 1
            rec[c]["reduccion"] += d.saldo_anterior - d.saldo_total
    recuperacion_calif = [{"calificacion": c, **rec[c], "total": rec[c]["reduccion"] + rec[c]["retirado"]}
                          for c in riesgo.CALIFICACIONES if c in rec]

    # Acuerdos del periodo por forma (formal / verbal)
    fa = defaultdict(lambda: {"acuerdos": 0, "monto": CERO, "pagado": CERO, "cumplidos": 0, "incumplidos": 0,
                              "vigentes": 0})
    for a in acuerdos:
        x = fa[a.formalidad_efectiva]
        x["acuerdos"] += 1
        x["monto"] += a.monto_total or 0
        x["pagado"] += a.total_pagado
        x["cumplidos"] += a.estado == "cumplido"
        x["incumplidos"] += a.estado == "incumplido"
        x["vigentes"] += a.estado == "vigente"
    acuerdos_forma = [{"forma": FORMALIDADES[k].split(" (")[0], **fa[k],
                       "cumplimiento": _pct(fa[k]["cumplidos"], fa[k]["cumplidos"] + fa[k]["incumplidos"])}
                      for k in FORMALIDADES if k in fa]
    return {"pagos_calificacion": pagos_calif, "pagos_calificacion_total": total,
            "recuperacion_calificacion": recuperacion_calif, "acuerdos_forma": acuerdos_forma}


# --------------------------------------------------------------------------
# Vistas
# --------------------------------------------------------------------------
@bp.route("/tablero")
@login_required
def tablero():
    flt = _filtros()
    datos = indicadores(flt)
    usuarios = User.query.filter(User.activo.is_(True), User.recibe_cartera != "ninguna").order_by(User.nombre).all() \
        if current_user.rol in ("admin", "lider", "jefe_agencia") else []
    agencias = [a for (a,) in db.session.query(Operacion.agencia).distinct().order_by(Operacion.agencia) if a]
    dims_js = {k: [[x["grupo"], float(x["saldo"]), x["casos"]] for x in filas]
               for k, (_, filas) in datos["dimensiones"].items()}
    return render_template("tablero.html", d=datos, flt=flt, usuarios=usuarios, agencias=agencias,
                           seccion=request.args.get("seccion", "recuperacion"), dims_js=dims_js,
                           color_calif=riesgo.color, NOMBRES_RIESGO=riesgo.NOMBRES_RIESGO)


@bp.route("/tablero/exportar")
@login_required
def exportar_tablero():
    flt = _filtros()
    d = indicadores(flt)
    periodo = f"{flt['desde']:%d/%m/%Y} al {flt['hasta']:%d/%m/%Y}"
    resumen = [
        ["Periodo", periodo], ["Operaciones activas", d["activas"]], ["Socios activos", d["socios_activos"]],
        ["Saldo de la cartera vigente cargada", d["saldo_activo"]], ["Operaciones en mora", d["en_mora"]], ["Saldo en mora", d["saldo_en_mora"]], ["Operaciones judiciales", d["judicial"]],
        ["Operaciones extrajudiciales", d["extrajudicial"]],
        ["Recuperación total (baja de saldo + salidas)", d["recuperado"]], ["Baja de saldo", d["reduccion"]],
        ["Saldo de operaciones que salieron", d["retirado"]], ["Operaciones que bajaron saldo", d["n_bajaron"]],
        ["Operaciones que salieron de cartera", d["n_retiradas"]], ["Operaciones que subieron saldo", d["n_subieron"]],
        ["Aumento de saldo", d["aumento"]], ["Pagos registrados", d["pagos"]],
        ["% recuperado de la cartera asignada", d["tasa_recuperacion"]],
        ["Acuerdos y actas del periodo", d["acuerdos_periodo"]], ["Monto acordado", d["acuerdos_monto"]],
        ["Pagado de esos acuerdos", d["acuerdos_pagado"]], ["Actas transaccionales", d["actas"]],
        ["Monto actas", d["actas_monto"]], ["% de acuerdos cumplidos", d["tasa_cumplimiento_acuerdos"]],
        ["Casos con acuerdo vigente", d["casos_con_acuerdo"]], ["Acuerdos vigentes con cuotas vencidas", d["vigentes_en_riesgo"]],
        ["Promesas de pago", d["promesas"]], ["Promesas cumplidas", d["promesas_cumplidas"]],
        ["Promesas incumplidas", d["promesas_incumplidas"]], ["Promesas pendientes", d["promesas_pendientes"]],
        ["Monto prometido", d["monto_prometido"]], ["% de promesas cumplidas", d["tasa_promesas"]],
        ["Gestiones", d["gestiones"]], ["Operaciones gestionadas", d["ops_gestionadas"]],
        ["% de casos gestionados", d["cobertura"]], ["Contactos efectivos", d["contactos_efectivos"]],
        ["Contactabilidad %", d["contactabilidad"]], ["Actualizaciones de datos", d["datos_nuevos"]],
        ["Socios con información nueva", d["socios_datos_nuevos"]],
        ["Operaciones sin gestión reciente", d["sin_gestion"]],
        ["Avances procesales registrados", d["avances_procesales"]],
        ["Juicios sin avance en 60 días", d["juicios_sin_avance"]], ["Juicios con acuerdo vigente", d["juicios_con_acuerdo"]],
    ]
    for estado, n in d["acuerdos_estado"].items():
        resumen.append([f"Acuerdos {estado}s", n])
    return exportar.libro("tablero", [
        ("Resumen", ["Indicador", "Valor"], resumen),
        ("Recuperación por responsable", ["Responsable", "Operaciones activas", "Saldo activo", "Baja de saldo",
                                          "Saldo de operaciones que salieron", "Recuperación total", "Pagos registrados", "% recuperado de su cartera"],
         [[x["responsable"], x["operaciones"], x["saldo"], x["reduccion"], x["retirado"], x["recuperado"],
           x["pagos"], x["tasa"]] for x in d["recuperacion_responsable"]]),
        ("Evolución de cartera", ["Fecha carga", "Carga", "Tipo", "Saldo cargado"],
         [[x["fecha"], x["carga"], x["tipo"], x["saldo"]] for x in d["evolucion"]]),
        ("Tramos de mora", ["Días de mora", "Operaciones", "Saldo"],
         [[x["tramo"], x["operaciones"], x["saldo"]] for x in d["tramos_mora"]]),
        ("Gestión por responsable", ["Responsable", "Gestiones", "Operaciones gestionadas", "Asignadas",
                                     "Cobertura %", "Contactabilidad %", "Promesas", "Acuerdos"],
         [[x["responsable"], x["gestiones"], x["operaciones"], x["asignadas"], x["cobertura"],
           x["contactabilidad"], x["promesas"], x["acuerdos"]] for x in d["gestion_responsable"]]),
        ("Gestiones por día", ["Fecha", "Gestiones"], [[x["fecha"], x["gestiones"]] for x in d["gestiones_dia"]]),
        ("Gestiones por tipo", ["Tipo", "Gestiones"], [[x["tipo"], x["gestiones"]] for x in d["gestiones_tipo"]]),
        ("Resultados", ["Resultado", "Gestiones"], [[x["resultado"], x["gestiones"]] for x in d["gestiones_resultado"]]),
        ("Etapas procesales", ["Estado procesal", "Operaciones"],
         [[x["estado"], x["operaciones"]] for x in d["etapas_procesales"]]),
        ("Casos", ["Indicador", "Casos"], [list(x) for x in d["conteos_casos"]]),
    ] + [
        (titulo[:31], [titulo, "Casos", "Socios", "Saldo total", "Saldo vencido", "% del saldo"],
         [[x["grupo"], x["casos"], x["socios"], x["saldo"], x["vencido"], x["pct"]] for x in filas])
        for titulo, filas in d["dimensiones"].values()
    ] + [
        ("Pagos por calificación", ["Calificación al pagar", "Riesgo", "Pagos", "Socios", "Monto pagado",
                                    "% del monto", "Días de mora promedio"],
         [[x["calificacion"], x["riesgo"], x["pagos"], x["socios"], x["monto"], x["pct"], x["dias_promedio"]]
          for x in d["pagos_calificacion"]]),
        ("Recuperación por calificación", ["Calificación anterior", "Operaciones que bajaron saldo", "Baja de saldo",
                                           "Operaciones que salieron", "Saldo de las que salieron", "Recuperación"],
         [[x["calificacion"], x["bajas"], x["reduccion"], x["salidas"], x["retirado"], x["total"]]
          for x in d["recuperacion_calificacion"]]),
        ("Acuerdos por forma", ["Forma", "Acuerdos del periodo", "Monto", "Pagado", "Vigentes", "Cumplidos",
                                "Incumplidos", "Cumplimiento %"],
         [[x["forma"], x["acuerdos"], x["monto"], x["pagado"], x["vigentes"], x["cumplidos"], x["incumplidos"],
           x["cumplimiento"]] for x in d["acuerdos_forma"]]),
    ])


# --------------------------------------------------------------------------
# Exportación del histórico
# --------------------------------------------------------------------------
def _hojas_historico(ops_ids, socio_ids, desde=None, hasta=None):
    def rango(q, col):
        if desde:
            q = q.filter(col >= desde)
        if hasta:
            q = q.filter(col < hasta + timedelta(days=1))
        return q

    socios = Socio.query.filter(Socio.id.in_(socio_ids)).order_by(Socio.nombre)
    ops = Operacion.query.filter(Operacion.id.in_(ops_ids)).options(joinedload(Operacion.socio),
                                                                    joinedload(Operacion.asignado_a))
    gestiones = rango(Gestion.query.filter(Gestion.operacion_id.in_(ops_ids)), Gestion.fecha) \
        .options(joinedload(Gestion.socio), joinedload(Gestion.operacion), joinedload(Gestion.usuario)) \
        .order_by(Gestion.fecha)
    acuerdos = rango(Acuerdo.query.filter(Acuerdo.operacion_id.in_(ops_ids)), Acuerdo.fecha).order_by(Acuerdo.fecha)
    pagos = rango(Pago.query.filter(Pago.operacion_id.in_(ops_ids)), Pago.fecha).order_by(Pago.fecha)
    docs = rango(Documento.query.filter(Documento.socio_id.in_(socio_ids)), Documento.fecha)
    asig = rango(HistorialAsignacion.query.filter(HistorialAsignacion.operacion_id.in_(ops_ids)),
                 HistorialAsignacion.fecha).order_by(HistorialAsignacion.fecha)
    cargas = rango(CargaDetalle.query.join(Carga).filter(CargaDetalle.operacion_id.in_(ops_ids)), Carga.fecha) \
        .order_by(Carga.fecha)
    acuerdos = acuerdos.all()
    return [
        ("Socios", ["Cédula", "Nombre", "Celular", "Teléfono", "Email", "Dirección", "Dirección trabajo", "Agencia",
                    "Datos actualizados el"],
         [[s.cedula, s.nombre, s.celular, s.telefono, s.email, s.direccion, s.direccion_trabajo, s.agencia,
           s.fecha_actualizacion_datos] for s in socios]),
        ("Operaciones", ["Cédula", "Socio", "Operación", "Tipo", "Estado", "Producto", "Agencia", "Monto original",
                         "Saldo total", "Saldo anterior", "Días mora", "N° juicio", "Juzgado", "Estado procesal",
                         "Fecha estado procesal", "Responsable", "Asignada el", "Retirada el", "Última gestión"],
         [[o.socio.cedula, o.socio.nombre, o.numero, o.tipo_nombre, o.estado, o.producto, o.agencia,
           o.monto_original, o.saldo_total, o.saldo_anterior, o.dias_mora, o.numero_juicio, o.juzgado,
           o.estado_procesal, o.fecha_estado_procesal, o.asignado_a.nombre if o.asignado_a else "",
           o.fecha_asignacion, o.fecha_retiro, o.ultima_gestion] for o in ops]),
        ("Gestiones", ["Fecha", "Cédula", "Socio", "Operación", "Categoría", "Tipo", "Resultado", "Estado procesal",
                       "Contacto", "Observación", "Monto promesa", "Fecha promesa", "Próxima acción", "Fecha próxima",
                       "Registrado por"],
         [[g.fecha, g.socio.cedula, g.socio.nombre, g.operacion.numero if g.operacion else "", g.categoria, g.tipo,
           g.resultado, g.estado_procesal, g.contacto, g.observacion, g.monto_promesa, g.fecha_promesa,
           g.proxima_accion, g.fecha_proxima_accion, g.usuario.nombre] for g in gestiones]),
        ("Acuerdos y actas", ["Fecha", "Tipo", "Cédula", "Socio", "Operación", "Monto total", "Entrada", "N° cuotas",
                              "Pagado", "Saldo", "Estado", "Registrado por", "Observación"],
         [[a.fecha, a.tipo_nombre, a.socio.cedula, a.socio.nombre, a.operacion.numero, a.monto_total,
           a.cuota_inicial, a.numero_cuotas, a.total_pagado, a.saldo, a.estado, a.usuario.nombre, a.observacion]
          for a in acuerdos]),
        ("Cuotas", ["Cédula", "Operación", "Tipo acuerdo", "Fecha acuerdo", "Cuota", "Vence", "Valor", "Pagado",
                    "Fecha pago", "Estado"],
         [[a.socio.cedula, a.operacion.numero, a.tipo_nombre, a.fecha, c.numero, c.fecha_vencimiento, c.monto,
           c.monto_pagado, c.fecha_pago,
           "Pagada" if c.pagada else ("Vencida" if c.fecha_vencimiento < hoy() else "Pendiente")]
          for a in acuerdos for c in a.cuotas]),
        ("Pagos", ["Fecha", "Cédula", "Operación", "Monto", "Origen", "Referencia", "Registrado por"],
         [[p.fecha, p.operacion.socio.cedula, p.operacion.numero, p.monto,
           "Core" if p.origen == "core" else "Manual", p.referencia, p.usuario.nombre if p.usuario else ""]
          for p in pagos]),
        ("Documentos", ["Fecha", "Cédula", "Operación", "Tipo", "Archivo", "Descripción", "Cargado por"],
         [[d.fecha, d_socio.cedula, d.operacion.numero if d.operacion else "", d.tipo, d.nombre_original,
           d.descripcion, d.usuario.nombre if d.usuario else ""]
          for d in docs for d_socio in [db.session.get(Socio, d.socio_id)]]),
        ("Asignaciones", ["Fecha", "Operación", "Anterior", "Nuevo", "Motivo", "Realizado por"],
         [[h.fecha, h.operacion.numero if h.operacion else "", h.anterior.nombre if h.anterior else "",
           h.nuevo.nombre if h.nuevo else "", h.motivo, h.realizado_por.nombre if h.realizado_por else "Sistema"]
          for h in asig]),
        ("Saldos por carga", ["Fecha carga", "Carga", "Operación", "Cédula", "Resultado", "Saldo anterior",
                              "Saldo", "Mora anterior", "Mora"],
         [[d.carga.fecha, d.carga_id, d.numero_operacion, d.cedula, d.resultado, d.saldo_anterior, d.saldo_total,
           d.dias_mora_anterior, d.dias_mora] for d in cargas]),
    ]


@bp.route("/socio/<int:socio_id>/exportar")
@login_required
def exportar_socio(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    q = Operacion.query.filter_by(socio_id=socio.id)
    if not current_user.ve_todo:
        q = operaciones_visibles(current_user, q)
    ops_ids = [o.id for o in q]
    return exportar.libro(f"historico_{socio.cedula}", _hojas_historico(ops_ids or [0], [socio.id]))


@bp.route("/historico/exportar")
@login_required
def exportar_historico():
    flt = _filtros()
    sin_fechas = request.args.get("todo") == "1"
    ops = _operaciones(flt)
    ops_ids = [i for (i,) in ops.with_entities(Operacion.id)]
    socio_ids = list({s for (s,) in ops.with_entities(Operacion.socio_id)})
    hojas = _hojas_historico(ops_ids or [0], socio_ids or [0],
                             None if sin_fechas else flt["desde"], None if sin_fechas else flt["hasta"])
    return exportar.libro("historico_completo" if sin_fechas else "historico", hojas)

