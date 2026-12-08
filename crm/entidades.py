"""Varias entidades (cooperativas o empresas) en un mismo servidor, con información totalmente separada.

Cada entidad tiene su propia base de datos, su carpeta de documentos, sus usuarios, su cartera, sus
modelos y su configuración de correo. Una entidad no puede ver nada de la otra: son dos CRM
independientes que comparten el mismo programa. Se entra por su propia dirección:

    https://crm.midominio.com/alianza/      https://crm.midominio.com/pmv/

y en la dirección principal (https://crm.midominio.com/) aparece la lista para elegir.

Se configuran en el archivo instance/entidades.json (o el indicado en CRM_ENTIDADES):

    {"entidades": [
      {"clave": "alianza", "nombre": "Cooperativa Alianza del Valle"},
      {"clave": "pmv", "nombre": "Cooperativa Pablo Muñoz Vega",
       "config": {"DATABASE_URL": "postgresql://usuario:clave@servidor/crm_pmv", "MAIL_FROM": "cobranzas@…"}}
    ]}

Sin ese archivo, el CRM funciona como una sola entidad (como siempre).
Para los comandos de mantenimiento indique la entidad:  CRM_ENTIDAD=alianza flask --app app actualizar-db
"""
import hashlib
import json
import os
import re

from config import INSTANCE_DIR, Config

CLAVE_VALIDA = re.compile(r"^[a-z0-9][a-z0-9_-]{0,29}$")


def archivo_entidades():
    return os.environ.get("CRM_ENTIDADES") or os.path.join(INSTANCE_DIR, "entidades.json")


def leer_entidades(ruta=None):
    ruta = ruta or archivo_entidades()
    if not os.path.exists(ruta):
        return []
    with open(ruta, encoding="utf-8") as fh:
        datos = json.load(fh)
    entidades = datos.get("entidades", datos) if isinstance(datos, dict) else datos
    claves = set()
    for e in entidades:
        if not CLAVE_VALIDA.match(e.get("clave", "")):
            raise ValueError(f"Clave de entidad no válida: {e.get('clave')!r} (use minúsculas, números y guiones).")
        if e["clave"] in claves:
            raise ValueError(f"Clave de entidad repetida: {e['clave']}")
        claves.add(e["clave"])
        e.setdefault("nombre", e["clave"])
    return entidades


def config_de(entidad, base=Config):
    """Configuración propia de una entidad: base de datos, documentos, sesión y nombre separados."""
    clave = entidad["clave"]
    carpeta = os.path.join(INSTANCE_DIR, clave)
    extra = dict(entidad.get("config") or {})
    url_publica = (os.environ.get("CRM_URL_PUBLICA") or "").rstrip("/")
    atributos = {
        "ENTIDAD_CLAVE": clave,
        "ENTIDAD_NOMBRE": entidad["nombre"],
        "NOMBRE_INSTITUCION": entidad["nombre"],
        "SQLALCHEMY_DATABASE_URI": extra.pop("DATABASE_URL", None) or "sqlite:///" + os.path.join(carpeta, "crm.db"),
        "UPLOAD_FOLDER": extra.pop("UPLOAD_FOLDER", None) or os.path.join(carpeta, "documentos"),
        # Cada entidad firma sus sesiones con su propia clave y usa su propia cookie: una sesión
        # abierta en una entidad no sirve en la otra.
        "SECRET_KEY": hashlib.sha256(f"{base.SECRET_KEY}:{clave}".encode()).hexdigest(),
        "SESSION_COOKIE_NAME": f"crm_{clave}",
        "URL_PUBLICA": f"{url_publica}/{clave}" if url_publica else "",
    }
    atributos.update(extra)
    return type(f"Config_{clave}", (base,), atributos)


def crear_aplicaciones(entidades, base=Config):
    """Devuelve (aplicacion_wsgi, {clave: app_flask})."""
    from flask import Flask, render_template_string
    from werkzeug.middleware.dispatcher import DispatcherMiddleware

    from . import create_app

    apps = {e["clave"]: create_app(config_de(e, base)) for e in entidades}
    portada = Flask("portada", static_folder=os.path.join(os.path.dirname(__file__), "static"))

    @portada.route("/")
    def elegir():
        return render_template_string(PORTADA, entidades=entidades)

    return DispatcherMiddleware(portada, {f"/{clave}": app for clave, app in apps.items()}), apps


PORTADA = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>CRM de Cobranza</title>
<link href="/static/vendor/bootstrap.min.css" rel="stylesheet"><link href="/static/vendor/bootstrap-icons.min.css" rel="stylesheet">
<link rel="icon" href="/static/iconos/icono-192.png"></head>
<body class="login-fondo d-flex align-items-center" style="min-height:100vh;background:linear-gradient(135deg,#0e1b2e 0%,#1c3150 60%,#0e1b2e 100%)">
<div class="container" style="max-width:560px"><div class="card shadow">
<div class="text-center py-3" style="background:#0e1b2e;border-bottom:3px solid #c9973f;border-radius:.5rem .5rem 0 0">
<img src="/static/iconos/logo-abogado.png" alt="" style="width:150px"></div><div class="card-body p-4">
<h1 class="h4 mb-1"><i class="bi bi-briefcase-fill"></i> CRM de Cobranza</h1>
<p class="text-muted">Elija la entidad en la que va a trabajar. Cada una tiene su propia información y sus propios usuarios.</p>
<div class="list-group">{% for e in entidades %}
<a class="list-group-item list-group-item-action d-flex align-items-center gap-3 py-3" href="/{{ e.clave }}/">
<i class="bi bi-building fs-3 text-primary"></i><div><div class="fw-semibold">{{ e.nombre }}</div>
<small class="text-muted">/{{ e.clave }}/</small></div><i class="bi bi-chevron-right ms-auto"></i></a>{% endfor %}</div>
</div></div></div></body></html>"""
