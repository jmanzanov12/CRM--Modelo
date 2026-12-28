"""Control de asignaciones y reasignaciones de cartera.

Reglas de José (20-12-2026):
  * Se puede asignar y reasignar en cualquier fecha, pero SIEMPRE queda el registro: quién lo hizo, fecha y
    hora, de quién a quién, la causal y la forma (carga, individual, lote, redistribución…). No se borra nunca.
  * Toda reasignación hecha por una persona lleva una causal (p. ej. renuncia del abogado o terminación del
    contrato). La lista de causales la amplía el administrador en «Listas y catálogos».
  * Lo que importa es tener datos: cuánto de la cartera reasignada se recuperó DENTRO de los primeros 30 días
    (puede ser un pago que ya venía y que se «regaló» con la reasignación) y, pasados los 30 días, la eficacia
    general de la reasignación, que ya se considera gestión real del nuevo responsable.
  * Rotación: cuántas veces cambió de manos cada caso, cuánto tiempo los mantiene cada usuario y quién reasigna.

Recuperación = baja de saldo entre cortes + saldo de las operaciones que salieron de la cartera (como el tablero).
Los pagos registrados en el CRM se muestran aparte para no contarlos dos veces.
"""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from flask import Blueprint, render_template, request
from sqlalchemy import or_

from . import exportar
from .auth import rol_requerido
from .models import (CAUSAL_OTRA, CAUSALES_REASIGNACION, FORMAS_ASIGNACION, TIPOS_CARTERA, Carga, CargaDetalle,
                     Catalogo, HistorialAsignacion, Operacion, Pago, Socio, User, db)
from .utils import a_fecha, ahora, hoy

bp = Blueprint("reasignaciones", __name__, url_prefix="/reasignaciones")

CERO = Decimal("0")
DIAS_VENTANA = 30  # primeros días tras la reasignación: lo recuperado aquí se mira con lupa
DIAS_SEMANA = 7


# --------------------------------------------------------------------------
# Causal obligatoria
# --------------------------------------------------------------------------
def causales():
    return Catalogo.valores("causal_reasignacion") or list(CAUSALES_REASIGNACION)


def causal_del_formulario(form):
    """(causal, detalle, error). La causal es obligatoria y debe ser de la lista; «Otra» exige el detalle."""
    causal = (form.get("causal") or "").strip()
    detalle = (form.get("motivo") or "").strip()[:200]
    if not causal:
        return None, detalle, "Indique la causal de la reasignación: es obligatoria y queda en el historial."
    if causal not in causales():
        return None, detalle, "La causal elegida no está en la lista de causales de reasignación."
    if causal == CAUSAL_OTRA and not detalle:
        return None, detalle, "Con la causal «Otra» escriba el detalle de la reasignación."
    return causal, detalle or causal, None


# --------------------------------------------------------------------------
# Tramos: con quién estuvo cada caso y cuánto tiempo
# --------------------------------------------------------------------------
def historial_por_operacion(op_ids):
    por_op = defaultdict(list)
    if not op_ids:
        return por_op
    for h in HistorialAsignacion.query.filter(HistorialAsignacion.operacion_id.in_(list(op_ids))) \
            .order_by(HistorialAsignacion.fecha, HistorialAsignacion.id):
        por_op[h.operacion_id].append(h)
    return por_op


def linea_de_responsables(historial):
    """Para la ficha: cada registro con los días que el nuevo responsable tuvo el caso (o lleva teniéndolo)."""
    por_op = defaultdict(list)
    for h in sorted(historial, key=lambda x: (x.fecha, x.id)):
        por_op[h.operacion_id].append(h)
    filas, momento = [], ahora()
    for lista in por_op.values():
        for i, h in enumerate(lista):
            fin = lista[i + 1].fecha if i + 1 < len(lista) else None
            filas.append({"h": h, "hasta": fin, "vigente": fin is None and h.nuevo_id is not None,
                          "dias": ((fin or momento) - h.fecha).days if h.nuevo_id else None})
    filas.sort(key=lambda f: (f["h"].fecha, f["h"].id), reverse=True)
    return filas


# --------------------------------------------------------------------------
# Informe de reasignaciones
# --------------------------------------------------------------------------
def periodo(args):
    hasta = a_fecha(args.get("hasta")) or hoy()
    desde = a_fecha(args.get("desde")) or (hasta - timedelta(days=89))
    return desde, hasta


def filtrar(args):
    desde, hasta = periodo(args)
    q = HistorialAsignacion.query.join(Operacion, HistorialAsignacion.operacion_id == Operacion.id) \
        .join(Socio, Operacion.socio_id == Socio.id) \
        .filter(HistorialAsignacion.anterior_id.isnot(None), HistorialAsignacion.nuevo_id.isnot(None),
                HistorialAsignacion.fecha >= datetime.combine(desde, time()),
                HistorialAsignacion.fecha < datetime.combine(hasta + timedelta(days=1), time()))
    texto = (args.get("q") or "").strip()
    if texto:
        like = f"%{texto}%"
        q = q.filter(or_(Socio.cedula.ilike(like), Socio.nombre.ilike(like), Operacion.numero.ilike(like),
                         Operacion.numero_juicio.ilike(like)))
    for campo, col in (("recibe", HistorialAsignacion.nuevo_id), ("quita", HistorialAsignacion.anterior_id),
                       ("por", HistorialAsignacion.realizado_por_id)):
        if args.get(campo, type=int):
            q = q.filter(col == args.get(campo, type=int))
    if args.get("causal"):
        q = q.filter(HistorialAsignacion.causal == args.get("causal"))
    if args.get("forma") in FORMAS_ASIGNACION:
        q = q.filter(HistorialAsignacion.forma == args.get("forma"))
    if args.get("tipo") in TIPOS_CARTERA:
        q = q.filter(Operacion.tipo_cartera == args.get("tipo"))
    return q.order_by(HistorialAsignacion.fecha.desc(), HistorialAsignacion.id.desc()).all()


def _movimientos(op_ids):
    """Recuperación por operación según los cortes (fecha, monto) y pagos registrados (fecha, monto)."""
    rec, pagos = defaultdict(list), defaultdict(list)
    if not op_ids:
        return rec, pagos
    ids = list(op_ids)
    for d in db.session.query(CargaDetalle.operacion_id, Carga.fecha, CargaDetalle.resultado,
                              CargaDetalle.saldo_anterior, CargaDetalle.saldo_total) \
            .join(Carga, CargaDetalle.carga_id == Carga.id) \
            .filter(CargaDetalle.operacion_id.in_(ids), or_(Carga.modo.is_(None), Carga.modo != "historica")):
        monto = CERO
        if d.resultado == "retirado":
            monto = d.saldo_anterior or CERO
        elif d.resultado == "continua" and d.saldo_anterior is not None and d.saldo_total is not None:
            monto = max(d.saldo_anterior - d.saldo_total, CERO)
        if monto > 0:
            rec[d.operacion_id].append((d.fecha, Decimal(monto)))
    for p in db.session.query(Pago.operacion_id, Pago.fecha, Pago.monto).filter(Pago.operacion_id.in_(ids)):
        pagos[p.operacion_id].append((datetime.combine(p.fecha, time(23, 59)), Decimal(p.monto or 0)))
    return rec, pagos


def _saldo_al_reasignar(h, rec_op):
    if h.saldo is not None:
        return Decimal(h.saldo)
    previa = CargaDetalle.query.join(Carga).filter(CargaDetalle.operacion_id == h.operacion_id,
                                                   Carga.fecha <= h.fecha, CargaDetalle.saldo_total.isnot(None)) \
        .order_by(Carga.fecha.desc()).first()
    if previa:
        return Decimal(previa.saldo_total)
    return Decimal(h.operacion.saldo_total or 0)


def analizar(reasignaciones):
    """Una fila por reasignación con lo recuperado en los primeros 30 días y después, más los resúmenes."""
    op_ids = {h.operacion_id for h in reasignaciones}
    historial = historial_por_operacion(op_ids)
    rec, pagos = _movimientos(op_ids)
    momento = ahora()
    filas = []
    for h in reasignaciones:
        lista = historial[h.operacion_id]
        pos = next(i for i, x in enumerate(lista) if x.id == h.id)
        siguiente = lista[pos + 1] if pos + 1 < len(lista) else None
        previo = lista[pos - 1] if pos > 0 else None
        fin = siguiente.fecha if siguiente else datetime.max  # tramo abierto: sigue con el nuevo responsable
        corte30 = min(h.fecha + timedelta(days=DIAS_VENTANA), fin)
        r30 = sum((m for f, m in rec[h.operacion_id] if h.fecha <= f < corte30), CERO)
        rdesp = sum((m for f, m in rec[h.operacion_id] if corte30 <= f < fin), CERO)
        p30 = sum((m for f, m in pagos[h.operacion_id] if h.fecha <= f < corte30), CERO)
        fechas = sorted(f for f, m in rec[h.operacion_id] + pagos[h.operacion_id] if h.fecha <= f < fin)
        primera = (fechas[0] - h.fecha).days if fechas else None
        saldo = _saldo_al_reasignar(h, rec[h.operacion_id])
        filas.append({
            "h": h, "op": h.operacion, "saldo": saldo, "rec30": r30, "pagos30": p30, "rec_despues": rdesp,
            "rec_total": r30 + rdesp, "primera": primera,
            "semana": primera is not None and primera <= DIAS_SEMANA,
            "eficacia": _pct(r30 + rdesp, saldo), "pct30": _pct(r30, saldo),
            "ventana_cerrada": momento >= h.fecha + timedelta(days=DIAS_VENTANA) or siguiente is not None,
            "dias_con_nuevo": ((siguiente.fecha if siguiente else momento) - h.fecha).days, "otra_vez": siguiente,
            "dias_con_anterior": (h.fecha - previo.fecha).days if previo else None,
            "cambios_caso": sum(1 for x in lista if x.es_reasignacion),
        })
    return filas


def _pct(parte, total):
    return round(float(parte) / float(total) * 100, 1) if total else 0.0


def _grupo():
    return {"n": 0, "saldo": CERO, "rec30": CERO, "rec_despues": CERO, "n_rec30": 0, "semana": 0,
            "rec_semana": CERO, "pagos30": CERO, "dias_anterior": [], "dias_nuevo": []}


def _sumar(g, f):
    g["n"] += 1
    g["saldo"] += f["saldo"]
    g["rec30"] += f["rec30"]
    g["rec_despues"] += f["rec_despues"]
    g["pagos30"] += f["pagos30"]
    g["n_rec30"] += f["rec30"] > 0
    if f["semana"]:
        g["semana"] += 1
        g["rec_semana"] += f["rec30"]
    if f["dias_con_anterior"] is not None:
        g["dias_anterior"].append(f["dias_con_anterior"])
    g["dias_nuevo"].append(f["dias_con_nuevo"])


def _cerrar(nombre, g):
    total = g["rec30"] + g["rec_despues"]
    prom = lambda v: round(sum(v) / len(v)) if v else None  # noqa: E731
    return dict(g, nombre=nombre, rec_total=total, pct30=_pct(g["rec30"], g["saldo"]), eficacia=_pct(total, g["saldo"]),
                pct_casos30=_pct(g["n_rec30"], g["n"]), permanencia_anterior=prom(g["dias_anterior"]),
                permanencia_nuevo=prom(g["dias_nuevo"]))


def resumir(filas):
    total = _grupo()
    por = {k: defaultdict(_grupo) for k in ("causal", "por", "recibe", "quita", "mes", "forma")}
    nombres = {}
    for f in filas:
        h = f["h"]
        _sumar(total, f)
        _sumar(por["causal"][h.causal_txt], f)
        _sumar(por["forma"][h.forma_nombre], f)
        _sumar(por["mes"][f"{h.fecha:%Y-%m}"], f)
        for k, u in (("por", h.realizado_por), ("recibe", h.nuevo), ("quita", h.anterior)):
            clave = u.id if u else 0
            nombres[(k, clave)] = u.nombre if u else ("Sistema (carga automática)" if k == "por" else "—")
            _sumar(por[k][clave], f)
    R = {"total": _cerrar("Total", total)}
    for k, d in por.items():
        lista = [_cerrar(nombres.get((k, c), c), g) for c, g in d.items()]
        R[k] = sorted(lista, key=lambda x: x["nombre"]) if k == "mes" else sorted(lista, key=lambda x: -x["n"])
    # Casos que más rotan (dentro del periodo, con su conteo histórico total)
    vistos, rotan = set(), []
    for f in sorted(filas, key=lambda x: -x["cambios_caso"]):
        if f["op"].id in vistos or f["cambios_caso"] < 2:
            continue
        vistos.add(f["op"].id)
        rotan.append(f)
    R["rotan"] = rotan[:50]
    return R


def actuales_por_usuario():
    return dict(db.session.query(Operacion.asignado_a_id, db.func.count(Operacion.id))
                .filter(Operacion.estado == "activa").group_by(Operacion.asignado_a_id).all())


# --------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------
def _f(v):
    return float(v) if isinstance(v, Decimal) else v


def hojas_excel(R, filas, todas):
    det = [[f["h"].fecha.strftime("%d/%m/%Y"), f["h"].fecha.strftime("%H:%M"), f["op"].socio.nombre, f["op"].socio.cedula,
            f["op"].numero, f["op"].numero_juicio or "", TIPOS_CARTERA.get(f["op"].tipo_cartera, f["op"].tipo_cartera),
            f["h"].anterior.nombre if f["h"].anterior else "", f["h"].nuevo.nombre if f["h"].nuevo else "",
            f["h"].causal_txt, f["h"].motivo or "", f["h"].forma_nombre,
            f["h"].realizado_por.nombre if f["h"].realizado_por else "Sistema", _f(f["saldo"]), _f(f["rec30"]), f["pct30"],
            f["primera"] if f["primera"] is not None else "", "Sí" if f["semana"] else "No", _f(f["pagos30"]),
            _f(f["rec_despues"]), _f(f["rec_total"]), f["eficacia"], "Sí" if f["ventana_cerrada"] else "En curso",
            f["dias_con_anterior"] if f["dias_con_anterior"] is not None else "", f["dias_con_nuevo"],
            "Sí" if f["otra_vez"] else "No", f["cambios_caso"]] for f in filas]
    enc_det = ["Fecha", "Hora", "Socio", "Cédula", "Operación", "N.º juicio", "Cartera", "Responsable anterior",
               "Nuevo responsable", "Causal", "Detalle", "Forma", "Reasignado por", "Saldo al reasignar",
               f"Recuperado primeros {DIAS_VENTANA} días", f"% recuperado {DIAS_VENTANA} días",
               "Días hasta la primera recuperación", f"Recuperó en los primeros {DIAS_SEMANA} días",
               f"Pagos registrados {DIAS_VENTANA} días", f"Recuperado después de {DIAS_VENTANA} días",
               "Recuperado total", "Eficacia general %", f"Ventana de {DIAS_VENTANA} días",
               "Días con el anterior", "Días con el nuevo", "Reasignado otra vez", "Reasignaciones de la operación (histórico)"]
    enc_g = ["", "Reasignaciones", "Saldo reasignado", f"Recuperado {DIAS_VENTANA} días", f"% {DIAS_VENTANA} días",
             f"Operaciones con recuperación en {DIAS_VENTANA} días", f"Operaciones que recuperaron en {DIAS_SEMANA} días",
             f"Recuperado después de {DIAS_VENTANA} días", "Recuperado total", "Eficacia general %",
             "Permanencia promedio con el anterior (días)", "Permanencia promedio con el nuevo (días)"]

    def g(lista, titulo):
        return [titulo] + enc_g[1:], [[x["nombre"], x["n"], _f(x["saldo"]), _f(x["rec30"]), x["pct30"], x["n_rec30"],
                                       x["semana"], _f(x["rec_despues"]), _f(x["rec_total"]), x["eficacia"],
                                       x["permanencia_anterior"] or "", x["permanencia_nuevo"] or ""] for x in lista]

    hojas = [("Reasignaciones", enc_det, det)]
    for clave, hoja, titulo in (("causal", "Por causal", "Causal"), ("por", "Por quién reasignó", "Reasignado por"),
                                ("recibe", "Por quien recibe", "Nuevo responsable"),
                                ("quita", "Por a quién se quitó", "Responsable anterior"), ("mes", "Por mes", "Mes"),
                                ("forma", "Por forma", "Forma")):
        enc, datos = g(R[clave], titulo)
        hojas.append((hoja, enc, datos))
    hojas.append(("Todas las asignaciones", ["Fecha", "Hora", "Socio", "Cédula", "Operación", "Cartera", "De", "A",
                                             "Causal", "Detalle", "Forma", "Realizado por", "Saldo en ese momento"],
                  [[h.fecha.strftime("%d/%m/%Y"), h.fecha.strftime("%H:%M"), h.operacion.socio.nombre,
                    h.operacion.socio.cedula, h.operacion.numero,
                    TIPOS_CARTERA.get(h.operacion.tipo_cartera, h.operacion.tipo_cartera),
                    h.anterior.nombre if h.anterior else "Sin asignar", h.nuevo.nombre if h.nuevo else "Sin asignar",
                    h.causal_txt, h.motivo or "", h.forma_nombre, h.realizado_por.nombre if h.realizado_por else "Sistema",
                    _f(h.saldo) if h.saldo is not None else ""] for h in todas]))
    return hojas


def todas_las_asignaciones(args):
    """Asignaciones iniciales y reasignaciones del periodo (para el Excel)."""
    desde, hasta = periodo(args)
    return HistorialAsignacion.query.filter(
        HistorialAsignacion.fecha >= datetime.combine(desde, time()),
        HistorialAsignacion.fecha < datetime.combine(hasta + timedelta(days=1), time())) \
        .order_by(HistorialAsignacion.fecha.desc(), HistorialAsignacion.id.desc()).all()


# --------------------------------------------------------------------------
# Pantalla
# --------------------------------------------------------------------------
@bp.route("/")
@rol_requerido("admin", "lider")
def tablero():
    filas = analizar(filtrar(request.args))
    R = resumir(filas)
    if request.args.get("exportar"):
        return exportar.libro("reasignaciones", hojas_excel(R, filas, todas_las_asignaciones(request.args)))
    desde, hasta = periodo(request.args)
    usuarios = User.query.filter(User.rol != "admin").order_by(User.nombre).all()
    reasignadores = User.query.filter(User.rol.in_(("admin", "lider"))).order_by(User.nombre).all()
    return render_template("reasignaciones/tablero.html", R=R, filas=filas[:300], n_filas=len(filas),
                           desde=desde, hasta=hasta, usuarios=usuarios, reasignadores=reasignadores,
                           causales=causales(), FORMAS=FORMAS_ASIGNACION, TIPOS_CARTERA=TIPOS_CARTERA,
                           actuales=actuales_por_usuario(), DIAS_VENTANA=DIAS_VENTANA, DIAS_SEMANA=DIAS_SEMANA)
