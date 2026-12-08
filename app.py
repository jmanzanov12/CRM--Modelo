"""Punto de entrada.

Desarrollo:   flask --app app run --debug
Producción:   python app.py   (usa el servidor Waitress, apto para Windows y Linux)
"""
import os

from crm import create_app

app = create_app()

if __name__ == "__main__":
    from waitress import serve

    from crm.correo import iniciar_programador

    if os.environ.get("CRM_SIN_CORREOS") != "1":
        iniciar_programador(app)  # agenda diaria por correo a la hora CRM_HORA_CORREOS

    puerto = int(os.environ.get("PORT", "8000"))
    print(f"CRM de Cobranza escuchando en http://localhost:{puerto}")
    serve(app, host="0.0.0.0", port=puerto, threads=8)
