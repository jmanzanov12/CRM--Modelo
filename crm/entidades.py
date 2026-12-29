"""Varias entidades (cooperativas o empresas) con información totalmente separada y en reserva.

Hay dos formas de instalar el CRM para una entidad:

1. **En los servidores de la propia entidad** (recomendado cuando la entidad lo pide): se instala el
   programa solo, sin este archivo de entidades. Esa instalación no contiene ni conoce a ninguna otra
   entidad. Vea docs/INSTALACION.md.

2. **En un servidor del creador, compartido por varias entidades.** Cada entidad tiene su propia base
   de datos, carpeta de documentos, usuarios, cartera, modelos y correo. Lo ideal es que cada una
   entre por su propio dominio, así nadie ve que existen otras:

       https://crm.entidad-uno.fin.ec/        https://cobranza.entidad-dos.com/

   También se puede entrar por una ruta (https://crm.midominio.com/x7k2/); en ese caso use claves
   difíciles de adivinar, porque la dirección es lo único que separa a una entidad de otra.

   La dirección principal no muestra ninguna lista de entidades. Solo el creador, en su consola
   privada (crm/creador.py), ve cuántas entidades usan el CRM y crea el administrador de cada una.

Se configuran en instance/entidades.json (o el archivo indicado en CRM_ENTIDADES):

    {"entidades": [
      {"clave": "entidad1", "nombre": "Cooperativa Uno", "tipo": "cooperativa", "dominio": "crm.entidad-uno.fin.ec"},
      {"clave": "b9q4", "nombre": "Banco Tres", "tipo": "banco", "dominio": "cobranza.banco-tres.com"},
      {"clave": "m2v8", "nombre": "Estudio Jurídico Cuatro", "tipo": "abogados", "dominio": "crm.estudio-cuatro.ec"},
      {"clave": "x7k2", "nombre": "Cooperativa Dos",
       "config": {"DATABASE_URL": "postgresql://usuario:clave@servidor/crm_dos", "MAIL_FROM": "cobranzas@…"}}
    ]}

Sin ese archivo, el CRM funciona como una sola entidad.
Comandos de mantenimiento por entidad:  CRM_ENTIDAD=entidad1 flask --app app actualizar-db
"""
import hashlib
import json
import os
import re

from config import INSTANCE_DIR, Config

# Tipo de entidad (opcional en entidades.json, campo "tipo"): solo es una etiqueta para la consola del creador.
TIPOS_ENTIDAD = {"cooperativa": "Cooperativa", "banco": "Banco", "empresa": "Empresa de cobranza",
                 "abogados": "Abogado o estudio jurídico", "otra": "Otra"}
CLAVE_VALIDA = re.compile(r"^[a-z0-9][a-z0-9_-]{0,29}$")
RUTAS_RESERVADAS = {"static", "creador"}


def archivo_entidades():
    return os.environ.get("CRM_ENTIDADES") or os.path.join(INSTANCE_DIR, "entidades.json")


def leer_entidades(ruta=None):
    ruta = ruta or archivo_entidades()
    if not os.path.exists(ruta):
        return []
    with open(ruta, encoding="utf-8") as fh:
        datos = json.load(fh)
    entidades = datos.get("entidades", datos) if isinstance(datos, dict) else datos
    claves, dominios = set(), set()
    for e in entidades:
        if not CLAVE_VALIDA.match(e.get("clave", "")) or e["clave"] in RUTAS_RESERVADAS:
            raise ValueError(f"Clave de entidad no válida: {e.get('clave')!r} (use minúsculas, números y guiones).")
        if e["clave"] in claves:
            raise ValueError(f"Clave de entidad repetida: {e['clave']}")
        claves.add(e["clave"])
        e.setdefault("nombre", e["clave"])
        e["tipo"] = e.get("tipo") if e.get("tipo") in TIPOS_ENTIDAD else "cooperativa"
        doms = e.get("dominio") or []
        e["dominios"] = [d.strip().lower() for d in ([doms] if isinstance(doms, str) else doms) if d.strip()]
        for d in e["dominios"]:
            if d in dominios:
                raise ValueError(f"Dominio repetido: {d}")
            dominios.add(d)
    return entidades


def config_de(entidad, base=Config):
    """Configuración propia de una entidad: base de datos, documentos, sesión y nombre separados."""
    clave = entidad["clave"]
    carpeta = os.path.join(INSTANCE_DIR, clave)
    extra = dict(entidad.get("config") or {})
    url_publica = (os.environ.get("CRM_URL_PUBLICA") or "").rstrip("/")
    dominios = entidad.get("dominios") or []
    esquema = os.environ.get("CRM_ESQUEMA", "https")
    if dominios:
        url = f"{esquema}://{dominios[0]}"
    else:
        url = f"{url_publica}/{clave}" if url_publica else ""
    atributos = {
        "ENTIDAD_CLAVE": clave,
        "ENTIDAD_NOMBRE": entidad["nombre"],
        "NOMBRE_INSTITUCION": entidad["nombre"],
        "SQLALCHEMY_DATABASE_URI": extra.pop("DATABASE_URL", None) or "sqlite:///" + os.path.join(carpeta, "crm.db"),
        "UPLOAD_FOLDER": extra.pop("UPLOAD_FOLDER", None) or os.path.join(carpeta, "documentos"),
        "ARCHIVO_PAQUETE": os.path.join(carpeta, "paquete.json"),
        # Cada entidad firma sus sesiones con su propia clave, y su cookie solo se envía a su propia
        # dirección: una sesión abierta en una entidad no sirve en otra, y el navegador no le muestra
        # a una entidad las cookies (ni los nombres) de las demás.
        "SECRET_KEY": hashlib.sha256(f"{base.SECRET_KEY}:{clave}".encode()).hexdigest(),
        "SESSION_COOKIE_NAME": "crm_sesion",
        "SESSION_COOKIE_PATH": "/" if dominios else f"/{clave}/",
        "URL_PUBLICA": url,
    }
    atributos.update(extra)
    return type(f"Config_{clave}", (base,), atributos)


def crear_aplicaciones(entidades, base=Config):
    """Devuelve (aplicacion_wsgi, {clave: app_flask})."""
    from . import create_app
    from .creador import crear_consola

    apps = {e["clave"]: create_app(config_de(e, base)) for e in entidades}
    consola = crear_consola(entidades, apps, base)
    return Despachador(entidades, apps, consola), apps


class Despachador:
    """Envía cada pedido a su entidad: por dominio (recomendado) o por ruta. Lo que no corresponde a
    ninguna entidad recibe una página neutra que no menciona a nadie."""

    def __init__(self, entidades, apps, consola=None):
        from werkzeug.middleware.dispatcher import DispatcherMiddleware

        self.consola = consola
        self.por_dominio = {d: apps[e["clave"]] for e in entidades for d in e["dominios"]}
        por_ruta = {f"/{e['clave']}": apps[e["clave"]] for e in entidades if not e["dominios"]}
        raiz = _app_raiz()
        self.general = DispatcherMiddleware(raiz, por_ruta)
        self.dominio_consola = (os.environ.get("CRM_CREADOR_DOMINIO") or "").strip().lower()
        self.con_consola = self.general
        if consola is not None:
            ruta = "/" + (os.environ.get("CRM_CREADOR_RUTA") or "creador").strip("/")
            self.con_consola = DispatcherMiddleware(raiz, {**por_ruta, ruta: consola})

    def __call__(self, environ, start_response):
        host = (environ.get("HTTP_HOST") or environ.get("SERVER_NAME") or "").rsplit(":", 1)[0].lower()
        if host in self.por_dominio:
            return self.por_dominio[host](environ, start_response)
        if self.dominio_consola and host != self.dominio_consola:
            return self.general(environ, start_response)
        return self.con_consola(environ, start_response)


def _app_raiz():
    from flask import Flask

    raiz = Flask("raiz", static_folder=os.path.join(os.path.dirname(__file__), "static"))

    @raiz.route("/")
    def inicio():
        return PAGINA_NEUTRA, 200

    @raiz.errorhandler(404)
    def no_existe(_):
        return PAGINA_NEUTRA, 404

    @raiz.after_request
    def cabeceras(resp):
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers.setdefault("X-Frame-Options", "DENY")
        return resp

    return raiz


# No lista entidades ni dice cuántas hay: cada usuario entra con la dirección que le dio su administrador.
PAGINA_NEUTRA = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>ManzCore 360</title>
<link href="/static/vendor/bootstrap.min.css" rel="stylesheet"><link rel="icon" href="/static/iconos/icono-192.png"></head>
<body class="d-flex align-items-center" style="min-height:100vh;background:linear-gradient(135deg,#1b2a41 0%,#2a3f5f 60%,#1b2a41 100%)">
<div class="container" style="max-width:480px"><div class="card shadow">
<div class="text-center py-3" style="background:#1b2a41;border-bottom:3px solid #8a9bb0;border-radius:.5rem .5rem 0 0">
<img src="/static/iconos/logo-abogado.png" alt="" style="width:150px"></div><div class="card-body p-4 text-center">
<h1 class="h5 mb-2">ManzCore 360</h1>
<p class="text-muted mb-0">Ingrese con la dirección que le entregó el administrador de su institución.</p>
</div></div></div></body></html>"""
