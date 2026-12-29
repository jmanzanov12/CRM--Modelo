"""Valores que dependen de la norma, con la fecha desde la que rigen.

Cada entidad puede tener su propia norma. El paquete trae solo las que le corresponden; si hay varias del
mismo parámetro, manda la de mayor prioridad (la propia de la entidad sobre la de su tipo, y esta sobre la
general) y, entre iguales, la más reciente ya vigente. Sin ninguna, rigen los valores iniciales del programa.
"""
from datetime import date

from . import paquete
from .utils import hoy

CALIFICACIONES = ("A1", "A2", "A3", "B1", "B2", "C1", "C2", "D", "E")
SEGMENTOS = {"productivo": "Productivo / comercial", "consumo": "Consumo", "microcredito": "Microcrédito",
             "vivienda": "Vivienda / inmobiliario", "educativo": "Educativo"}
DIAS = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")
PARAMETROS = {
    "provision": "Porcentajes de provisión por calificación",
    "calificacion": "Días de mora de cada calificación",
    "contacto": "Días y horario para contactar al socio",
    "sbu": "Salario básico unificado",
    "abandono": "Meses para el abandono del proceso",
}


def vigente(parametro, fecha=None):
    """La norma en vigor (dict con valor, desde y fuente) o None."""
    return elegir(paquete.actual()["normas"], parametro, fecha or hoy())


def elegir(normas, parametro, fecha):
    dia = fecha.isoformat()
    rigen = [n for n in normas if n["parametro"] == parametro and n["desde"] <= dia
             and (not n.get("hasta") or dia <= n["hasta"])]
    return max(rigen, key=lambda n: (n.get("prioridad", 1), n["desde"], n.get("orden", 0)), default=None)


def dia(iso):
    """2027-02-01 → 01/02/2027."""
    return "/".join(reversed(iso.split("-")))


def valor(parametro, inicial, fecha=None):
    n = vigente(parametro, fecha)
    return n["valor"] if n else inicial


# --------------------------------------------------------------------------
# Lectura y revisión de lo que se escribe en la consola
# --------------------------------------------------------------------------
def _entero(form, campo, nombre, minimo, maximo):
    try:
        v = int(str(form.get(campo, "")).strip())
    except ValueError:
        raise ValueError(f"«{nombre}»: escriba un número entero.")
    if not minimo <= v <= maximo:
        raise ValueError(f"«{nombre}»: va de {minimo} a {maximo}.")
    return v


def _decimal(form, campo, nombre, minimo, maximo):
    try:
        v = float(str(form.get(campo, "")).replace("%", "").replace("$", "").replace(",", ".").strip())
    except ValueError:
        raise ValueError(f"«{nombre}»: escriba un número.")
    if not minimo <= v <= maximo:
        raise ValueError(f"«{nombre}»: va de {minimo} a {maximo}.")
    return int(v) if v == int(v) else v


def leer_valor(parametro, form):
    """Valor de una norma a partir del formulario; ValueError con el motivo si no es correcto."""
    if parametro == "provision":
        tabla = {c: _decimal(form, f"provision_{c}", f"Provisión {c}", 0, 100) for c in CALIFICACIONES}
        if list(tabla.values()) != sorted(tabla.values()):
            raise ValueError("La provisión no puede bajar cuando la calificación empeora.")
        return tabla
    if parametro == "calificacion":
        tabla = {}
        for seg, nombre in SEGMENTOS.items():
            dias = [_entero(form, f"dias_{seg}_{c}", f"{nombre}, {c}", 0, 3650) for c in CALIFICACIONES[:-1]]
            if any(b <= a for a, b in zip(dias, dias[1:])):
                raise ValueError(f"«{nombre}»: cada calificación debe tener más días que la anterior.")
            tabla[seg] = dias
        return tabla
    if parametro == "contacto":
        dias = sorted({int(d) for d in form.getlist("dias") if d in tuple("0123456")})
        desde, hasta = _hora(form.get("hora_desde")), _hora(form.get("hora_hasta"))
        if not dias:
            raise ValueError("Marque al menos un día permitido.")
        if desde >= hasta:
            raise ValueError("La hora de inicio debe ser anterior a la de fin.")
        return {"dias": dias, "desde": desde, "hasta": hasta,
                "maximo": _entero(form, "maximo", "Gestiones por día y medio", 1, 10)}
    if parametro == "sbu":
        return _decimal(form, "sbu", "Salario básico unificado", 1, 100000)
    if parametro == "abandono":
        return _entero(form, "abandono", "Meses para el abandono", 1, 120)
    raise ValueError("Elija qué cambia con la norma.")


def _hora(texto):
    from datetime import time

    try:
        return time.fromisoformat(str(texto or "")).strftime("%H:%M")
    except ValueError:
        raise ValueError("Escriba la hora como 07:00.")


def leer_fecha(texto, nombre, obligatoria=True):
    if not (texto or "").strip():
        if obligatoria:
            raise ValueError(f"Escriba la fecha: {nombre}.")
        return None
    try:
        return date.fromisoformat(texto.strip()).isoformat()
    except ValueError:
        raise ValueError(f"La fecha «{nombre}» no es válida.")


def resumen(parametro, v):
    """El valor en una línea, para la consola y el historial."""
    if parametro == "provision":
        return " · ".join(f"{c} {x:g} %" for c, x in v.items())
    if parametro == "calificacion":
        return "; ".join(f"{SEGMENTOS[s]}: {', '.join(map(str, d))} días" for s, d in v.items())
    if parametro == "contacto":
        return (f"{', '.join(DIAS[d] for d in v['dias'])}, de {v['desde']} a {v['hasta']}, "
                f"máximo {v['maximo']} por día y medio")
    return f"${v:,.2f}" if parametro == "sbu" else f"{v} meses"
