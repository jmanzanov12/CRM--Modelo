"""Qué lleva esta instalación: su versión, sus funciones opcionales y las normas que le corresponden.

Todo sale de un solo archivo, paquete.json, que llega dentro del paquete de la entidad. Sin ese archivo el
CRM funciona completo, con las funciones opcionales apagadas y las normas iniciales del programa.

    {"entidad": "…", "version": "1.0.3", "generado": "2027-01-15",
     "funciones": ["reporte_semanal"],
     "normas": [{"parametro": "sbu", "desde": "2027-01-01", "hasta": null, "prioridad": 1,
                 "valor": 490, "fuente": "Acuerdo Ministerial …"}]}

Una función opcional es una carpeta de crm/opcionales/ con:
  funcion.json   nombre, descripción y tipo («especial» o «mejora»)
  __init__.py    bp (Blueprint) y, si hace falta, MENU (opciones del menú) y panel_ficha(socio)
Apagada, su pantalla responde «no existe» y no aparece en ningún menú; sus datos se conservan.
"""
import importlib
import json
import os
import re

from flask import abort, current_app, has_app_context
from flask_login import current_user
from markupsafe import Markup

from config import BASE_DIR

CARPETA_OPCIONALES = os.path.join(os.path.dirname(__file__), "opcionales")
CLAVE_FUNCION = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
VACIO = {"entidad": "", "version": "", "generado": "", "funciones": [], "normas": []}
_leidos = {}  # ruta -> (marca del archivo, contenido): solo se vuelve a leer si el archivo cambió


def version_programa():
    try:
        with open(os.path.join(BASE_DIR, "VERSION"), encoding="utf-8") as fh:
            return fh.read().strip() or "1.0"
    except OSError:
        return "1.0"


def leer(ruta):
    """Contenido de un paquete.json. Un archivo dañado no pasa en silencio: detiene el arranque."""
    try:
        s = os.stat(ruta)
    except OSError:
        return VACIO
    marca = (s.st_mtime_ns, s.st_size)
    if _leidos.get(ruta, (None,))[0] != marca:
        with open(ruta, encoding="utf-8") as fh:
            _leidos[ruta] = (marca, {**VACIO, **json.load(fh)})
    return _leidos[ruta][1]


def actual():
    if not has_app_context():
        return VACIO
    return leer(current_app.config["ARCHIVO_PAQUETE"])


def version():
    return actual()["version"] or version_programa()


# --------------------------------------------------------------------------
# Funciones opcionales
# --------------------------------------------------------------------------
def disponibles():
    """{clave: datos de funcion.json} de las funciones opcionales presentes en esta copia del programa."""
    salida = {}
    if os.path.isdir(CARPETA_OPCIONALES):
        for clave in sorted(os.listdir(CARPETA_OPCIONALES)):
            ficha = os.path.join(CARPETA_OPCIONALES, clave, "funcion.json")
            if CLAVE_FUNCION.match(clave) and os.path.exists(ficha):
                with open(ficha, encoding="utf-8") as fh:
                    salida[clave] = json.load(fh)
    return salida


def activa(clave):
    return clave in actual()["funciones"]


def registrar_opcionales(app):
    """Conecta las funciones presentes. Cada una revisa en cada pedido si está encendida."""
    from . import normas

    modulos = {}
    for clave in disponibles():
        modulo = importlib.import_module(f"crm.opcionales.{clave}")
        modulos[clave] = modulo
        bp = modulo.bp
        if not getattr(bp, "con_llave", False):  # el mismo blueprint sirve a varias aplicaciones
            bp.before_request(lambda c=clave: None if activa(c) else abort(404))
            bp.con_llave = True
        app.register_blueprint(bp)
    app.jinja_env.filters["dia"] = normas.dia
    app.extensions["opcionales"] = modulos

    @app.context_processor
    def contexto():
        return {"menu_opcional": menu_opcional, "paneles_ficha": paneles_ficha, "version_crm": version}


def _activos():
    return [(c, m) for c, m in current_app.extensions["opcionales"].items() if activa(c)]


def menu_opcional():
    return [o for _, m in _activos() for o in getattr(m, "MENU", ())
            if not o.get("roles") or current_user.rol in o["roles"]]


def paneles_ficha(socio):
    """Recuadros que las funciones encendidas agregan a la ficha del socio."""
    return Markup("").join(Markup(m.panel_ficha(socio)) for _, m in _activos() if hasattr(m, "panel_ficha"))
