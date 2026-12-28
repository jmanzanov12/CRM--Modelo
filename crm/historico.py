"""Historia de la cartera: fotos por fecha, comparativos y carga histórica de cortes antiguos.

Cada carga guarda una foto de cada operación (CargaDetalle: saldo, días de mora, calificación y estado de la
cartera). Con esas fotos se rearma la cartera de cualquier día pasado:

  * foto(fecha): para cada tipo de cartera toma el último corte completo (o histórico) hasta esa fecha.
    Si ese día no hubo corte (fin de semana, feriado), usa el anterior y lo informa.
  * Carga histórica: sube un corte antiguo solo como foto, con la fecha del corte (se lee del nombre del
    archivo, p. ej. «Cartera 17 diciembre 2026 8 am.xlsx», o se escribe a mano). No reasigna, no retira y no
    cambia la cartera actual. Las operaciones que ya no existen en el CRM se crean como retiradas, para que
    su historia quede consultable (nada se borra).
"""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func

from . import riesgo
from .models import Carga, CargaDetalle, Operacion, Socio, db
from .utils import auditar, hoy, limpiar_cedula, limpiar_texto, normalizar

CERO = Decimal("0")
MODOS_FOTO = ("completa", "historica")
RESULTADOS_ACTIVOS = ("nuevo", "continua", "reingreso", "cambio_tipo", "historico")
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]
MESES_CORTOS = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def nombre_mes(anio, mes, corto=False):
    return f"{(MESES_CORTOS if corto else MESES)[mes - 1].capitalize()} {anio}"


def fin_de_mes(anio, mes):
    siguiente = date(anio + (mes == 12), mes % 12 + 1, 1)
    return siguiente - timedelta(days=1)


# --------------------------------------------------------------------------
# Fecha del corte a partir del nombre del archivo
# --------------------------------------------------------------------------
def fecha_de_nombre(nombre):
    """«Cartera 17 diciembre 2026 8 am.xlsx» → 17-12-2026. También 2026-12-17, 17-12-2026, 17_12_2026.
    Si solo trae mes y año («Cartera noviembre 2023»), toma el último día de ese mes. None si no la encuentra."""
    t = normalizar(nombre or "").replace("_", " ")
    m = re.search(r"(\d{4})[-.\s/](\d{1,2})[-.\s/](\d{1,2})", t)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.search(r"(\d{1,2})[-.\s/](\d{1,2})[-.\s/](\d{4})", t)
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        meses = "|".join(normalizar(x) for x in MESES) + "|setiembre"
        m = re.search(rf"(\d{{1,2}})\s*(?:de\s+)?({meses})\s*(?:de(?:l)?\s+)?(\d{{4}})", t)
        if m:
            mes = 9 if m.group(2) == "setiembre" else MESES.index(m.group(2)) + 1
            return date(int(m.group(3)), mes, int(m.group(1)))
        m = re.search(rf"({meses})\s*(?:de(?:l)?\s+)?(\d{{4}})", t)
        if m:
            mes = 9 if m.group(1) == "setiembre" else MESES.index(m.group(1)) + 1
            return fin_de_mes(int(m.group(2)), mes)
    except ValueError:
        return None
    return None


# --------------------------------------------------------------------------
# Carga histórica
# --------------------------------------------------------------------------
def procesar_historica(filas, tipo_cartera, usuario, fecha_corte, archivo=None):
    """Guarda un corte antiguo solo como foto. No toca responsables, saldos actuales ni retiros."""
    from .importer import CargaError, _convertir

    if fecha_corte is None:
        raise CargaError("Indique la fecha del corte (no se pudo leer del nombre del archivo).")
    if fecha_corte > hoy():
        raise CargaError("La fecha del corte no puede ser futura.")
    momento = datetime.combine(fecha_corte, datetime.min.time()) + timedelta(hours=8)
    carga = Carga(usuario_id=usuario.id if usuario else None, origen="historico", archivo=archivo,
                  tipo_cartera=tipo_cartera, total_filas=len(filas), modo="historica", fecha=momento)
    db.session.add(carga)
    db.session.flush()
    socios = {s.cedula: s for s in Socio.query.all()}
    operaciones = {o.numero: o for o in Operacion.query.all()}
    vistos, detalles = set(), []
    for i, fila in enumerate(filas, start=1):
        cedula = limpiar_cedula(fila.get("cedula"))
        nombre = limpiar_texto(fila.get("nombre"))
        numero = limpiar_texto(fila.get("numero_operacion"))
        det = CargaDetalle(carga_id=carga.id, fila=fila.get("_fila", i), numero_operacion=numero, cedula=cedula,
                           nombre=nombre)
        detalles.append(det)
        try:
            if not cedula or not nombre or not numero:
                raise ValueError("cédula, nombre y número de operación son obligatorios")
            if numero in vistos:
                raise ValueError("número de operación repetido en el archivo")
            datos = _convertir(fila)
        except ValueError as exc:
            det.resultado, det.mensaje = "error", str(exc)
            carga.errores += 1
            continue
        vistos.add(numero)
        op = operaciones.get(numero)
        if op is None:
            socio = socios.get(cedula)
            if socio is None:
                socio = Socio(cedula=cedula, nombre=nombre)
                db.session.add(socio)
                socios[cedula] = socio
            # Ya no está en la cartera actual: queda como retirada, con su historia consultable.
            op = Operacion(numero=numero, socio=socio, tipo_cartera=tipo_cartera, estado="retirada", origen="historico",
                           fecha_retiro=momento, ultima_carga_id=None,
                           **{k: v for k, v in datos.items() if k in (
                               "producto", "agencia", "monto_original", "saldo_capital", "saldo_total", "dias_mora",
                               "calificacion", "estado_cartera", "numero_juicio") and v is not None})
            db.session.add(op)
            operaciones[numero] = op
            det.mensaje = "Ya no está en la cartera actual: se guardó como retirada"
        dias = datos.get("dias_mora") or 0
        saldo = datos.get("saldo_total") or CERO
        det.operacion = op
        det.resultado = "historico"
        det.asignado_a_id = op.asignado_a_id
        det.saldo_total, det.dias_mora = saldo, dias
        det.calificacion = riesgo.calificacion(dias, datos.get("producto") or op.producto, datos.get("calificacion"))
        det.estado_cartera = riesgo.estado_cartera(dias, datos.get("estado_cartera") or None)
        carga.continuan += 1
        carga.saldo_total += saldo
    if not carga.continuan:
        db.session.rollback()
        raise CargaError("Ninguna fila es válida; no se guardó nada. Revise el formato del archivo.")
    db.session.add_all(detalles)
    auditar("carga_historica", f"Carga histórica #{carga.id} {tipo_cartera} con fecha {fecha_corte:%d/%m/%Y}: "
                               f"{carga.continuan} operaciones, {carga.errores} errores", usuario)
    db.session.commit()
    return carga


# --------------------------------------------------------------------------
# Foto de la cartera en una fecha
# --------------------------------------------------------------------------
def cortes_hasta(fecha, tipo=""):
    """Último corte completo o histórico de cada tipo de cartera hasta `fecha` (incluida)."""
    q = Carga.query.filter(Carga.modo.in_(MODOS_FOTO), Carga.fecha < datetime.combine(fecha + timedelta(days=1), datetime.min.time()))
    if tipo:
        q = q.filter(Carga.tipo_cartera == tipo)
    ultimos = {}
    for c in q.order_by(Carga.fecha.desc(), Carga.id.desc()):
        ultimos.setdefault(c.tipo_cartera, c)
    return list(ultimos.values())


def foto(fecha, en_scope, tipo="", con_socios=False):
    """Cartera como estaba en `fecha`: por estado (con el juicio en paralelo), calificación y tramo de mora.

    con_socios=True agrega cuántos socios/clientes distintos hay en cada estado y calificación."""
    cortes = cortes_hasta(fecha, tipo)
    est = {e: {"casos": 0, "saldo": CERO, "con_juicio": 0, "saldo_juicio": CERO} for e in riesgo.ESTADOS_CARTERA}
    calif = defaultdict(lambda: {"casos": 0, "saldo": CERO})
    en_mora = [0, CERO]
    socios_est, socios_calif = defaultdict(set), defaultdict(set)
    if cortes:
        q = db.session.query(CargaDetalle.estado_cartera, CargaDetalle.dias_mora, CargaDetalle.calificacion,
                             Operacion.numero_juicio.isnot(None), func.count(CargaDetalle.id),
                             func.coalesce(func.sum(CargaDetalle.saldo_total), 0)) \
            .join(Operacion, CargaDetalle.operacion_id == Operacion.id) \
            .filter(CargaDetalle.carga_id.in_([c.id for c in cortes]), CargaDetalle.operacion_id.in_(en_scope),
                    CargaDetalle.resultado.in_(RESULTADOS_ACTIVOS)) \
            .group_by(CargaDetalle.estado_cartera, CargaDetalle.dias_mora, CargaDetalle.calificacion,
                      Operacion.numero_juicio.isnot(None))
        for guardado, dias, cal, juicio, n, saldo in q:
            saldo = Decimal(saldo or 0)
            e = riesgo.estado_cartera(dias, guardado)
            x = est[e]
            x["casos"] += n
            x["saldo"] += saldo
            if juicio:
                x["con_juicio"] += n
                x["saldo_juicio"] += saldo
            c = riesgo.normalizar_calificacion(cal) or riesgo.calcular(dias)
            calif[c]["casos"] += n
            calif[c]["saldo"] += saldo
            if (dias or 0) > 0:
                en_mora[0] += n
                en_mora[1] += saldo
        if con_socios:
            for guardado, dias, cal, socio_id in db.session.query(
                    CargaDetalle.estado_cartera, CargaDetalle.dias_mora, CargaDetalle.calificacion, Operacion.socio_id) \
                    .join(Operacion, CargaDetalle.operacion_id == Operacion.id) \
                    .filter(CargaDetalle.carga_id.in_([c.id for c in cortes]), CargaDetalle.operacion_id.in_(en_scope),
                            CargaDetalle.resultado.in_(RESULTADOS_ACTIVOS)).distinct():
                socios_est[riesgo.estado_cartera(dias, guardado)].add(socio_id)
                socios_calif[riesgo.normalizar_calificacion(cal) or riesgo.calcular(dias)].add(socio_id)
    total = sum((x["saldo"] for x in est.values()), CERO)
    casos = sum(x["casos"] for x in est.values())
    pct = lambda a, b: round(float(a) * 100 / float(b), 1) if b else 0.0  # noqa: E731
    estados = [{"estado": e, "nombre": riesgo.NOMBRES_ESTADO[e], "detalle": riesgo.DETALLE_ESTADO[e],
                "color": riesgo.COLOR_ESTADO[e], **est[e], "socios": len(socios_est[e]), "pct": pct(est[e]["saldo"], total),
                "sin_juicio": est[e]["casos"] - est[e]["con_juicio"], "con_acuerdo": 0, "vencido": CERO}
               for e in riesgo.ESTADOS_CARTERA]
    fecha_corte = max((c.fecha.date() for c in cortes), default=None)
    return {"fecha": fecha, "fecha_corte": fecha_corte, "cortes": cortes, "estados": estados, "saldo": total,
            "casos": casos, "en_mora": en_mora[0], "saldo_en_mora": en_mora[1],
            "pct_mora": pct(en_mora[1], total),
            "con_juicio": sum(x["con_juicio"] for x in est.values()),
            "calificaciones": [{"calificacion": c, "casos": calif[c]["casos"], "saldo": calif[c]["saldo"], "socios": len(socios_calif[c]),
                                "pct": pct(calif[c]["saldo"], total)} for c in riesgo.CALIFICACIONES if c in calif]}


def tendencia(hasta, en_scope, tipo="", meses=12):
    """Saldo por estado al cierre de cada uno de los últimos `meses` meses (y el mes en curso hasta `hasta`)."""
    filas = []
    anio, mes = hasta.year, hasta.month
    for _ in range(meses):
        corte = min(fin_de_mes(anio, mes), hasta)
        f = foto(corte, en_scope, tipo)
        if f["cortes"]:
            filas.append({"etiqueta": nombre_mes(anio, mes, corto=True), "anio": anio, "mes": mes, "foto": f})
        anio, mes = (anio - 1, 12) if mes == 1 else (anio, mes - 1)
    return list(reversed(filas))


def primera_fecha():
    c = Carga.query.filter(Carga.modo.in_(MODOS_FOTO)).order_by(Carga.fecha).first()
    return c.fecha.date() if c else None
