"""Evolutivo de la calificación de riesgo de cada operación (ficha del socio).

Cada carga de cartera deja una foto de la operación (CargaDetalle): saldo, días de mora y calificación.
Con esas fotos se arma la historia: en qué calificaciones estuvo, cuándo cambió, y en qué calificación
y con cuántos días de mora pagó (baja de saldo entre cargas, salida de cartera o pago registrado).
Nada de esto se borra: es historial.
"""
from decimal import Decimal

from . import riesgo
from .models import Carga, CargaDetalle, Pago

RESULTADOS_FOTO = ("nuevo", "continua", "reingreso", "cambio_tipo", "retirado")
CERO = Decimal("0")


def evolutivo_operacion(op, pagos=None):
    filas = CargaDetalle.query.join(Carga, CargaDetalle.carga_id == Carga.id) \
        .filter(CargaDetalle.operacion_id == op.id, CargaDetalle.resultado.in_(RESULTADOS_FOTO)) \
        .order_by(Carga.fecha, CargaDetalle.id) \
        .with_entities(Carga.fecha, CargaDetalle.resultado, CargaDetalle.calificacion, CargaDetalle.calificacion_anterior,
                       CargaDetalle.dias_mora, CargaDetalle.dias_mora_anterior, CargaDetalle.saldo_total,
                       CargaDetalle.saldo_anterior).all()
    cortes, eventos = [], []
    for f in filas:
        if f.resultado == "retirado":
            calif_ant = riesgo.de_corte(f.calificacion_anterior, f.dias_mora_anterior, op.producto)
            eventos.append({"fecha": f.fecha.date(), "tipo": "Salió de la cartera (canceló o el core la retiró)",
                            "monto": f.saldo_anterior or CERO, "calificacion": calif_ant, "dias_mora": f.dias_mora_anterior})
            cortes.append({"fecha": f.fecha.date(), "calificacion": "Salió", "dias_mora": None, "saldo": CERO})
            continue
        calif = riesgo.de_corte(f.calificacion, f.dias_mora, op.producto)
        cortes.append({"fecha": f.fecha.date(), "calificacion": calif, "dias_mora": f.dias_mora or 0, "saldo": f.saldo_total or CERO})
        if f.resultado == "continua" and f.saldo_anterior is not None and f.saldo_total is not None \
                and f.saldo_anterior > f.saldo_total:
            eventos.append({"fecha": f.fecha.date(), "tipo": "Bajó el saldo entre cargas",
                            "monto": f.saldo_anterior - f.saldo_total,
                            "calificacion": riesgo.de_corte(f.calificacion_anterior, f.dias_mora_anterior, op.producto),
                            "dias_mora": f.dias_mora_anterior})
    for p in pagos if pagos is not None else Pago.query.filter_by(operacion_id=op.id):
        if p.operacion_id != op.id:
            continue
        eventos.append({"fecha": p.fecha, "tipo": "Pago informado por el core" if p.origen == "core" else "Pago registrado",
                        "monto": p.monto or CERO,
                        "calificacion": p.calificacion or (riesgo.calcular(p.dias_mora, op.producto) if p.dias_mora is not None else None),
                        "dias_mora": p.dias_mora})
    eventos.sort(key=lambda e: e["fecha"], reverse=True)

    # Tramos: cortes seguidos con la misma calificación se agrupan en una sola fila.
    tramos = []
    for c in cortes:
        t = tramos[-1] if tramos else None
        if t and t["calificacion"] == c["calificacion"]:
            t["hasta"], t["cortes"], t["saldo_final"] = c["fecha"], t["cortes"] + 1, c["saldo"]
            if c["dias_mora"] is not None:
                t["mora_min"], t["mora_max"] = min(t["mora_min"], c["dias_mora"]), max(t["mora_max"], c["dias_mora"])
        else:
            tramos.append({"calificacion": c["calificacion"], "desde": c["fecha"], "hasta": c["fecha"], "cortes": 1,
                           "mora_min": c["dias_mora"] or 0, "mora_max": c["dias_mora"] or 0,
                           "saldo_inicial": c["saldo"], "saldo_final": c["saldo"],
                           "movimiento": riesgo.movimiento(t["calificacion"], c["calificacion"]) if t else None})
    calificadas = [c["calificacion"] for c in cortes if c["calificacion"] in riesgo.CALIFICACIONES]
    pago_en = {}
    for e in eventos:
        if e["calificacion"]:
            x = pago_en.setdefault(e["calificacion"], {"veces": 0, "monto": CERO})
            x["veces"] += 1
            x["monto"] += e["monto"]
    return {
        "operacion": op, "cortes": len(cortes), "tramos": list(reversed(tramos)), "eventos": eventos,
        "actual": riesgo.de_operacion(op), "inicial": calificadas[0] if calificadas else None,
        "peor": max(calificadas, key=riesgo.nivel) if calificadas else None,
        "mejor": min(calificadas, key=riesgo.nivel) if calificadas else None,
        "pago_en": [{"calificacion": k, **pago_en[k]} for k in riesgo.CALIFICACIONES if k in pago_en],
        "grafico": {"fechas": [f"{c['fecha']:%d/%m/%Y}" for c in cortes if c["dias_mora"] is not None],
                    "dias": [c["dias_mora"] for c in cortes if c["dias_mora"] is not None],
                    "calif": [c["calificacion"] for c in cortes if c["dias_mora"] is not None]},
    }


def evolutivo_socio(operaciones, pagos=None):
    """Evolutivo de las operaciones que tienen al menos una carga."""
    return [e for e in (evolutivo_operacion(o, pagos) for o in operaciones) if e["cortes"] or e["eventos"]]
