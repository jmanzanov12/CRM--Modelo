"""Respaldos automáticos de la base de datos y de los documentos.

Cada día (hora CRM_HORA_RESPALDO, por defecto 02:00) se guarda en la carpeta de respaldos
(CRM_CARPETA_RESPALDOS, por defecto instance/respaldos/<entidad>):
- SQLite: una copia consistente de la base (sqlite3 backup).
- PostgreSQL: un volcado con pg_dump (debe estar instalado en el servidor).
- Los documentos, comprimidos en un .zip.
Se conservan los últimos CRM_DIAS_RESPALDO días (por defecto 30). Manual: flask --app app respaldar

Recomendación: copie además esa carpeta fuera del servidor (otro disco o la nube) cada día.
"""
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import zipfile
from datetime import timedelta

from config import INSTANCE_DIR

from .utils import ahora


def carpeta_respaldos(app):
    base = os.environ.get("CRM_CARPETA_RESPALDOS") or os.path.join(INSTANCE_DIR, "respaldos")
    return os.path.join(base, app.config.get("ENTIDAD_CLAVE") or "principal")


def respaldar(app):
    """Hace un respaldo completo. Devuelve la carpeta creada."""
    momento = ahora()
    destino = os.path.join(carpeta_respaldos(app), momento.strftime("%Y-%m-%d_%H%M"))
    os.makedirs(destino, exist_ok=True)
    url = app.config["SQLALCHEMY_DATABASE_URI"]
    if url.startswith("sqlite:///"):
        origen = url[len("sqlite:///"):]
        with sqlite3.connect(origen) as fuente, sqlite3.connect(os.path.join(destino, "crm.db")) as copia:
            fuente.backup(copia)
    elif url.startswith("postgresql"):
        pg_dump = os.environ.get("CRM_PG_DUMP") or shutil.which("pg_dump")
        if not pg_dump:
            raise RuntimeError("Para respaldar PostgreSQL instale pg_dump en el servidor.")
        conexion = url.replace("postgresql+psycopg2://", "postgresql://")
        with open(os.path.join(destino, "crm.sql"), "wb") as salida:
            subprocess.run([pg_dump, "--no-owner", conexion], stdout=salida, check=True, timeout=3600)
    else:
        raise RuntimeError("Base de datos sin respaldo automático: use la herramienta de respaldo del motor.")
    documentos = app.config.get("UPLOAD_FOLDER")
    if documentos and os.path.isdir(documentos):
        with zipfile.ZipFile(os.path.join(destino, "documentos.zip"), "w", zipfile.ZIP_DEFLATED) as z:
            for raiz, _, archivos in os.walk(documentos):
                for nombre in archivos:
                    ruta = os.path.join(raiz, nombre)
                    z.write(ruta, os.path.relpath(ruta, documentos))
    limpiar_antiguos(app)
    return destino


def limpiar_antiguos(app, dias=None):
    dias = dias or int(os.environ.get("CRM_DIAS_RESPALDO", "30"))
    limite = (ahora() - timedelta(days=dias)).strftime("%Y-%m-%d")
    base = carpeta_respaldos(app)
    for nombre in os.listdir(base) if os.path.isdir(base) else []:
        if nombre[:10] < limite:
            shutil.rmtree(os.path.join(base, nombre), ignore_errors=True)


def ultimo_respaldo(app):
    base = carpeta_respaldos(app)
    nombres = sorted(os.listdir(base)) if os.path.isdir(base) else []
    return nombres[-1] if nombres else None


def iniciar_respaldos(app):
    """Hilo que respalda una vez al día a la hora indicada."""
    try:
        hh, mm = (int(x) for x in os.environ.get("CRM_HORA_RESPALDO", "02:00").split(":"))
    except ValueError:
        hh, mm = 2, 0

    def ciclo():
        while True:
            try:
                momento = ahora()
                ultimo = ultimo_respaldo(app) or ""
                if (momento.hour, momento.minute) >= (hh, mm) and not ultimo.startswith(momento.strftime("%Y-%m-%d")):
                    respaldar(app)
            except Exception as exc:  # nunca detener el servidor por un respaldo
                app.logger.error(f"Error en el respaldo automático: {exc}")
            time.sleep(300)

    hilo = threading.Thread(target=ciclo, name="respaldos", daemon=True)
    hilo.start()
    return hilo
