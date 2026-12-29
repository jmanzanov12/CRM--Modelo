"""Versión de muestra en internet: además de la prueba principal, dos cooperativas ficticias y la consola.

Se enciende con CRM_EXPOSICION=1 y necesita CRM_DEMO_CLAVE (usuarios de las dos cooperativas) y CRM_ADMIN_CLAVE
(consola en /creador/). Las dos cooperativas usan un archivo propio cada una, solo con datos ficticios, y
vuelven a su estado inicial cuando el servidor se publica de nuevo. La prueba principal no cambia.
"""
import os

from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.security import generate_password_hash

from config import INSTANCE_DIR, Config

COOPERATIVAS = (("coop-uno", "Cooperativa Uno (ficticia)"), ("coop-dos", "Cooperativa Dos (ficticia)"))


def montar(principal):
    """(aplicación con todo montado, {clave: app}). Sin las dos claves devuelve solo la prueba principal."""
    clave_demo, clave_consola = os.environ.get("CRM_DEMO_CLAVE"), os.environ.get("CRM_ADMIN_CLAVE")
    if not clave_demo or not clave_consola:
        print("Exposición apagada: faltan CRM_DEMO_CLAVE o CRM_ADMIN_CLAVE.")
        return principal, {}
    from . import create_app
    from .creador import crear_consola
    from .entidades import config_de

    entidades, apps = [], {}
    for clave, nombre in COOPERATIVAS:
        carpeta = os.path.join(INSTANCE_DIR, "exposicion", clave)
        e = {"clave": clave, "nombre": nombre, "tipo": "cooperativa", "dominios": [],
             "archivo_paquete": os.path.join(carpeta, "paquete.json"),
             "config": {"DATABASE_URL": "sqlite:///" + os.path.join(carpeta, "crm.db"),
                        "UPLOAD_FOLDER": os.path.join(carpeta, "documentos"),
                        "ARCHIVO_PAQUETE": os.path.join(carpeta, "paquete.json"),
                        "MAIL_SERVER": None, "MAIL_SUPPRESS_SEND": True, "CRM_SIN_MENSAJES": True}}
        entidades.append(e)
        apps[clave] = create_app(config_de(e, Config))
        _datos_ficticios(apps[clave], clave_demo)
    consola = crear_consola(entidades, apps, Config, generate_password_hash(clave_consola), exposicion=True)
    rutas = {"/creador": consola, **{f"/{c}": a for c, a in apps.items()}}
    return DispatcherMiddleware(principal, rutas), apps


def _datos_ficticios(app, clave):
    from .models import Configuracion, User, db
    from .seed import cargar_catalogos, cargar_demo

    with app.app_context():
        if User.query.first():
            return
        cargar_catalogos()
        db.session.add(User(usuario="admin", nombre="Administrador", rol="admin", activo=True,
                            debe_cambiar_clave=False, password_hash=generate_password_hash(clave)))
        db.session.commit()
        cargar_demo()
        comun = generate_password_hash(clave)
        for u in User.query:
            u.password_hash = comun
        db.session.add(Configuracion(clave="notif_simulacion", valor="1"))
        db.session.commit()
