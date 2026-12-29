"""Calificación de riesgo de la cartera (A1, A2, A3, B1, B2, C1, C2, D, E).

Regla:
  1. Si el core envía la calificación (columna "calificacion" en la carga o en la API), manda esa.
  2. Si no la envía, el CRM la calcula con los días de mora y el segmento del crédito, según la tabla
     de la SEPS para cooperativas y mutualistas (Codificación de Resoluciones Monetarias, Libro I,
     Título II, Capítulo XXXVI, Sección IV, art. 44; presentación SEPS "Calificación de activos de
     riesgo", 28-02-2023). Bancos y empresas que usan otra tabla deben enviar la calificación desde
     su core para que el CRM la respete.

Cada pago guarda la calificación y los días de mora que tenía la operación ese día: así los reportes
dicen en qué calificación pagó el socio.
"""
from . import normas
from .utils import normalizar

CALIFICACIONES = ("A1", "A2", "A3", "B1", "B2", "C1", "C2", "D", "E")
NOMBRES_RIESGO = {
    "A1": "Riesgo normal", "A2": "Riesgo normal", "A3": "Riesgo normal",
    "B1": "Riesgo potencial", "B2": "Riesgo potencial",
    "C1": "Riesgo deficiente", "C2": "Riesgo deficiente",
    "D": "Dudoso recaudo", "E": "Pérdida",
}

# Límite superior de días de mora de cada calificación (E = más que el último límite).
# Orden: A1, A2, A3, B1, B2, C1, C2, D
TABLA_SEPS = {
    "productivo": (0, 15, 30, 60, 90, 120, 180, 360),
    "consumo": (0, 15, 30, 45, 60, 75, 90, 120),
    "microcredito": (0, 15, 30, 45, 60, 75, 90, 120),
    "vivienda": (0, 30, 60, 120, 180, 210, 270, 450),
    "educativo": (0, 15, 30, 60, 90, 120, 180, 360),
}
SEGMENTOS = {
    "productivo": "Productivo / comercial", "consumo": "Consumo", "microcredito": "Microcrédito",
    "vivienda": "Vivienda / inmobiliario", "educativo": "Educativo",
}


def tabla_calificacion():
    """Días de mora de cada calificación: la norma vigente de la entidad o, si no hay, la tabla inicial."""
    return normas.valor("calificacion", TABLA_SEPS)


def segmento(producto):
    """Segmento de crédito a partir del nombre del producto que envía el core."""
    p = normalizar(producto or "")
    if "micro" in p:
        return "microcredito"
    if any(x in p for x in ("vivienda", "inmobil", "hipotec", "habitac")):
        return "vivienda"
    if "educa" in p or "estudi" in p:
        return "educativo"
    if any(x in p for x in ("productiv", "comercial", "pyme", "empresa", "corporativ")):
        return "productivo"
    return "consumo"


def normalizar_calificacion(valor):
    """Acepta 'A1', 'a-1', 'A 1', 'B2 ' … y devuelve la forma estándar o None."""
    if valor is None:
        return None
    v = str(valor).upper().replace("-", "").replace(" ", "").replace("_", "").strip()
    return v if v in CALIFICACIONES else None


def calcular(dias_mora, producto=None):
    limites = tabla_calificacion()[segmento(producto)]
    dias = max(int(dias_mora or 0), 0)
    for calif, tope in zip(CALIFICACIONES, limites):
        if dias <= tope:
            return calif
    return "E"


def calificacion(dias_mora, producto=None, del_core=None):
    return normalizar_calificacion(del_core) or calcular(dias_mora, producto)


def de_operacion(op):
    return calificacion(op.dias_mora, op.producto, getattr(op, "calificacion", None))


def color(calif):
    """Clase de Bootstrap para la insignia de la calificación."""
    letra = (calif or "A")[0]
    return {"A": "success", "B": "warning", "C": "danger", "D": "danger", "E": "dark"}.get(letra, "secondary")


# --------------------------------------------------------------------------
# Evolución (migración) entre calificaciones
# --------------------------------------------------------------------------
def nivel(calif):
    """Posición de la calificación (A1 = 0 … E = 8). Sirve para saber si mejoró o empeoró."""
    c = normalizar_calificacion(calif)
    return CALIFICACIONES.index(c) if c else None


def movimiento(antes, despues):
    """'mejoró', 'se mantuvo' o 'empeoró' al pasar de una calificación a otra (None si falta una)."""
    a, d = nivel(antes), nivel(despues)
    if a is None or d is None:
        return None
    return "mejoró" if d < a else ("empeoró" if d > a else "se mantuvo")


def de_corte(guardada, dias_mora, producto=None):
    """Calificación de una foto de carga: la guardada en ese corte o, en cargas antiguas, la calculada."""
    return normalizar_calificacion(guardada) or calcular(dias_mora, producto)


# Tramos de días de mora en que paga el socio (para ver con cuánta mora se recupera la cartera).
TRAMOS_PAGO = [(0, 0, "Al día (0)"), (1, 15, "1 a 15"), (16, 30, "16 a 30"), (31, 60, "31 a 60"),
               (61, 90, "61 a 90"), (91, 180, "91 a 180"), (181, 360, "181 a 360"), (361, None, "Más de 360")]


def tramo_pago(dias):
    d = max(int(dias or 0), 0)
    for desde, hasta, nombre in TRAMOS_PAGO:
        if d >= desde and (hasta is None or d <= hasta):
            return nombre
    return TRAMOS_PAGO[-1][2]


# --------------------------------------------------------------------------
# Estado de la cartera (preventiva, vigente, en resolución, vencida, castigada)
# --------------------------------------------------------------------------
# Es la forma en que la cooperativa habla de su cartera. Manda lo que marca el core (columna «estado»: en
# resolución, vencida; castigo); si el core no lo envía, se calcula con los días de mora. El juicio NO es un estado: va en paralelo
# (una operación vencida o castigada puede tener juicio, y excepcionalmente una en resolución).
ESTADOS_CARTERA = ("preventiva", "vigente", "resolucion", "vencida", "castigada")
NOMBRES_ESTADO = {
    "preventiva": "Preventiva", "vigente": "Vigente / temprana", "resolucion": "En resolución",
    "vencida": "Vencida", "castigada": "Castigada",
}
DETALLE_ESTADO = {
    "preventiva": "Al día (0 días de mora): se gestiona antes de que venza la cuota.",
    "vigente": "1 a 30 días de mora (hasta A3): mora temprana.",
    "resolucion": "31 a 180 días de mora (según el core).",
    "vencida": "181 días o más: declarada de plazo vencido (según el core).",
    "castigada": "Castigada en el core (sale del balance, pero se sigue cobrando).",
}
# Colores en orden de menor a mayor riesgo (azul → naranja → café); sin rojo, que es de las alertas.
COLOR_ESTADO = {"preventiva": "#5f9fdf", "vigente": "#2f6fb0", "resolucion": "#f4a06a", "vencida": "#c8642a",
                "castigada": "#5b3a29"}
LIMITES_ESTADO = (("preventiva", 0), ("vigente", 30), ("resolucion", 180))


def normalizar_estado_cartera(valor):
    """Lee el estado que envía el core y devuelve 'resolucion', 'vencida', 'castigada' o None.

    El corte del core puede traer la columna «estado» con VIGENTE, RESOLUCION o VENCIDA (y los castigados vienen
    aparte, con saldoCastigada). Lo que marca el core manda: hay operaciones en resolución con más de 180 días
    y vencidas con menos, porque el plazo vencido se declara. VIGENTE no se guarda: se separa en preventiva
    (0 días) y vigente / temprana (1 a 30) con los días de mora.
    También acepta una columna de castigo: «SI», «X», «1» o una fecha de castigo.
    """
    if valor is None:
        return None
    if hasattr(valor, "year"):  # fecha de castigo
        return "castigada"
    if isinstance(valor, (int, float)):
        return "castigada" if valor > 0 else None
    v = normalizar(str(valor)).strip()
    if not v or v in ("no", "n", "0", "false", "falso", "-", "ninguno", "vigente", "vigentes", "al dia"):
        return None
    if "castig" in v:
        return "castigada"
    if "resol" in v:
        return "resolucion"
    if "venc" in v:
        return "vencida"
    if v in ("si", "s", "x", "1", "true", "verdadero"):
        return "castigada"
    if any(ch.isdigit() for ch in v) and ("/" in v or "-" in v):  # fecha de castigo escrita como texto
        return "castigada"
    return None


def estado_cartera(dias_mora, del_core=None):
    """Estado de la cartera: el que marca el core (en resolución, vencida, castigada) o, si no marca nada,
    el de los días de mora (0 = preventiva, 1–30 = vigente / temprana, 31–180 = en resolución, 181+ = vencida)."""
    marcado = del_core if del_core in ESTADOS_CARTERA else normalizar_estado_cartera(del_core)
    if marcado:
        return marcado
    dias = max(int(dias_mora or 0), 0)
    return next((e for e, tope in LIMITES_ESTADO if dias <= tope), "vencida")


def estado_de_operacion(op):
    return estado_cartera(op.dias_mora, getattr(op, "estado_cartera", None))


def movimiento_estado(antes, despues):
    if antes not in ESTADOS_CARTERA or despues not in ESTADOS_CARTERA:
        return None
    a, d = ESTADOS_CARTERA.index(antes), ESTADOS_CARTERA.index(despues)
    return "mejoró" if d < a else ("empeoró" if d > a else "se mantuvo")


# --------------------------------------------------------------------------
# Provisión calculada
# --------------------------------------------------------------------------
# Porcentaje mínimo de provisión sobre el capital en cada calificación (Codificación, Libro I, Título II, Capítulo XXXVI,
# Sección V, arts. 60 y 61; presentación de la SEPS del 28-02-2023, cotejada el 29-12-2026: José confirma que la norma no
# ha variado). La tabla del art. 59 de esa presentación rigió solo hasta el 31-12-2022. Si la norma cambia, llega publicada en el paquete de la entidad (crm/normas.py).
TABLA_PROVISION = {"A1": 1, "A2": 2, "A3": 3, "B1": 6, "B2": 10, "C1": 20, "C2": 40, "D": 60, "E": 100}


def normalizar_garantia(valor):
    """'hipotecaria', 'autoliquidable' (depósitos o inversiones en garantía) o None."""
    v = normalizar(str(valor or ""))
    if "hipotec" in v:
        return "hipotecaria"
    return "autoliquidable" if "autoliquid" in v or "auto liquid" in v or "deposito" in v or "poliza" in v else None


def siguiente(calif):
    """La calificación a la que pasa si no paga (E es la última)."""
    return CALIFICACIONES[min(CALIFICACIONES.index(calif) + 1, len(CALIFICACIONES) - 1)]


def provision(op, calif=None, tabla=None):
    """Provisión estimada: el porcentaje de la calificación por el saldo de capital. La garantía autoliquidable cubre
    su valor; con garantía hipotecaria se provisiona sobre el 60 % del saldo, salvo en D y E. Ese 60 % supone un avalúo
    hecho por peritos: si lo hicieron asesores, la SEPS toma el saldo completo (cargue la garantía sin «hipotecaria»)."""
    calif = calif or de_operacion(op)
    base = float(op.saldo_capital or op.saldo_total or 0)
    garantia = getattr(op, "tipo_garantia", None)
    if garantia == "autoliquidable":
        base = max(base - float(op.valor_garantia if op.valor_garantia is not None else base), 0)
    elif garantia == "hipotecaria" and calif not in ("D", "E"):
        base *= 0.6
    return round(base * float((tabla or normas.valor("provision", TABLA_PROVISION))[calif]) / 100, 2)


def dias_para_cambiar(op):
    """(días que faltan, a qué pasa) para el próximo cambio de calificación o de estado, o None. Si el core marca la
    calificación o el estado, ese cambio lo hace el core y no se calcula aquí."""
    dias, cambios = int(op.dias_mora or 0), []
    if not normalizar_calificacion(getattr(op, "calificacion", None)):
        for calif, tope in zip(CALIFICACIONES, tabla_calificacion()[segmento(op.producto)]):
            if dias <= tope:
                cambios.append((tope + 1 - dias, siguiente(calif)))
                break
    if not normalizar_estado_cartera(getattr(op, "estado_cartera", None)):
        nombres = {0: "Temprana", 30: "En resolución", 180: "Vencida"}
        tope = next((t for _, t in LIMITES_ESTADO if dias <= t), None)
        if tope is not None:
            cambios.append((tope + 1 - dias, nombres[tope]))
    if not cambios:
        return None
    menor = min(d for d, _ in cambios)
    return menor, " y a ".join(t for d, t in cambios if d == menor)


def explicacion(op):
    """Por qué la operación tiene su calificación: si la envió el core o con qué segmento y rango se calculó."""
    del_core = normalizar_calificacion(getattr(op, "calificacion", None))
    if del_core:
        return f"{del_core}: la envía el core de la entidad (no la calcula el CRM)."
    seg = segmento(op.producto)
    limites = tabla_calificacion()[seg]
    c = calcular(op.dias_mora, op.producto)
    i = CALIFICACIONES.index(c)
    if c == "E":
        rango = f"más de {limites[-1]} días"
    elif i == 0:
        rango = "0 días"
    else:
        rango = f"{limites[i - 1] + 1} a {limites[i]} días"
    return (f"{c}: calculada por el CRM con la tabla SEPS para {SEGMENTOS[seg].lower()} "
            f"({op.dias_mora or 0} días de mora; {c} = {rango}; E desde {limites[-1] + 1} días).")
