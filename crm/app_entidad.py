"""Punto de entrada.

Desarrollo:   flask --app app run --debug
Producción:   python app.py   (usa el servidor Waitress, apto para Windows y Linux)
"""
import os

from crm import create_app

app = aplicacion = create_app()

if os.environ.get("CRM_DETRAS_DE_PROXY") == "1":
    # Detrás de Caddy, Nginx o IIS: respeta el dominio y el HTTPS que informa el proxy.
    from werkzeug.middleware.proxy_fix import ProxyFix

    aplicacion = ProxyFix(app, x_for=1, x_proto=1, x_host=1)

if __name__ == "__main__":
    from waitress import serve

    from crm.correo import iniciar_programador
    from crm.intercambio import iniciar_integracion
    from crm.respaldos import iniciar_respaldos

    if os.environ.get("CRM_SIN_CORREOS") != "1":
        iniciar_programador(app)  # agenda diaria por correo a la hora CRM_HORA_CORREOS
    if os.environ.get("CRM_SIN_RESPALDOS") != "1":
        iniciar_respaldos(app)  # respaldo diario a la hora CRM_HORA_RESPALDO
    if os.environ.get("CRM_SIN_INTEGRACION") != "1":
        iniciar_integracion(app)  # carpeta de intercambio y eventos en línea con el core

    puerto = int(os.environ.get("PORT", "8000"))
    print(f"CRM de Cobranza escuchando en http://localhost:{puerto}")
    # Con proxy, escuche solo en la propia máquina (CRM_HOST=127.0.0.1) para que nadie salte el proxy.
    serve(aplicacion, host=os.environ.get("CRM_HOST", "0.0.0.0"), port=puerto, threads=8)
