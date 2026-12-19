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
    limites = TABLA_SEPS[segmento(producto)]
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
