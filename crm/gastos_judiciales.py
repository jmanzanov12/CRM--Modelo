"""Indicadores de gastos judiciales: cuánto cuesta cada juicio y toda la cartera.

Los gastos judiciales (peritajes, descerrajamientos, copias, depositarios…) son un indicador
interno: está prohibido cargarlos al socio o deudor. Aquí solo se suman y se comparan.
"""
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import or_

from .models import TIPOS_GASTO, GastoJudicial, Operacion, Socio, db

CERO = Decimal("0")


def filtrar(usuario, args):
    """Gastos visibles para el usuario con los filtros de la pantalla (búsqueda, tipo, responsable, fechas)."""
    from .auth import operaciones_visibles
    from .utils import a_fecha

    visibles = operaciones_visibles(usuario, db.session.query(Operacion.id))
    q = GastoJudicial.query.join(Operacion, GastoJudicial.operacion_id == Operacion.id) \
        .join(Socio, Operacion.socio_id == Socio.id).filter(GastoJudicial.operacion_id.in_(visibles))
    texto = (args.get("q") or "").strip()
    if texto:
        like = f"%{texto}%"
        q = q.filter(or_(Socio.cedula.ilike(like), Socio.nombre.ilike(like), Operacion.numero.ilike(like),
                         Operacion.numero_juicio.ilike(like)))
    if args.get("responsable", type=int):
        q = q.filter(Operacion.asignado_a_id == args.get("responsable", type=int))
    desde, hasta = a_fecha(args.get("desde")), a_fecha(args.get("hasta"))
    if desde:
        q = q.filter(GastoJudicial.fecha >= desde)
    if hasta:
        q = q.filter(GastoJudicial.fecha <= hasta)
    gastos = q.order_by(GastoJudicial.fecha.desc(), GastoJudicial.id.desc()).all()
    tipo = args.get("tipo")
    if tipo in TIPOS_GASTO:  # el tipo de los registros antiguos se reconoce por el concepto
        gastos = [g for g in gastos if g.tipo_clave == tipo]
    return gastos


def resumir(gastos):
    """Totales generales, por tipo, por juicio, por responsable y por mes."""
    total = sum((g.valor for g in gastos), CERO)
    por_tipo = {k: {"clave": k, "nombre": v, "valor": CERO, "cantidad": 0, "juicios": set()} for k, v in TIPOS_GASTO.items()}
    por_juicio, por_resp, por_mes = {}, {}, defaultdict(lambda: CERO)
    pendiente = CERO
    for g in gastos:
        op = g.operacion
        t = por_tipo[g.tipo_clave]
        t["valor"] += g.valor
        t["cantidad"] += 1
        t["juicios"].add(op.id)
        if not g.pagado:
            pendiente += g.valor
        j = por_juicio.setdefault(op.id, {"operacion": op, "valor": CERO, "cantidad": 0, "ultimo": None,
                                          "tipos": defaultdict(lambda: CERO)})
        j["valor"] += g.valor
        j["cantidad"] += 1
        j["tipos"][g.tipo_clave] += g.valor
        if g.fecha and (j["ultimo"] is None or g.fecha > j["ultimo"]):
            j["ultimo"] = g.fecha
        resp = op.asignado_a
        r = por_resp.setdefault(resp.id if resp else 0, {"usuario": resp, "valor": CERO, "cantidad": 0, "juicios": set()})
        r["valor"] += g.valor
        r["cantidad"] += 1
        r["juicios"].add(op.id)
        if g.fecha:
            por_mes[f"{g.fecha:%Y-%m}"] += g.valor
    tipos = []
    for t in por_tipo.values():
        t["n_juicios"] = len(t.pop("juicios"))
        t["porcentaje"] = float(t["valor"] / total * 100) if total else 0.0
        t["promedio_juicio"] = t["valor"] / t["n_juicios"] if t["n_juicios"] else CERO
        tipos.append(t)
    tipos.sort(key=lambda t: (-t["valor"], t["nombre"]))
    responsables = []
    for r in por_resp.values():
        r["n_juicios"] = len(r.pop("juicios"))
        r["promedio_juicio"] = r["valor"] / r["n_juicios"] if r["n_juicios"] else CERO
        responsables.append(r)
    responsables.sort(key=lambda r: -r["valor"])
    juicios = sorted(por_juicio.values(), key=lambda j: -j["valor"])
    n_juicios = len(juicios)
    return {
        "total": total, "cantidad": len(gastos), "n_juicios": n_juicios,
        "n_socios": len({j["operacion"].socio_id for j in juicios}),
        "promedio_juicio": total / n_juicios if n_juicios else CERO,
        "mayor": juicios[0] if juicios else None, "pendiente": pendiente, "pagado": total - pendiente,
        "tipos": tipos, "juicios": juicios, "responsables": responsables,
        "meses": sorted(por_mes.items()),
    }


def total_cartera(usuario):
    """Total histórico gastado en toda la cartera que el usuario puede ver, sin filtros."""
    from sqlalchemy import func

    from .auth import operaciones_visibles

    visibles = operaciones_visibles(usuario, db.session.query(Operacion.id))
    valor, n = db.session.query(func.coalesce(func.sum(GastoJudicial.valor), 0), func.count(GastoJudicial.id)) \
        .filter(GastoJudicial.operacion_id.in_(visibles)).one()
    juicios = db.session.query(func.count(func.distinct(GastoJudicial.operacion_id))) \
        .filter(GastoJudicial.operacion_id.in_(visibles)).scalar()
    return {"valor": Decimal(str(valor or 0)), "cantidad": n, "juicios": juicios}


def hojas_excel(R, gastos):
    """Hojas del Excel del tablero de gastos judiciales."""
    tipos = list(TIPOS_GASTO)
    nombre_op = lambda op: (op.socio.nombre, op.socio.cedula, op.numero, op.numero_juicio or "", op.juzgado or "",
                            op.asignado_a.nombre if op.asignado_a else "")
    return [
        ("Resumen", ["Indicador", "Valor"], [
            ["Total gastado", R["total"]], ["Gastos registrados", R["cantidad"]], ["Juicios con gastos", R["n_juicios"]],
            ["Socios con gastos", R["n_socios"]], ["Promedio por juicio", R["promedio_juicio"]],
            ["Pagado", R["pagado"]], ["Pendiente de pago", R["pendiente"]],
            ["Nota", "Indicador interno: los gastos judiciales no se cargan al socio ni a su deuda."]]),
        ("Por tipo de gasto", ["Tipo", "Total", "% del total", "Gastos", "Juicios", "Promedio por juicio"],
         [[t["nombre"], t["valor"], round(t["porcentaje"], 2), t["cantidad"], t["n_juicios"], t["promedio_juicio"]]
          for t in R["tipos"]]),
        ("Por juicio", ["Socio", "Cédula", "Operación", "Juicio", "Juzgado", "Responsable", "Total gastado", "Gastos",
                        "Último gasto"] + [TIPOS_GASTO[k] for k in tipos],
         [[*nombre_op(j["operacion"]), j["valor"], j["cantidad"], j["ultimo"]] + [j["tipos"].get(k, CERO) for k in tipos]
          for j in R["juicios"]]),
        ("Por responsable", ["Responsable", "Total gastado", "Gastos", "Juicios", "Promedio por juicio"],
         [[r["usuario"].nombre if r["usuario"] else "Sin responsable", r["valor"], r["cantidad"], r["n_juicios"],
           r["promedio_juicio"]] for r in R["responsables"]]),
        ("Por mes", ["Mes", "Total gastado"], [[m, v] for m, v in R["meses"]]),
        ("Detalle", ["Fecha", "Tipo", "Concepto", "Valor", "Socio", "Cédula", "Operación", "Juicio", "Juzgado",
                     "Responsable", "Pagado", "Pagar hasta", "Comprobante", "Registró"],
         [[g.fecha, g.tipo_nombre, g.concepto, g.valor, g.operacion.socio.nombre, g.operacion.socio.cedula,
           g.operacion.numero, g.operacion.numero_juicio or "", g.operacion.juzgado or "",
           g.operacion.asignado_a.nombre if g.operacion.asignado_a else "", "Sí" if g.pagado else "No",
           g.fecha_limite, g.comprobante or "", g.usuario.nombre if g.usuario else ""] for g in gastos]),
    ]


def meses_grafico(meses, n=12):
    """Últimos n meses con datos, completando con cero los meses sin gasto."""
    if not meses:
        return []
    datos = dict(meses)
    a, m = (int(x) for x in meses[-1][0].split("-"))
    salida = []
    for _ in range(n):
        clave = f"{a:04d}-{m:02d}"
        salida.append((clave, datos.get(clave, CERO)))
        m -= 1
        if m == 0:
            a, m = a - 1, 12
        if clave <= meses[0][0]:
            break
    return list(reversed(salida))

