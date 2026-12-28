"""Historial del socio por fechas: línea de tiempo única (gestiones, pagos y reclamos), agrupada por mes y día,
y lectura del periodo elegido (un día, un mes, de una fecha a otra o todo).

Lo usan la ficha del socio, la exportación de la ficha y el informe para la SEPS, para que la pantalla y los
archivos muestren siempre lo mismo.
"""
from calendar import monthrange
from datetime import date, datetime, time

from .models import Reclamo
from .utils import a_fecha, hoy

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
QUIEN = {"persona": "Hechas por una persona", "automatica": "Automáticas"}


def nombre_mes(anio, mes):
    return f"{MESES[mes - 1].capitalize()} {anio}"


# --------------------------------------------------------------------------
# Periodo elegido
# --------------------------------------------------------------------------
def leer_periodo(args):
    """(desde, hasta) según lo elegido en pantalla: `periodo` = dia | mes | rango | todo.

    Sin `periodo` se toman `desde` y `hasta` si vienen (enlaces anteriores). ValueError si falta la fecha o no es
    válida: un informe nunca debe salir con un periodo distinto del que se pidió."""
    tipo = args.get("periodo") or ""
    if tipo == "todo":
        return None, None
    if tipo == "dia":
        dia = a_fecha(args.get("dia"))
        if not dia:
            raise ValueError("Elija el día.")
        return dia, dia
    if tipo == "mes":
        try:
            anio, mes = (int(x) for x in (args.get("mes") or "").split("-"))
            return date(anio, mes, 1), date(anio, mes, monthrange(anio, mes)[1])
        except ValueError:
            raise ValueError("Elija el mes.") from None
    desde, hasta = a_fecha(args.get("desde")), a_fecha(args.get("hasta"))
    if tipo == "rango" and not (desde and hasta):
        raise ValueError("Elija la fecha inicial y la fecha final del periodo.")
    if desde and hasta and desde > hasta:
        raise ValueError("La fecha inicial no puede ser posterior a la fecha final.")
    return desde, hasta


def nombre_periodo(desde, hasta):
    """«Noviembre 2026», «10/11/2026», «Del 01/11/2026 al 15/11/2026» o «Todo el historial»."""
    if not desde and not hasta:
        return "Todo el historial"
    if desde and hasta:
        if desde == hasta:
            return f"{desde:%d/%m/%Y}"
        if desde.day == 1 and hasta == desde.replace(day=monthrange(desde.year, desde.month)[1]):
            return nombre_mes(desde.year, desde.month)
        return f"Del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}"
    return f"Desde el {desde:%d/%m/%Y}" if desde else f"Hasta el {hasta:%d/%m/%Y}"


def en_periodo(fecha, desde, hasta):
    if fecha is None:
        return False
    f = fecha.date() if isinstance(fecha, datetime) else fecha
    return (not desde or f >= desde) and (not hasta or f <= hasta)


def meses_con_historial(fechas):
    """[(«2026-11», «Noviembre 2026», n)] de lo más reciente a lo más antiguo, sin saltarse meses (para la SEPS
    también interesa demostrar un mes sin gestiones). `fechas`: las de las gestiones."""
    actual = hoy()
    cuenta = {}
    for f in fechas:
        cuenta[(f.year, f.month)] = cuenta.get((f.year, f.month), 0) + 1
    anio, mes = max([(actual.year, actual.month), *cuenta])
    primero = min([(actual.year, actual.month), *cuenta])
    lista = []
    while (anio, mes) >= primero:
        lista.append((f"{anio}-{mes:02d}", nombre_mes(anio, mes), cuenta.get((anio, mes), 0)))
        anio, mes = (anio, mes - 1) if mes > 1 else (anio - 1, 12)
    return lista


# --------------------------------------------------------------------------
# Línea de tiempo
# --------------------------------------------------------------------------
def linea_de_tiempo(socio_id, gestiones, pagos):
    """Gestiones + pagos + reclamos, de lo más reciente a lo más antiguo."""
    linea = [{"tipo": "gestion", "fecha": g.fecha, "obj": g, "quien": "automatica" if g.automatica else "persona"}
             for g in gestiones]
    linea += [{"tipo": "pago", "fecha": datetime.combine(p.fecha, time()), "obj": p, "quien": ""} for p in pagos]
    # Reclamos: su registro y su resultado quedan en la línea de tiempo (no cuentan como gestión del asesor)
    for r in Reclamo.query.filter_by(socio_id=socio_id):
        linea.append({"tipo": "reclamo", "fecha": r.creado or datetime.combine(r.fecha, time()), "obj": r, "quien": "",
                      "texto": f"{r.tipo_nombre} registrado: {r.causa_nombre}"})
        if r.fecha_resultado and r.estado_efectivo != "en_tramite":
            linea.append({"tipo": "reclamo", "fecha": datetime.combine(r.fecha_resultado, time(23, 59)), "obj": r,
                          "quien": "", "texto": f"Resultado del reclamo: {r.estado_nombre}"
                                                + (f". {r.comentario_cierre}" if r.comentario_cierre else "")})
    linea.sort(key=lambda x: x["fecha"], reverse=True)
    return linea


A_LA_VISTA = 10  # gestiones que siempre quedan a la vista, aunque el mes en curso tenga menos


def agrupar(linea):
    """[{clave, nombre, gestiones, automaticas, estado, visibles, dias: [{clave, nombre, gestiones, items}]}] conservando
    el orden de la línea.

    `estado` es cómo aparece el mes en la ficha: el mes en curso «abierto» y los anteriores «cerrado». Si el mes en
    curso tiene menos de A_LA_VISTA gestiones, los más recientes salen «parcial» con las que faltan (`visibles`)."""
    if not linea:
        return []
    actual = hoy()
    clave_actual = f"{actual:%Y-%m}"
    meses = []
    if f"{linea[0]['fecha']:%Y-%m}" < clave_actual:  # aún sin movimientos este mes: se dice, no se omite
        meses.append(_mes_vacio(clave_actual, actual))
    for item in linea:
        f = item["fecha"]
        clave_mes, clave_dia = f"{f:%Y-%m}", f"{f:%Y-%m-%d}"
        if not meses or meses[-1]["clave"] != clave_mes:
            meses.append(_mes_vacio(clave_mes, f))
        dias = meses[-1]["dias"]
        if not dias or dias[-1]["clave"] != clave_dia:
            dias.append({"clave": clave_dia, "nombre": f"{DIAS[f.weekday()].capitalize()} {f:%d/%m/%Y}",
                         "gestiones": 0, "items": []})
        dias[-1]["items"].append(item)
        if item["tipo"] == "gestion":
            meses[-1]["gestiones"] += 1
            dias[-1]["gestiones"] += 1
            meses[-1]["automaticas"] += item["quien"] == "automatica"
    faltan = A_LA_VISTA
    for m in meses:
        if m["clave"] >= clave_actual:
            m["estado"] = "abierto"
        elif faltan > 0:
            m["estado"] = "parcial" if m["gestiones"] > faltan else "abierto"
            m["visibles"] = faltan
        faltan -= m["gestiones"]
    return meses


def _mes_vacio(clave, fecha):
    return {"clave": clave, "nombre": nombre_mes(fecha.year, fecha.month), "gestiones": 0, "automaticas": 0,
            "estado": "cerrado", "visibles": A_LA_VISTA, "dias": []}


def del_mes(linea, minimo=12):
    """Lo del mes en curso para la pantalla de registro; si es poco, al menos los últimos `minimo` movimientos."""
    inicio = datetime.combine(hoy().replace(day=1), time())
    return linea[:max(minimo, sum(x["fecha"] >= inicio for x in linea))]
