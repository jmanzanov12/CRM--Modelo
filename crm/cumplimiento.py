"""Reglas de contacto con el socio según la normativa ecuatoriana.

- Ley Orgánica de Defensa del Consumidor, art. 49: gestiones de cobranza solo en días y horas
  permitidos, una gestión diaria por el mismo medio, solo con el deudor, codeudor o garante, sin
  amenazas ni hostigamiento.
- Norma General para el Tratamiento de Datos Crediticios (SPDP, resolución SPDP-SPD-2026-0052-R):
  no contactar a familiares ni terceros, y los avisos de cobro solo por los medios que el socio entregó.
- Ley Orgánica de Protección de Datos Personales.

El horario, los días, los feriados, el máximo diario y si se bloquea o solo se avisa los define el
administrador en *Cumplimiento normativo*; los valores por defecto son los del art. 49 de la LODC.
"""
from datetime import date, datetime, time, timedelta

from . import normas
from .models import Configuracion, Gestion, db

MEDIOS = {
    "llamada": "Llamada telefónica",
    "mensaje": "Mensaje (WhatsApp o SMS)",
    "correo": "Correo electrónico",
    "visita": "Visita",
    "escrito": "Notificación escrita",
}
INTERLOCUTORES = {
    "titular": "Socio (titular)",
    "codeudor": "Codeudor",
    "garante": "Garante",
    "tercero": "Tercero (familiar, compañero u otra persona)",
    "nadie": "No hubo contacto (no contesta, no ubicado)",
}
# Con un tercero no se puede negociar ni informar la deuda.
RESULTADOS_PROHIBIDOS_CON_TERCERO = ("Promesa", "Acepta acuerdo", "se niega", "Pagó")
INICIATIVA_SOCIO = "Contacto iniciado por el socio"
DIAS_SEMANA = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]

POR_DEFECTO = {
    "cumplimiento_dias": "0,1,2,3,4",
    "cumplimiento_desde": "07:00",
    "cumplimiento_hasta": "20:00",
    "cumplimiento_maximo_diario": "1",
    "cumplimiento_modo": "bloquear",  # bloquear | avisar
    "cumplimiento_feriados": "",
}

MARCO_NORMATIVO = [
    ("Ley Orgánica de Defensa del Consumidor, art. 49",
     "Gestiones de cobranza en los días y horas permitidos, una gestión diaria por el mismo medio, solo "
     "con el deudor, codeudor o garante, sin amenazas, hostigamiento ni presiones."),
    ("Norma General para el Tratamiento de Datos Crediticios (SPDP-SPD-2026-0052-R, 25-nov-2026)",
     "Prohíbe contactar a familiares o terceros y usar sus datos para cobrar; los avisos de vencimiento y "
     "mora solo por los medios que el titular entregó para ese fin."),
    ("Ley Orgánica de Protección de Datos Personales",
     "Tratamiento lícito, finalidad, minimización, seguridad y registro de accesos a los datos del titular."),
]


def medio_de(tipo):
    """Medio de contacto de un tipo de gestión (None si no es un contacto iniciado por la institución)."""
    t = (tipo or "").lower()
    if "whatsapp" in t or "sms" in t or "mensaje" in t:
        return "mensaje"
    if "llamada" in t or "telef" in t or "contacto con garante" in t:
        return "llamada"
    if "correo" in t or "email" in t:
        return "correo"
    if "visita" in t:
        return "visita"
    if "notificación escrita" in t or "notificacion escrita" in t or "carta" in t:
        return "escrito"
    return None


def reglas():
    datos = {**POR_DEFECTO, **{k: v for k, v in Configuracion.valores().items()
                                if k.startswith("cumplimiento_") and v not in (None, "")}}
    dias = {int(x) for x in datos["cumplimiento_dias"].split(",") if x.strip().isdigit()}
    propias = {
        "dias": dias,
        "desde": _hora(datos["cumplimiento_desde"], time(7)),
        "hasta": _hora(datos["cumplimiento_hasta"], time(20)),
        "maximo": max(1, int(datos["cumplimiento_maximo_diario"] or 1)),
        "modo": datos["cumplimiento_modo"] if datos["cumplimiento_modo"] in ("bloquear", "avisar") else "bloquear",
        "feriados": feriados_configurados(datos["cumplimiento_feriados"]),
        "feriados_texto": datos["cumplimiento_feriados"],
    }
    norma = normas.vigente("contacto")
    if norma:  # la entidad puede ser más estricta que la norma, nunca menos
        v = norma["valor"]
        propias["dias"] = propias["dias"] & set(v["dias"]) or set(v["dias"])
        propias["desde"] = max(propias["desde"], _hora(v["desde"], time(7)))
        propias["hasta"] = min(propias["hasta"], _hora(v["hasta"], time(20)))
        if propias["desde"] >= propias["hasta"]:  # su horario quedó fuera de la norma: rige el de la norma
            propias["desde"], propias["hasta"] = _hora(v["desde"], time(7)), _hora(v["hasta"], time(20))
        propias["maximo"] = min(propias["maximo"], v["maximo"])
    return propias


def _hora(texto, defecto):
    try:
        hh, mm = (int(x) for x in str(texto).split(":"))
        return time(hh, mm)
    except ValueError:
        return defecto


def feriados_configurados(texto):
    """Líneas «AAAA-MM-DD descripción» → {fecha: descripción}."""
    salida = {}
    for linea in (texto or "").splitlines():
        partes = linea.strip().split(None, 1)
        if not partes:
            continue
        try:
            salida[date.fromisoformat(partes[0])] = partes[1] if len(partes) > 1 else "Feriado"
        except ValueError:
            continue
    return salida


def _pascua(anio):
    a, b, c = anio % 19, anio // 100, anio % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    mes = (h + l_ - 7 * m + 114) // 31
    dia = ((h + l_ - 7 * m + 114) % 31) + 1
    return date(anio, mes, dia)


def feriados_sugeridos(anio):
    """Feriados nacionales de Ecuador en su fecha original. El Gobierno suele trasladar algunos por
    decreto: el administrador debe revisar la lista oficial de cada año y ajustarla."""
    pascua = _pascua(anio)
    return {
        date(anio, 1, 1): "Año Nuevo",
        pascua - timedelta(days=48): "Carnaval (lunes)",
        pascua - timedelta(days=47): "Carnaval (martes)",
        pascua - timedelta(days=2): "Viernes Santo",
        date(anio, 5, 1): "Día del Trabajo",
        date(anio, 5, 24): "Batalla de Pichincha",
        date(anio, 8, 10): "Primer Grito de Independencia",
        date(anio, 10, 9): "Independencia de Guayaquil",
        date(anio, 11, 2): "Día de Difuntos",
        date(anio, 11, 3): "Independencia de Cuenca",
        date(anio, 12, 25): "Navidad",
    }


def es_dia_habil(fecha, r=None):
    r = r or reglas()
    return fecha.weekday() in r["dias"] and fecha not in r["feriados"]


def problemas_de_horario(momento, r=None):
    r = r or reglas()
    if momento.date() in r["feriados"]:
        return [f"El {momento:%d/%m/%Y} es feriado ({r['feriados'][momento.date()]})."]
    if momento.weekday() not in r["dias"]:
        return [f"No se permiten gestiones de cobranza los días {DIAS_SEMANA[momento.weekday()].lower()}."]
    if not (r["desde"] <= momento.time() <= r["hasta"]):
        return [f"Fuera del horario permitido ({r['desde']:%H:%M} a {r['hasta']:%H:%M})."]
    return []


def medios_bloqueados(socio):
    return {m for m in (socio.no_contactar or "").split(",") if m}


def verificar_contacto(socio, medio, momento, interlocutor=None, resultado=None, excluir_id=None, r=None):
    """Lista de incumplimientos de un contacto (vacía si cumple la norma)."""
    if not medio:
        return []
    r = r or reglas()
    problemas = problemas_de_horario(momento, r)
    if medio in medios_bloqueados(socio):
        problemas.append(f"El socio pidió no ser contactado por {MEDIOS[medio].lower()}.")
    inicio = datetime.combine(momento.date(), time.min)
    q = Gestion.query.filter(Gestion.socio_id == socio.id, Gestion.medio == medio,
                             db.func.coalesce(Gestion.fecha_contacto, Gestion.fecha) >= inicio,
                             db.func.coalesce(Gestion.fecha_contacto, Gestion.fecha) < inicio + timedelta(days=1))
    q = q.filter(db.or_(Gestion.cumplimiento.is_(None), Gestion.cumplimiento != INICIATIVA_SOCIO))
    if excluir_id:
        q = q.filter(Gestion.id != excluir_id)
    if q.count() >= r["maximo"]:
        problemas.append(f"Ya hubo {q.count()} gestión(es) por {MEDIOS[medio].lower()} con este socio ese día "
                         f"(máximo {r['maximo']}).")
    if interlocutor == "tercero" and resultado and any(p.lower() in resultado.lower()
                                                       for p in RESULTADOS_PROHIBIDOS_CON_TERCERO):
        problemas.append("Con un tercero no se puede negociar ni informar la deuda: solo se puede dejar recado "
                         "para que el socio se comunique.")
    return problemas


def evaluar_historial(gestiones, r=None):
    """Evalúa gestiones ya registradas (también las anteriores a estas reglas). Devuelve {id: [problemas]}."""
    r = r or reglas()
    por_dia = {}
    salida = {}
    for g in sorted(gestiones, key=lambda x: (x.fecha_contacto or x.fecha, x.id)):
        medio = g.medio or medio_de(g.tipo)
        if not medio or g.categoria == "judicial" or g.cumplimiento == INICIATIVA_SOCIO:
            salida[g.id] = []
            continue
        momento = g.fecha_contacto or g.fecha
        problemas = problemas_de_horario(momento, r)
        clave = (g.socio_id, medio, momento.date())
        por_dia[clave] = por_dia.get(clave, 0) + 1
        if por_dia[clave] > r["maximo"]:
            problemas.append(f"Gestión n.º {por_dia[clave]} del día por {MEDIOS[medio].lower()}.")
        if g.interlocutor == "tercero" and g.resultado and any(
                p.lower() in g.resultado.lower() for p in RESULTADOS_PROHIBIDOS_CON_TERCERO):
            problemas.append("Negociación con un tercero.")
        salida[g.id] = problemas
    return salida


def avisos_de_hoy(socio, momento):
    """Para el formulario: qué medios tienen hoy una observación con este socio."""
    r = reglas()
    return {m: verificar_contacto(socio, m, momento, r=r) for m in MEDIOS}, r["modo"]


def revisar_gestion(socio, tipo, form, momento_registro):
    """Aplica la norma al registrar una gestión prejudicial desde el formulario.
    Devuelve los campos de cumplimiento para la gestión o lanza ValueError si se debe bloquear."""
    from .utils import a_fecha_hora

    medio = medio_de(tipo)
    interlocutor = form.get("interlocutor") or None
    if interlocutor not in INTERLOCUTORES:
        interlocutor = None
    momento = a_fecha_hora(form.get("fecha_contacto")) or momento_registro
    if momento > momento_registro + timedelta(minutes=5):
        raise ValueError("La fecha y hora del contacto no puede ser futura.")
    datos = {"medio": medio, "interlocutor": interlocutor, "fecha_contacto": momento, "cumplimiento": None}
    if not medio:
        return datos
    if not interlocutor:
        raise ValueError("Indique con quién se habló (socio, codeudor, garante, tercero o nadie).")
    resultado = form.get("resultado")
    if form.get("iniciativa_socio") == "1":
        if interlocutor == "tercero":
            raise ValueError("Un contacto iniciado por el socio no puede registrarse con un tercero.")
        datos["cumplimiento"] = INICIATIVA_SOCIO
        return datos
    problemas = verificar_contacto(socio, medio, momento, interlocutor, resultado)
    if not problemas:
        return datos
    con_tercero = interlocutor == "tercero" and any(p.startswith("Con un tercero") for p in problemas)
    if reglas()["modo"] == "bloquear" or con_tercero:
        pista = ""
        if not form.get("fecha_contacto") and problemas_de_horario(momento):
            pista = (" El CRM se puede usar a cualquier hora: si el contacto ocurrió dentro del horario permitido y lo "
                     "está registrando después, indique la fecha y hora real en «Indicar otra hora de contacto».")
        raise ValueError("No se puede registrar esta gestión según la norma (LODC art. 49 y norma SPDP): "
                         + " ".join(problemas) + pista)
    justificacion = (form.get("justificacion") or "").strip()
    if not justificacion:
        raise ValueError("Esta gestión tiene observaciones de cumplimiento: " + " ".join(problemas)
                         + " Escriba la justificación para registrarla.")
    datos["cumplimiento"] = (" ".join(problemas) + " Justificación: " + justificacion)[:600]
    return datos
