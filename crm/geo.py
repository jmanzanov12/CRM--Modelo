"""Georreferencia: distancias, lectura de coordenadas o enlaces de Google Maps y puntos para los mapas."""
import math
import re


def distancia_m(lat1, lng1, lat2, lng2):
    """Distancia en metros entre dos puntos (fórmula del haversine)."""
    if None in (lat1, lng1, lat2, lng2):
        return None
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def distancia_txt(metros):
    if metros is None:
        return ""
    return f"{metros:.0f} m" if metros < 1000 else f"{metros / 1000:.1f} km"


_PATRONES = [
    r"@(-?\d+\.\d+),\s*(-?\d+\.\d+)",  # .../@-2.90,-79.00,17z
    r"[?&](?:q|query|ll|destination)=(-?\d+\.\d+)(?:,|%2C)\s*(-?\d+\.\d+)",  # ?q=-2.90,-79.00
    r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)",  # enlaces largos de lugares
    r"^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$",  # "-2.90, -79.00"
]


def leer_coordenadas(texto):
    """Obtiene (lat, lng) de un texto con coordenadas o de un enlace de Google Maps. None si no hay."""
    texto = (texto or "").strip()
    for patron in _PATRONES:
        m = re.search(patron, texto)
        if m:
            lat, lng = float(m.group(1)), float(m.group(2))
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                return lat, lng
    return None


def enlace_mapa(lat, lng):
    return f"https://www.google.com/maps?q={lat:.6f},{lng:.6f}"


def enlace_ruta(lat, lng):
    """Abre Google Maps con la ruta desde donde está el usuario hasta el punto."""
    return f"https://www.google.com/maps/dir/?api=1&destination={lat:.6f},{lng:.6f}"


def enlace_waze(lat, lng):
    return f"https://waze.com/ul?ll={lat:.6f},{lng:.6f}&navigate=yes"


def puntos_del_socio(socio, gestiones, documentos):
    """Puntos para el mapa de la ficha: domicilio, trabajo, visitas con GPS y fotos georreferenciadas."""
    puntos = []
    if socio.domicilio_lat is not None:
        puntos.append({"lat": socio.domicilio_lat, "lng": socio.domicilio_lng, "tipo": "domicilio",
                       "titulo": "Domicilio", "texto": socio.direccion or ""})
    if socio.trabajo_lat is not None:
        puntos.append({"lat": socio.trabajo_lat, "lng": socio.trabajo_lng, "tipo": "trabajo",
                       "titulo": "Trabajo", "texto": socio.direccion_trabajo or ""})
    for g in gestiones:
        if g.latitud is not None and g.longitud is not None:
            puntos.append({"lat": g.latitud, "lng": g.longitud, "tipo": "gestion",
                           "titulo": f"{g.tipo} · {g.fecha.strftime('%d/%m/%Y %H:%M')}",
                           "texto": f"{g.usuario.nombre if g.usuario else ''} · {g.resultado or ''}"})
    for d in documentos:
        if d.latitud is not None and d.longitud is not None:
            puntos.append({"lat": d.latitud, "lng": d.longitud, "tipo": "foto",
                           "titulo": f"{d.tipo or 'Documento'} · {d.fecha.strftime('%d/%m/%Y %H:%M')}",
                           "texto": d.nombre_original or "", "doc_id": d.id})
    return puntos
