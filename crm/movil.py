"""Aplicación para el celular (PWA): se instala desde el navegador, sin tiendas de aplicaciones.

Android (Chrome): menú ⋮ → "Instalar aplicación".  iPhone (Safari): Compartir → "Agregar a inicio".
Requiere que el CRM esté publicado con HTTPS (en la red local o en la nube)."""
from flask import Blueprint, current_app, jsonify, make_response, render_template, request, url_for

bp = Blueprint("movil", __name__)

VERSION_CACHE = "crm-v2"


@bp.route("/manifest.webmanifest")
def manifest():
    nombre = current_app.config.get("NOMBRE_INSTITUCION", "Cooperativa")
    resp = jsonify({
        "name": f"{current_app.config.get('MARCA', 'ManzCore 360')} · {nombre}",
        "short_name": current_app.config.get("MARCA", "ManzCore 360")[:24], "lang": "es",
        "start_url": url_for("main.inicio"), "scope": (request.script_root or "") + "/", "display": "standalone",
        "background_color": "#ffffff", "theme_color": "#1b2a41",
        "icons": [
            {"src": url_for("static", filename="iconos/icono-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": url_for("static", filename="iconos/icono-512.png"), "sizes": "512x512", "type": "image/png",
             "purpose": "any maskable"},
        ],
        "shortcuts": [
            {"name": "Seguimiento", "url": url_for("seguimiento.lista")},
            {"name": "Mi cartera", "url": url_for("main.cartera")},
            {"name": "Alertas", "url": url_for("alertas.lista")},
        ],
    })
    resp.mimetype = "application/manifest+json"
    return resp


@bp.route("/sw.js")
def service_worker():
    """Guarda en el celular los archivos fijos (estilos, iconos) para que abra rápido y muestra un
    aviso si no hay conexión. Los datos de cartera NO se guardan en el teléfono, por seguridad."""
    estaticos = [url_for("static", filename=f) for f in (
        "vendor/bootstrap.min.css", "vendor/bootstrap-icons.min.css", "estilo.css", "vendor/bootstrap.bundle.min.js",
        "iconos/icono-192.png")]
    js = render_template("movil/sw.js", version=f"{VERSION_CACHE}{request.script_root}", estaticos=estaticos,
                         offline=url_for("movil.sin_conexion"), prefijo_static=url_for("static", filename=""))
    resp = make_response(js)
    resp.mimetype = "application/javascript"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = (request.script_root or "") + "/"
    return resp


@bp.route("/sin-conexion")
def sin_conexion():
    return render_template("movil/sin_conexion.html")


@bp.route("/instalar")
def instalar():
    return render_template("movil/instalar.html")
