"""Corte diario de cartera desde una carpeta compartida.

La institución deja cada día el reporte de cartera del core (p. ej. «Cartera 19 diciembre 2026 8 am.xlsx») en
una carpeta, que puede tener subcarpetas por mes. El CRM revisa la carpeta cada pocos minutos y, cuando aparece
un archivo más nuevo que el último que cargó, lo aplica como carga completa: crea los casos nuevos, actualiza
saldos, retira las operaciones que ya no vienen y asigna lo nuevo según las reglas de asignación.

* Solo LEE la carpeta: no mueve, renombra ni borra los archivos (es el archivo de cortes de la institución).
* Carga únicamente el corte más reciente; los cortes anteriores no se vuelven a procesar.
* Las dobles asignaciones se excluyen hasta que la administración las revise (como en la carpeta de intercambio).
* En un servidor Windows, la carpeta puede ser de red (\\\\servidor\\cartera); la cuenta con la que corre el
  servicio del CRM debe tener permiso de lectura sobre ella.
"""
import json
import os
import time

from .conectores import EXTENSIONES
from .intercambio import conf, guardar_conf
from .models import db
from .utils import ahora, auditar

PROFUNDIDAD = 2  # carpeta y hasta dos niveles de subcarpetas (p. ej. Cartera\12 DICIEMBRE\archivo.xlsx)


def _archivos(carpeta):
    base = carpeta.rstrip("\\/")
    nivel_base = base.count(os.sep)
    for raiz, dirs, archivos in os.walk(base):
        if raiz.count(os.sep) - nivel_base >= PROFUNDIDAD:
            dirs[:] = []
        for nombre in archivos:
            if nombre.startswith((".", "~")) or not nombre.lower().endswith(EXTENSIONES):
                continue
            yield os.path.join(raiz, nombre)


def ultimo_estado():
    try:
        return json.loads(conf("corte_ultimo", "{}"))
    except ValueError:
        return {}


def mas_reciente(carpeta):
    rutas = list(_archivos(carpeta))
    return max(rutas, key=os.path.getmtime) if rutas else None


def revisar_corte(forzar=False, esperar=60):
    """Carga el corte más reciente de la carpeta si es nuevo. Devuelve un texto con lo que pasó (o None)."""
    from .conectores import perfil
    from .importer import CargaError, leer_excel, procesar_carga

    if not forzar and conf("corte_activo") != "1":
        return None
    carpeta = conf("corte_carpeta")
    if not carpeta:
        return "No hay carpeta configurada."
    if not os.path.isdir(carpeta):
        return f"No se encuentra la carpeta {carpeta} (revise la ruta y los permisos)."
    ruta = mas_reciente(carpeta)
    if not ruta:
        return "La carpeta no tiene archivos de cartera."
    mtime = os.path.getmtime(ruta)
    anterior = ultimo_estado()
    if anterior.get("ruta") == ruta and anterior.get("mtime") == mtime:
        return None  # ya se cargó
    if anterior.get("mtime") and mtime <= anterior["mtime"] and not forzar:
        return None  # no hay nada más nuevo que lo ya cargado
    if time.time() - mtime < esperar:
        return None  # todavía se está copiando
    tipo = conf("corte_tipo", "extrajudicial")
    nombre = os.path.basename(ruta)
    estado = {"ruta": ruta, "mtime": mtime, "archivo": nombre, "fecha": ahora().strftime("%d/%m/%Y %H:%M")}
    try:
        filas = leer_excel(ruta, nombre, perfil(conf("corte_perfil")))
        carga = procesar_carga(filas, tipo, None, "carpeta", nombre, retirar=True)
        estado.update(ok=True, carga_id=carga.id,
                      resumen=f"Carga #{carga.id}: {carga.nuevos} nuevos, {carga.continuan} continúan, "
                              f"{carga.retirados} retirados, {carga.sin_asignar} sin asignar")
    except (CargaError, ValueError, OSError) as exc:
        db.session.rollback()
        estado.update(ok=False, resumen=f"No se pudo cargar: {exc}")
    guardar_conf("corte_ultimo", json.dumps(estado, ensure_ascii=False))
    auditar("Corte diario de cartera", f"{nombre}: {estado['resumen']}"[:500])
    db.session.commit()
    return estado["resumen"]
