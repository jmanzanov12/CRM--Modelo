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
from datetime import date, timedelta
from decimal import Decimal

from flask import Blueprint, abort, current_app, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import and_, case, func
from sqlalchemy.orm import aliased, joinedload

from . import exportar, historico, riesgo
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
VISTAS = {"hoy": "Hoy", "dia": "Un día", "mes": "Un mes", "anio": "Un año", "comparar": "Comparar"}


def _periodo(valor):
    """'2026-11' → noviembre 2026; '2026' → año 2026. Devuelve {desde, hasta, etiqueta} o None.
    El periodo en curso termina hoy."""
    h = hoy()
    try:
        if valor and len(valor) == 7:
            anio, mes = int(valor[:4]), int(valor[5:7])
            desde, hasta, etiqueta = date(anio, mes, 1), historico.fin_de_mes(anio, mes), historico.nombre_mes(anio, mes)
        elif valor and len(valor) == 4:
            anio = int(valor)
            desde, hasta, etiqueta = date(anio, 1, 1), date(anio, 12, 31), f"Año {anio}"
        else:
            return None
    except ValueError:
        return None
    if desde > h:
        return None
    return {"desde": desde, "hasta": min(hasta, h), "etiqueta": etiqueta, "valor": valor}


def _filtros():
    h = hoy()
    f = request.args
    vista = f.get("vista") if f.get("vista") in VISTAS else "hoy"
    try:
        desde = a_fecha(f.get("desde")) or h - timedelta(days=30)
        hasta = a_fecha(f.get("hasta")) or h
    except ValueError:
        desde, hasta = h - timedelta(days=30), h
    flt = {
        "desde": desde, "hasta": hasta, "tipo": f.get("tipo") or "",
        "responsable": f.get("responsable", type=int), "agencia": f.get("agencia") or "",
        "vista": vista, "foto": None, "etiqueta": None, "comparar_con": None,
    }
    mes_actual, mes_anterior = f"{h:%Y-%m}", f"{(h.replace(day=1) - timedelta(days=1)):%Y-%m}"
    if vista == "dia":
        try:
            dia = min(a_fecha(f.get("fecha")) or h, h)
        except ValueError:
            dia = h
        flt.update(desde=dia, hasta=dia, foto=dia, etiqueta=f"{dia:%d/%m/%Y}", fecha=dia)
    elif vista in ("mes", "anio", "comparar"):
        defecto = mes_actual if vista != "anio" else str(h.year)
        p = _periodo(f.get("periodo") or defecto) or _periodo(defecto)
        flt.update(desde=p["desde"], hasta=p["hasta"], foto=p["hasta"], etiqueta=p["etiqueta"], periodo=p["valor"])
        if vista == "comparar":
            defecto_b = mes_anterior if len(p["valor"]) == 7 else str(int(p["valor"]) - 1)
            b = _periodo(f.get("periodo_b") or defecto_b) or _periodo(defecto_b)
            flt["comparar_con"] = {**flt, **b, "foto": b["hasta"], "etiqueta": b["etiqueta"], "periodo": b["valor"],
                                   "vista": "mes", "comparar_con": None}
    return flt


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
    r["socios_con_acuerdo"] = vigentes.with_entities(func.count(func.distinct(Acuerdo.socio_id))).scalar()
    # Alivios financieros (diferimientos) de la misma cartera
    from .models import AlivioFinanciero
    from .alivios import ids_con_sustento

    alivios = AlivioFinanciero.query.filter(AlivioFinanciero.operacion_id.in_(en_scope),
                                            AlivioFinanciero.anulado.is_(False)).all()
    con = ids_con_sustento([a.id for a in alivios])
    r["alivios_activos"] = sum(1 for a in alivios if a.fecha_fin >= hoy())
    r["alivios_concluidos"] = sum(1 for a in alivios if a.fecha_fin < hoy())
    from .gracia import en_curso

    gracia = en_curso(Operacion.query.filter(Operacion.id.in_(en_scope)))
    r["gracia_activas"] = gracia.count()
    r["gracia_proximas"] = gracia.filter(Operacion.gracia_primera_cuota <= hoy() + timedelta(days=30)).count()
    r["alivios_sin_sustento"] = sum(1 for a in alivios if a.id not in con)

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
    if flt.get("foto"):
        _aplicar_foto(r, historico.foto(flt["foto"], en_scope, flt["tipo"], con_socios=True))
    r["tendencia"] = _tendencia(flt, en_scope)
    r.update(_riesgo(flt, en_scope, activas, acuerdos))
    r["evolucion_calificacion"] = _evolucion_calificacion(r["evolucion"], en_scope)
    r["evolucion_estados"] = _evolucion_estados(r["evolucion"], en_scope)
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
                                   Operacion.calificacion, Operacion.estado_cartera):
        ac = vig.get(o.id)
        filas.append({
            "id": o.id, "socio_id": o.socio_id, "tipo_cartera": o.tipo_cartera, "juicio": bool(o.numero_juicio),
            "tipo_proceso": o.tipo_proceso, "estado_procesal": o.estado_procesal, "agencia": o.agencia,
            "producto": o.producto, "responsable": nombres.get(o.asignado_a_id, "Sin asignar"),
            "saldo": o.saldo_total or CERO, "vencido": o.saldo_vencido or CERO, "dias": o.dias_mora or 0,
            "cuotas": o.cuotas_vencidas or 0, "calif": riesgo.calificacion(o.dias_mora, o.producto, o.calificacion),
            "estado": riesgo.estado_cartera(o.dias_mora, o.estado_cartera),
            "acuerdo": ac[0] if ac else None, "acta": bool(ac and ac[1] == "acta"),
            "promesa": o.id in promesas, "reclamo": o.socio_id in reclamos_socio,
        })
    # Se cuentan socios/clientes (no operaciones): quien tiene varias operaciones cuenta una sola vez.
    # «Sin acuerdo», «extrajudiciales» y «al día» = ninguna de sus operaciones tiene acuerdo, es judicial o está en mora.
    todos = {f["socio_id"] for f in filas}
    socios = lambda cond: {f["socio_id"] for f in filas if cond(f)}  # noqa: E731
    cuenta = lambda cond: sum(1 for f in filas if cond(f))  # noqa: E731
    judiciales = [f for f in filas if f["tipo_cartera"] == "judicial"]
    con_acuerdo, con_juicio = socios(lambda f: f["acuerdo"]), socios(lambda f: f["juicio"])
    conteos = [
        ("Socios/clientes activos", len(todos)),
        ("Socios/clientes con acuerdo vigente", len(con_acuerdo)),
        ("Socios/clientes sin acuerdo", len(todos - con_acuerdo)),
        ("Acuerdos vigentes formales (escritos y firmados)", cuenta(lambda f: f["acuerdo"] == "formal")),
        ("Acuerdos vigentes verbales", cuenta(lambda f: f["acuerdo"] == "verbal")),
        ("Acuerdos vigentes sin clasificar", cuenta(lambda f: f["acuerdo"] == "sin_clasificar")),
        ("Actas transaccionales vigentes", cuenta(lambda f: f["acta"])),
        ("Socios/clientes con número de juicio", len(con_juicio)),
        ("Socios/clientes judiciales sin número de juicio", len({f["socio_id"] for f in judiciales if not f["juicio"]})),
        ("Socios/clientes extrajudiciales", len(todos - {f["socio_id"] for f in judiciales})),
        ("Socios/clientes con juicio y acuerdo", len(con_juicio & con_acuerdo)),
        ("Socios/clientes con juicio sin acuerdo", len(con_juicio - con_acuerdo)),
        ("Socios/clientes con saldo vencido", len(socios(lambda f: f["vencido"] > 0))),
        ("Socios/clientes con cuotas atrasadas", len(socios(lambda f: f["cuotas"] > 0))),
        ("Socios/clientes al día (0 días de mora)", len(todos - socios(lambda f: f["dias"] > 0))),
        ("Socios/clientes con promesa de pago pendiente", len(socios(lambda f: f["promesa"]))),
        ("Socios/clientes con reclamo abierto", len(socios(lambda f: f["reclamo"]))),
    ]
    situacion = lambda f: ("Con juicio" if f["juicio"] else ("Judicial sin número" if f["tipo_cartera"] == "judicial"  # noqa: E731
                           else "Extrajudicial")) + (" · con acuerdo" if f["acuerdo"] else " · sin acuerdo")
    nombre_estado = lambda f: riesgo.NOMBRES_ESTADO[f["estado"]]  # noqa: E731
    orden_estados = [riesgo.NOMBRES_ESTADO[e] for e in riesgo.ESTADOS_CARTERA]
    dimensiones = {
        "estado": ("Estado de la cartera", _distribucion(filas, nombre_estado, orden_estados)),
        "estado_juicio": ("Estado de la cartera y juicio", _distribucion(
            filas, lambda f: nombre_estado(f) + (" · con juicio" if f["juicio"] else " · sin juicio"),
            [n + j for n in orden_estados for j in (" · sin juicio", " · con juicio")])),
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
    return {"conteos_casos": conteos, "activas_casos": len(filas), "dimensiones": dimensiones, "estados_cartera": _estados(filas)}


def _aplicar_foto(r, f):
    """Reemplaza la «foto» de la cartera (estado, mora, calificación) por la de una fecha pasada."""
    r["foto"] = f
    r["estados_cartera"] = f["estados"]
    r["saldo_activo"], r["activas"] = f["saldo"], f["casos"]
    r["en_mora"], r["saldo_en_mora"] = f["en_mora"], f["saldo_en_mora"]
    r["dimensiones"]["calificacion"] = ("Calificación de riesgo", [
        {"grupo": c["calificacion"], "casos": c["casos"], "socios": c["socios"], "saldo": c["saldo"], "vencido": CERO,
         "pct": c["pct"]} for c in f["calificaciones"]])


def _tendencia(flt, en_scope):
    """Últimos 12 meses al cierre de cada mes: saldo por estado, % en mora y casos con juicio."""
    filas = []
    for t in historico.tendencia(flt["foto"] or hoy(), en_scope, flt["tipo"]):
        f = t["foto"]
        filas.append({"etiqueta": t["etiqueta"], "periodo": f"{t['anio']}-{t['mes']:02d}", "saldo": f["saldo"],
                      "casos": f["casos"], "pct_mora": f["pct_mora"], "con_juicio": f["con_juicio"],
                      "fecha_corte": f["fecha_corte"],
                      "saldos": {x["estado"]: x["saldo"] for x in f["estados"]},
                      "saldos_num": {x["estado"]: float(x["saldo"]) for x in f["estados"]}})
    return filas


# (etiqueta, clave, formato, ¿es mejor que suba?)
COMPARABLES = [
    ("Cartera total", "saldo_activo", "dinero", None), ("Operaciones", "activas", "numero", None),
    ("Saldo en mora", "saldo_en_mora", "dinero", False), ("Operaciones en mora", "en_mora", "numero", False),
] + [(f"Saldo {riesgo.NOMBRES_ESTADO[e].lower()}", f"estado:{e}", "dinero", e == "preventiva" or None)
     for e in riesgo.ESTADOS_CARTERA] + [
    ("Operaciones con juicio", "con_juicio", "numero", None),
    ("Recuperación (baja de saldo + salidas)", "recuperado", "dinero", True), ("Pagos registrados", "pagos", "dinero", True),
    ("% recuperado", "tasa_recuperacion", "pct", True),
    ("Gestiones", "gestiones", "numero", True), ("% de operaciones gestionadas", "cobertura", "pct", True),
    ("% de contacto efectivo", "contactabilidad", "pct", True),
    ("Acuerdos y actas registrados", "acuerdos_periodo", "numero", True), ("Monto acordado", "acuerdos_monto", "dinero", True),
    ("Actas transaccionales", "actas", "numero", True), ("% de acuerdos cumplidos", "tasa_cumplimiento_acuerdos", "pct", True),
    ("Promesas de pago", "promesas", "numero", True), ("% de promesas cumplidas", "tasa_promesas", "pct", True),
    ("Avances procesales registrados", "avances_procesales", "numero", True),
]


def _valor(d, clave):
    if clave.startswith("estado:"):
        return next(x["saldo"] for x in d["estados_cartera"] if x["estado"] == clave[7:])
    if clave == "con_juicio":
        return sum(x["con_juicio"] for x in d["estados_cartera"])
    return d.get(clave) or 0


def comparativo(a, b):
    """Filas del comparativo: valor en el periodo base (b), en el elegido (a), diferencia y si es buena noticia."""
    filas = []
    for etiqueta, clave, formato, sube_bien in COMPARABLES:
        va, vb = _valor(a, clave), _valor(b, clave)
        dif = va - vb
        pct = round(float(dif) * 100 / float(vb), 1) if vb else None
        tono = "neutro" if not dif or sube_bien is None else ("bueno" if (dif > 0) == sube_bien else "malo")
        filas.append({"indicador": etiqueta, "formato": formato, "a": va, "b": vb, "dif": dif, "pct": pct, "tono": tono,
                      "flecha": "↑" if dif > 0 else ("↓" if dif < 0 else "=")})
    return filas


def _estados(filas):
    """Foto de la cartera por estado (preventiva → castigada), con el juicio como dato paralelo."""
    g = {e: {"casos": 0, "socios": set(), "saldo": CERO, "vencido": CERO, "con_juicio": 0, "saldo_juicio": CERO, "con_acuerdo": 0}
         for e in riesgo.ESTADOS_CARTERA}
    for f in filas:
        x = g[f["estado"]]
        x["casos"] += 1
        x["socios"].add(f["socio_id"])
        x["saldo"] += f["saldo"]
        x["vencido"] += f["vencido"]
        x["con_acuerdo"] += bool(f["acuerdo"])
        if f["juicio"]:
            x["con_juicio"] += 1
            x["saldo_juicio"] += f["saldo"]
    total = sum((x["saldo"] for x in g.values()), CERO)
    return [{"estado": e, "nombre": riesgo.NOMBRES_ESTADO[e], "detalle": riesgo.DETALLE_ESTADO[e],
             "color": riesgo.COLOR_ESTADO[e], **g[e], "socios": len(g[e]["socios"]), "pct": _pct(g[e]["saldo"], total),
             "sin_juicio": g[e]["casos"] - g[e]["con_juicio"]} for e in riesgo.ESTADOS_CARTERA]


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

    # Recuperación por baja de saldo y salidas, según la calificación (y los días de mora) que tenía la operación
    # en el corte anterior: es la calificación en la que pagó.
    rec = defaultdict(lambda: {"bajas": 0, "reduccion": CERO, "salidas": 0, "retirado": CERO, "dias_monto": CERO})
    por_tramo = defaultdict(lambda: {"eventos": 0, "recuperado": CERO, "pagos": 0, "pagado": CERO})
    dets = _rango(CargaDetalle.query.join(Carga).filter(CargaDetalle.operacion_id.in_(en_scope)), Carga.fecha, flt) \
        .filter(CargaDetalle.resultado.in_(("retirado", "continua"))) \
        .join(Operacion, CargaDetalle.operacion_id == Operacion.id) \
        .with_entities(CargaDetalle.resultado, CargaDetalle.saldo_total, CargaDetalle.saldo_anterior,
                       CargaDetalle.dias_mora_anterior, CargaDetalle.calificacion_anterior, Operacion.producto)
    for d in dets:
        if d.resultado == "retirado":
            monto = d.saldo_anterior or CERO
        elif d.saldo_anterior is not None and d.saldo_total is not None and d.saldo_anterior > d.saldo_total:
            monto = d.saldo_anterior - d.saldo_total
        else:
            continue
        c = riesgo.de_corte(d.calificacion_anterior, d.dias_mora_anterior, d.producto)
        if d.resultado == "retirado":
            rec[c]["salidas"] += 1
            rec[c]["retirado"] += monto
        else:
            rec[c]["bajas"] += 1
            rec[c]["reduccion"] += monto
        rec[c]["dias_monto"] += monto * (d.dias_mora_anterior or 0)
        t = por_tramo[riesgo.tramo_pago(d.dias_mora_anterior)]
        t["eventos"] += 1
        t["recuperado"] += monto
    for p in pagos:
        t = por_tramo[riesgo.tramo_pago(p.dias_mora)]
        t["pagos"] += 1
        t["pagado"] += p.monto or 0
    total_rec = sum((x["reduccion"] + x["retirado"] for x in rec.values()), CERO)
    recuperacion_calif = []
    for c in riesgo.CALIFICACIONES:
        if c not in rec:
            continue
        x = rec[c]
        tot = x["reduccion"] + x["retirado"]
        recuperacion_calif.append({
            "calificacion": c, "bajas": x["bajas"], "reduccion": x["reduccion"], "salidas": x["salidas"],
            "retirado": x["retirado"], "total": tot, "pct": _pct(tot, total_rec),
            "dias_promedio": round(float(x["dias_monto"] / tot)) if tot else 0})
    tramos_pago = [{"tramo": n, **por_tramo[n], "pct": _pct(por_tramo[n]["recuperado"], total_rec)}
                   for _, _, n in riesgo.TRAMOS_PAGO if n in por_tramo]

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
            "recuperacion_calificacion": recuperacion_calif, "recuperacion_calificacion_total": total_rec,
            "tramos_pago": tramos_pago, "acuerdos_forma": acuerdos_forma,
            **_migracion(flt, en_scope)}


# Fotos de carga que cuentan para el evolutivo (las filas con error o excluidas no son fotos de la operación).
RESULTADOS_FOTO = ("nuevo", "continua", "reingreso", "cambio_tipo", "retirado")
NUEVA, SALIO = "Ingresó", "Salió"


def _migracion(flt, en_scope):
    """Transición entre calificaciones en el periodo.

    Para cada operación se compara su calificación al inicio del periodo (la del corte anterior a su primera
    carga del periodo) con la del último corte del periodo. Si en el último corte salió de la cartera, termina
    en «Salió». Si llegó por primera vez en el periodo, empieza en «Ingresó».
    """
    baja = case((and_(CargaDetalle.resultado == "continua", CargaDetalle.saldo_anterior > CargaDetalle.saldo_total),
                 CargaDetalle.saldo_anterior - CargaDetalle.saldo_total), else_=0)
    salida = case((CargaDetalle.resultado == "retirado", CargaDetalle.saldo_anterior), else_=0)
    por_op = _rango(
        db.session.query(CargaDetalle.operacion_id.label("op"), func.min(CargaDetalle.id).label("primero"),
                         func.max(CargaDetalle.id).label("ultimo"),
                         func.coalesce(func.sum(baja), 0).label("baja"), func.coalesce(func.sum(salida), 0).label("salida"))
        .join(Carga, CargaDetalle.carga_id == Carga.id)
        .filter(CargaDetalle.operacion_id.in_(en_scope), CargaDetalle.resultado.in_(RESULTADOS_FOTO)),
        Carga.fecha, flt).group_by(CargaDetalle.operacion_id).subquery()
    d1, d2 = aliased(CargaDetalle), aliased(CargaDetalle)
    filas = db.session.query(
        por_op.c.baja, por_op.c.salida, d1.resultado, d1.calificacion_anterior, d1.dias_mora_anterior,
        d1.saldo_anterior, d1.saldo_total, d2.resultado, d2.calificacion, d2.dias_mora, d2.saldo_total, Operacion.producto,
        d1.estado_cartera_anterior, d2.estado_cartera, d1.carga_id, d1.dias_mora, d1.estado_cartera,
    ).join(d1, d1.id == por_op.c.primero).join(d2, d2.id == por_op.c.ultimo) \
        .join(Operacion, Operacion.id == por_op.c.op).all()

    filas_m = list(riesgo.CALIFICACIONES) + [NUEVA]
    cols_m = list(riesgo.CALIFICACIONES) + [SALIO]
    celdas = defaultdict(lambda: {"n": 0, "saldo": CERO})
    cohorte = defaultdict(lambda: {"operaciones": 0, "saldo_inicial": CERO, "recuperado": CERO, "salieron": 0,
                                   "mejoraron": 0, "se mantuvo": 0, "empeoraron": 0, "saldo_final": CERO})
    mov = {k: {"operaciones": 0, "saldo": CERO} for k in ("mejoraron", "se mantuvieron", "empeoraron", "salieron", "ingresaron")}
    flujo = {e: {"operaciones": 0, "saldo": CERO, "recuperado": CERO, "salieron": 0, "mejoraron": 0, "igual": 0,
                 "empeoraron": 0, "destinos": Counter()} for e in riesgo.ESTADOS_CARTERA + (NUEVA,)}
    # Las operaciones que llegaron en la PRIMERA carga del periodo (p. ej. la primera carga de todas) no son
    # «ingresos» para el flujo: su punto de partida es el estado que traían en ese corte.
    primera_carga = db.session.get(Carga, min(f[14] for f in filas)) if filas else None
    cargas_iniciales = {c.id for c in Carga.query.filter(func.date(Carga.fecha) == func.date(primera_carga.fecha))} \
        if primera_carga else set()
    for (baja_op, salida_op, r1, c1_ant, m1_ant, s1_ant, s1, r2, c2, m2, s2, producto, e1_ant, e2, carga1, m1, e1) in filas:
        # Movimiento entre estados de la cartera (lo que se muestra primero, en lenguaje sencillo)
        if r1 == "nuevo":
            e_ini = riesgo.estado_cartera(m1, e1) if carga1 in cargas_iniciales else NUEVA
        else:
            e_ini = riesgo.estado_cartera(m1_ant, e1_ant)
        e_fin = SALIO if r2 == "retirado" else riesgo.estado_cartera(m2, e2)
        fx = flujo[e_ini]
        fx["operaciones"] += 1
        fx["saldo"] += (s1 or CERO) if r1 == "nuevo" else (s1_ant or CERO)
        fx["recuperado"] += (baja_op or 0) + (salida_op or 0)
        fx["destinos"][e_fin] += 1
        if e_fin == SALIO:
            fx["salieron"] += 1
        elif e_ini != NUEVA:
            fx[{"mejoró": "mejoraron", "empeoró": "empeoraron"}.get(riesgo.movimiento_estado(e_ini, e_fin), "igual")] += 1
        if r1 == "nuevo":
            ini, saldo_ini = NUEVA, s1 or CERO
        else:
            ini, saldo_ini = riesgo.de_corte(c1_ant, m1_ant, producto), s1_ant or CERO
        fin = SALIO if r2 == "retirado" else riesgo.de_corte(c2, m2, producto)
        celdas[(ini, fin)]["n"] += 1
        celdas[(ini, fin)]["saldo"] += saldo_ini
        x = cohorte[ini]
        x["operaciones"] += 1
        x["saldo_inicial"] += saldo_ini
        x["recuperado"] += (baja_op or 0) + (salida_op or 0)
        x["saldo_final"] += 0 if fin == SALIO else (s2 or 0)
        if fin == SALIO:
            x["salieron"] += 1
            k = "salieron"
        elif ini == NUEVA:
            k = "ingresaron"
        else:
            m = riesgo.movimiento(ini, fin)
            x[{"mejoró": "mejoraron", "empeoró": "empeoraron"}.get(m, "se mantuvo")] += 1
            k = {"mejoró": "mejoraron", "empeoró": "empeoraron"}.get(m, "se mantuvieron")
        mov[k]["operaciones"] += 1
        mov[k]["saldo"] += saldo_ini
    usadas_f = [f for f in filas_m if any(celdas[(f, c)]["n"] for c in cols_m)]
    usadas_c = [c for c in cols_m if any(celdas[(f, c)]["n"] for f in filas_m)]
    matriz = []
    for f in usadas_f:
        total_f = sum(celdas[(f, c)]["n"] for c in usadas_c)
        matriz.append({"desde": f, "total": total_f, "saldo": sum((celdas[(f, c)]["saldo"] for c in usadas_c), CERO),
                       "celdas": [{"hacia": c, "n": celdas[(f, c)]["n"], "saldo": celdas[(f, c)]["saldo"],
                                   "pct": _pct(celdas[(f, c)]["n"], total_f), "clase": _clase_celda(f, c)}
                                  for c in usadas_c]})
    total_rec = sum((x["recuperado"] for x in cohorte.values()), CERO)
    migracion_cohorte = [{"calificacion": f, **cohorte[f], "se_mantuvo": cohorte[f]["se mantuvo"],
                          "pct_recuperado": _pct(cohorte[f]["recuperado"], cohorte[f]["saldo_inicial"]),
                          "pct_del_total": _pct(cohorte[f]["recuperado"], total_rec)}
                         for f in usadas_f]
    total_ops = sum(v["operaciones"] for v in mov.values())
    resumen = [{"movimiento": k, **v, "pct": _pct(v["operaciones"], total_ops)} for k, v in mov.items() if v["operaciones"]]
    flujo_estados = []
    orden_fin = riesgo.ESTADOS_CARTERA + (SALIO,)
    for e, fx in flujo.items():
        if not fx["operaciones"]:
            continue
        n = fx["operaciones"]
        destinos = [{"hacia": riesgo.NOMBRES_ESTADO.get(k, "Pagaron o salieron de la cartera"), "clave": k, "n": v,
                     "pct": _pct(v, n), "mov": "salio" if k == SALIO else (
                         "nuevo" if e == NUEVA else {"mejoró": "mejor", "empeoró": "peor"}.get(
                             riesgo.movimiento_estado(e, k), "igual"))}
                    for k, v in sorted(fx["destinos"].items(), key=lambda kv: orden_fin.index(kv[0]))]
        flujo_estados.append({"estado": e, "nombre": riesgo.NOMBRES_ESTADO.get(e, "Ingresaron en el periodo"),
                              "color": riesgo.COLOR_ESTADO.get(e, "#9aa5b1"),
                              "operaciones": n, "saldo": fx["saldo"], "recuperado": fx["recuperado"],
                              "pct_recuperado": _pct(fx["recuperado"], fx["saldo"]),
                              "salieron": fx["salieron"], "mejoraron": fx["mejoraron"], "igual": fx["igual"],
                              "empeoraron": fx["empeoraron"], "destinos": destinos,
                              "pct_salieron": _pct(fx["salieron"], n), "pct_mejoraron": _pct(fx["mejoraron"], n),
                              "pct_igual": _pct(fx["igual"], n), "pct_empeoraron": _pct(fx["empeoraron"], n)})
    return {"matriz_transicion": matriz, "matriz_columnas": usadas_c, "migracion_cohorte": migracion_cohorte,
            "migracion_resumen": resumen, "migracion_operaciones": total_ops, "flujo_estados": flujo_estados}


def _clase_celda(desde, hacia):
    if hacia == SALIO:
        return "mt-salio"
    m = riesgo.movimiento(desde, hacia)
    return {"mejoró": "mt-mejor", "empeoró": "mt-peor", "se mantuvo": "mt-igual"}.get(m, "")


def _evolucion_calificacion(cargas, en_scope):
    """Saldo de la cartera por calificación en cada carga completa (evolutivo de la cartera)."""
    ids = [c["carga"] for c in cargas]
    if not ids:
        return []
    base = db.session.query(CargaDetalle).filter(CargaDetalle.carga_id.in_(ids), CargaDetalle.operacion_id.in_(en_scope),
                                                 CargaDetalle.resultado.notin_(["retirado", "error", "excluido"]))
    suma = defaultdict(lambda: defaultdict(lambda: CERO))
    for carga_id, calif, saldo in base.filter(CargaDetalle.calificacion.isnot(None)) \
            .with_entities(CargaDetalle.carga_id, CargaDetalle.calificacion, func.sum(CargaDetalle.saldo_total)) \
            .group_by(CargaDetalle.carga_id, CargaDetalle.calificacion):
        suma[carga_id][riesgo.normalizar_calificacion(calif) or "E"] += saldo or 0
    # Cargas anteriores a este cambio no guardaban la calificación: se calcula con los días de mora.
    for carga_id, dias, producto, saldo in base.filter(CargaDetalle.calificacion.is_(None)) \
            .join(Operacion, CargaDetalle.operacion_id == Operacion.id) \
            .with_entities(CargaDetalle.carga_id, CargaDetalle.dias_mora, Operacion.producto, func.sum(CargaDetalle.saldo_total)) \
            .group_by(CargaDetalle.carga_id, CargaDetalle.dias_mora, Operacion.producto):
        suma[carga_id][riesgo.calcular(dias, producto)] += saldo or 0
    return [{"fecha": c["fecha"], "fecha_txt": f"{c['fecha']:%d/%m/%Y}", "carga": c["carga"], "tipo": c["tipo"] or "",
             "saldos": {k: suma[c["carga"]].get(k, CERO) for k in riesgo.CALIFICACIONES},
             "saldos_num": {k: float(suma[c["carga"]].get(k, CERO)) for k in riesgo.CALIFICACIONES}} for c in cargas]


def _evolucion_estados(cargas, en_scope):
    """Saldo de la cartera por estado (preventiva … castigada) en cada carga completa."""
    ids = [c["carga"] for c in cargas]
    if not ids:
        return []
    suma = defaultdict(lambda: defaultdict(lambda: CERO))
    for carga_id, guardado, dias, saldo in db.session.query(
            CargaDetalle.carga_id, CargaDetalle.estado_cartera, CargaDetalle.dias_mora, func.sum(CargaDetalle.saldo_total)) \
            .filter(CargaDetalle.carga_id.in_(ids), CargaDetalle.operacion_id.in_(en_scope),
                    CargaDetalle.resultado.notin_(["retirado", "error", "excluido"])) \
            .group_by(CargaDetalle.carga_id, CargaDetalle.estado_cartera, CargaDetalle.dias_mora):
        suma[carga_id][riesgo.estado_cartera(dias, guardado)] += saldo or 0
    # Judicial y extrajudicial del mismo día se suman: el estado de la cartera es uno solo (el juicio va aparte).
    por_dia = {}
    for c in cargas:
        dia = c["fecha"].date()
        x = por_dia.setdefault(dia, {"fecha": dia, "fecha_txt": f"{dia:%d/%m/%Y}", "cargas": [], "tipo": "",
                                     "saldos": defaultdict(lambda: CERO)})
        x["cargas"].append(c["carga"])
        for e in riesgo.ESTADOS_CARTERA:
            x["saldos"][e] += suma[c["carga"]].get(e, CERO)
    salida = []
    for x in por_dia.values():
        x["carga"] = ", ".join(str(i) for i in x.pop("cargas"))
        x["saldos"] = {e: x["saldos"][e] for e in riesgo.ESTADOS_CARTERA}
        x["saldos_num"] = {e: float(v) for e, v in x["saldos"].items()}
        salida.append(x)
    return salida


# --------------------------------------------------------------------------
# Vistas
# --------------------------------------------------------------------------
@bp.route("/tablero")
@login_required
def tablero():
    flt = _filtros()
    datos = indicadores(flt)
    if flt["comparar_con"]:
        base = indicadores(flt["comparar_con"])
        datos["comparativo"] = comparativo(datos, base)
        datos["comparativo_estados"] = {"a": datos["estados_cartera"], "b": base["estados_cartera"]}
    usuarios = User.query.filter(User.activo.is_(True), User.recibe_cartera != "ninguna").order_by(User.nombre).all() \
        if current_user.rol in ("admin", "lider", "jefe_agencia") else []
    agencias = [a for (a,) in db.session.query(Operacion.agencia).distinct().order_by(Operacion.agencia) if a]
    dims_js = {k: [[x["grupo"], float(x["saldo"]), x["casos"]] for x in filas]
               for k, (_, filas) in datos["dimensiones"].items()}
    return render_template("tablero.html", d=datos, flt=flt, usuarios=usuarios, agencias=agencias,
                           seccion=request.args.get("seccion", "recuperacion"), dims_js=dims_js,
                           color_calif=riesgo.color, NOMBRES_RIESGO=riesgo.NOMBRES_RIESGO,
                           NOMBRES_ESTADO=riesgo.NOMBRES_ESTADO, COLOR_ESTADO=riesgo.COLOR_ESTADO,
                           ESTADOS_JS=[[e, riesgo.NOMBRES_ESTADO[e], riesgo.COLOR_ESTADO[e]] for e in riesgo.ESTADOS_CARTERA],
                           VISTAS=VISTAS, primera_fecha=historico.primera_fecha(), hoy_=hoy())


@bp.route("/tablero/exportar")
@login_required
def exportar_tablero():
    flt = _filtros()
    d = indicadores(flt)
    periodo = f"{flt['desde']:%d/%m/%Y} al {flt['hasta']:%d/%m/%Y}"
    hojas_extra = []
    if flt["comparar_con"]:
        base = indicadores(flt["comparar_con"])
        a, b = flt["etiqueta"], flt["comparar_con"]["etiqueta"]
        hojas_extra.append(("Comparativo", ["Indicador", b, a, "Diferencia", "Variación %", "Lectura"],
                            [[x["indicador"], x["b"], x["a"], x["dif"], x["pct"],
                              {"bueno": "Mejoró", "malo": "Empeoró"}.get(x["tono"], "")]
                             for x in comparativo(d, base)]))
    if d.get("foto"):
        periodo += f" · foto de la cartera al {flt['foto']:%d/%m/%Y} (corte del " + \
            (f"{d['foto']['fecha_corte']:%d/%m/%Y})" if d["foto"]["fecha_corte"] else "sin cortes)")
    hojas_extra.append(("Tendencia 12 meses", ["Mes", "Fecha del corte", "Cartera total", "Operaciones", "% en mora",
                                               "Operaciones con juicio"] + [riesgo.NOMBRES_ESTADO[e] for e in riesgo.ESTADOS_CARTERA],
                        [[x["etiqueta"], x["fecha_corte"], x["saldo"], x["casos"], x["pct_mora"], x["con_juicio"]]
                         + [x["saldos"][e] for e in riesgo.ESTADOS_CARTERA] for x in d["tendencia"]]))
    resumen = [
        ["Periodo", periodo], ["Operaciones activas", d["activas"]], ["Socios activos", d["socios_activos"]],
        ["Saldo de la cartera total cargada", d["saldo_activo"]], ["Operaciones en mora", d["en_mora"]], ["Saldo en mora", d["saldo_en_mora"]], ["Operaciones judiciales", d["judicial"]],
        ["Operaciones extrajudiciales", d["extrajudicial"]],
        ["Recuperación total (baja de saldo + salidas)", d["recuperado"]], ["Baja de saldo", d["reduccion"]],
        ["Saldo de operaciones que salieron", d["retirado"]], ["Operaciones que bajaron saldo", d["n_bajaron"]],
        ["Operaciones que salieron de cartera", d["n_retiradas"]], ["Operaciones que subieron saldo", d["n_subieron"]],
        ["Aumento de saldo", d["aumento"]], ["Pagos registrados", d["pagos"]],
        ["% recuperado de la cartera asignada", d["tasa_recuperacion"]],
        ["Acuerdos y actas del periodo", d["acuerdos_periodo"]], ["Monto acordado", d["acuerdos_monto"]],
        ["Pagado de esos acuerdos", d["acuerdos_pagado"]], ["Actas transaccionales", d["actas"]],
        ["Monto actas", d["actas_monto"]], ["% de acuerdos cumplidos", d["tasa_cumplimiento_acuerdos"]],
        ["Socios/clientes con acuerdo vigente", d["socios_con_acuerdo"]], ["Operaciones con acuerdo vigente", d["casos_con_acuerdo"]], ["Acuerdos vigentes con cuotas vencidas", d["vigentes_en_riesgo"]],
        ["Alivios financieros activos", d["alivios_activos"]], ["Alivios financieros concluidos", d["alivios_concluidos"]],
        ["Alivios sin documento de sustento", d["alivios_sin_sustento"]],
        ["Créditos en meses de gracia (hoy)", d["gracia_activas"]],
        ["Con primera cuota en 30 días tras la gracia", d["gracia_proximas"]],
        ["Promesas de pago", d["promesas"]], ["Promesas cumplidas", d["promesas_cumplidas"]],
        ["Promesas incumplidas", d["promesas_incumplidas"]], ["Promesas pendientes", d["promesas_pendientes"]],
        ["Monto prometido", d["monto_prometido"]], ["% de promesas cumplidas", d["tasa_promesas"]],
        ["Gestiones", d["gestiones"]], ["Operaciones gestionadas", d["ops_gestionadas"]],
        ["% de operaciones gestionadas", d["cobertura"]], ["Contactos efectivos", d["contactos_efectivos"]],
        ["Contactabilidad %", d["contactabilidad"]], ["Actualizaciones de datos", d["datos_nuevos"]],
        ["Socios con información nueva", d["socios_datos_nuevos"]],
        ["Operaciones sin gestión reciente", d["sin_gestion"]],
        ["Avances procesales registrados", d["avances_procesales"]],
        ["Juicios sin avance en 60 días", d["juicios_sin_avance"]], ["Juicios con acuerdo vigente", d["juicios_con_acuerdo"]],
    ]
    for estado, n in d["acuerdos_estado"].items():
        resumen.append([f"Acuerdos {estado}s", n])
    return exportar.libro("tablero", hojas_extra + [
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
        ("Estado de la cartera", ["Estado", "Qué incluye", "Socios/clientes", "Operaciones", "Saldo total", "Saldo vencido", "% del saldo",
                                  "Con juicio", "Saldo con juicio", "Sin juicio", "Con acuerdo vigente"],
         [[x["nombre"], x["detalle"], x["socios"], x["casos"], x["saldo"], x["vencido"], x["pct"], x["con_juicio"], x["saldo_juicio"],
           x["sin_juicio"], x["con_acuerdo"]] for x in d["estados_cartera"]]),
        ("Movimiento entre estados", ["Estado al inicio", "Operaciones", "Saldo al inicio", "Recuperado", "% recuperado",
                                      "Pagaron o salieron", "Mejoraron", "Siguen igual", "Empeoraron", "Detalle"],
         [[x["nombre"], x["operaciones"], x["saldo"], x["recuperado"], x["pct_recuperado"], x["salieron"], x["mejoraron"],
           x["igual"], x["empeoraron"], "; ".join(f"{y['n']} a {y['hacia']}" for y in x["destinos"])]
          for x in d["flujo_estados"]]),
        ("Evolución por estado", ["Fecha carga", "Carga", "Tipo"] + [riesgo.NOMBRES_ESTADO[e] for e in riesgo.ESTADOS_CARTERA],
         [[x["fecha"], x["carga"], x["tipo"]] + [x["saldos"][e] for e in riesgo.ESTADOS_CARTERA]
          for x in d["evolucion_estados"]]),
        ("Socios y clientes", ["Indicador", "Cantidad"], [list(x) for x in d["conteos_casos"]]),
    ] + [
        (titulo[:31], [titulo, "Socios/clientes", "Operaciones", "Saldo total", "Saldo vencido", "% del saldo"],
         [[x["grupo"], x["socios"], x["casos"], x["saldo"], x["vencido"], x["pct"]] for x in filas])
        for titulo, filas in d["dimensiones"].values()
    ] + [
        ("Pagos por calificación", ["Calificación al pagar", "Riesgo", "Pagos", "Socios", "Monto pagado",
                                    "% del monto", "Días de mora promedio"],
         [[x["calificacion"], x["riesgo"], x["pagos"], x["socios"], x["monto"], x["pct"], x["dias_promedio"]]
          for x in d["pagos_calificacion"]]),
        ("Recuperación por calificación", ["Calificación en que pagó", "Operaciones que bajaron saldo", "Baja de saldo",
                                           "Operaciones que salieron", "Saldo de las que salieron", "Recuperación",
                                           "% del total recuperado", "Días de mora al pagar (promedio ponderado)"],
         [[x["calificacion"], x["bajas"], x["reduccion"], x["salidas"], x["retirado"], x["total"], x["pct"],
           x["dias_promedio"]] for x in d["recuperacion_calificacion"]]),
        ("Días de mora al pagar", ["Días de mora", "Bajas y salidas", "Recuperado", "% del recuperado",
                                   "Pagos registrados", "Monto de pagos registrados"],
         [[x["tramo"], x["eventos"], x["recuperado"], x["pct"], x["pagos"], x["pagado"]] for x in d["tramos_pago"]]),
        ("Migración por calificación", ["Calificación al inicio", "Operaciones", "Saldo al inicio", "Recuperado",
                                        "% recuperado de esa calificación", "% del total recuperado", "Saldo al final",
                                        "Salieron", "Mejoraron", "Se mantuvieron", "Empeoraron"],
         [[x["calificacion"], x["operaciones"], x["saldo_inicial"], x["recuperado"], x["pct_recuperado"],
           x["pct_del_total"], x["saldo_final"], x["salieron"], x["mejoraron"], x["se_mantuvo"], x["empeoraron"]]
          for x in d["migracion_cohorte"]]),
        ("Matriz de transición", ["Al inicio / al final"] + d["matriz_columnas"] + ["Total"],
         [[f["desde"]] + [x["n"] for x in f["celdas"]] + [f["total"]] for f in d["matriz_transicion"]]),
        ("Matriz de transición (saldo)", ["Al inicio / al final"] + d["matriz_columnas"] + ["Total"],
         [[f["desde"]] + [x["saldo"] for x in f["celdas"]] + [f["saldo"]] for f in d["matriz_transicion"]]),
        ("Movimiento de calificación", ["Movimiento", "Operaciones", "%", "Saldo al inicio"],
         [[x["movimiento"].capitalize(), x["operaciones"], x["pct"], x["saldo"]] for x in d["migracion_resumen"]]),
        ("Evolución por calificación", ["Fecha carga", "Carga", "Tipo"] + list(riesgo.CALIFICACIONES),
         [[x["fecha"], x["carga"], x["tipo"]] + [x["saldos"][c] for c in riesgo.CALIFICACIONES]
          for x in d["evolucion_calificacion"]]),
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
    cargas = rango(CargaDetalle.query.join(Carga).filter(CargaDetalle.operacion_id.in_(ops_ids),
                                                        CargaDetalle.resultado.notin_(("error", "excluido"))), Carga.fecha) \
        .options(joinedload(CargaDetalle.carga), joinedload(CargaDetalle.operacion)).order_by(Carga.fecha, CargaDetalle.id)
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
                       "Registrado por", "Realizada por"],
         [[g.fecha, g.socio.cedula, g.socio.nombre, g.operacion.numero if g.operacion else "", g.categoria, g.tipo,
           g.resultado, g.estado_procesal, g.contacto, g.observacion, g.monto_promesa, g.fecha_promesa,
           g.proxima_accion, g.fecha_proxima_accion, g.usuario.nombre, g.realizada_por] for g in gestiones]),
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
        ("Pagos", ["Fecha", "Cédula", "Operación", "Monto", "Origen", "Referencia", "Registrado por",
                   "Calificación al pagar", "Días de mora al pagar"],
         [[p.fecha, p.operacion.socio.cedula, p.operacion.numero, p.monto,
           "Core" if p.origen == "core" else "Manual", p.referencia, p.usuario.nombre if p.usuario else "",
           p.calificacion, p.dias_mora]
          for p in pagos]),
        ("Documentos", ["Fecha", "Cédula", "Operación", "Tipo", "Archivo", "Descripción", "Cargado por"],
         [[d.fecha, d_socio.cedula, d.operacion.numero if d.operacion else "", d.tipo, d.nombre_original,
           d.descripcion, d.usuario.nombre if d.usuario else ""]
          for d in docs for d_socio in [db.session.get(Socio, d.socio_id)]]),
        ("Asignaciones", ["Fecha", "Operación", "Anterior", "Nuevo", "Motivo", "Realizado por"],
         [[h.fecha, h.operacion.numero if h.operacion else "", h.anterior.nombre if h.anterior else "",
           h.nuevo.nombre if h.nuevo else "", h.motivo, h.realizado_por.nombre if h.realizado_por else "Sistema"]
          for h in asig]),
        ("Saldos y calificación por carga", ["Fecha carga", "Carga", "Operación", "Cédula", "Resultado",
                                             "Saldo anterior", "Saldo", "Baja de saldo", "Mora anterior", "Mora",
                                             "Calificación anterior", "Calificación", "Movimiento"],
         [[d.carga.fecha, d.carga_id, d.numero_operacion, d.cedula, d.resultado, d.saldo_anterior, d.saldo_total,
           (d.saldo_anterior - d.saldo_total) if d.saldo_anterior is not None and d.saldo_total is not None
           and d.resultado in ("continua", "retirado") and d.saldo_anterior > d.saldo_total else 0,
           d.dias_mora_anterior, d.dias_mora, ca, cn, (riesgo.movimiento(ca, cn) or "") if d.resultado != "retirado" else "salió"]
          for d in cargas
          for prod in [d.operacion.producto if d.operacion else None]
          for ca in [riesgo.de_corte(d.calificacion_anterior, d.dias_mora_anterior, prod)
                     if d.dias_mora_anterior is not None or d.calificacion_anterior else ""]
          for cn in [riesgo.de_corte(d.calificacion, d.dias_mora, prod)]]),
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

