"""Punto de entrada.

Desarrollo:   flask --app app run --debug
Producción:   python app.py   (usa el servidor Waitress, apto para Windows y Linux)

Varias entidades (cooperativas/empresas) con información separada: vea crm/entidades.py.
Comandos de mantenimiento por entidad:  CRM_ENTIDAD=alianza flask --app app actualizar-db
"""
import os

from crm import create_app
from crm.entidades import crear_aplicaciones, leer_entidades

ENTIDADES = leer_entidades()

if ENTIDADES:
    aplicacion, APPS = crear_aplicaciones(ENTIDADES)
    _clave = os.environ.get("CRM_ENTIDAD")
    if _clave and _clave not in APPS:
        raise SystemExit(f"La entidad '{_clave}' no existe. Entidades: {', '.join(APPS)}")
    # `flask --app app <comando>` trabaja sobre la entidad indicada en CRM_ENTIDAD
    app = APPS[_clave] if _clave else next(iter(APPS.values()))
else:
    app = create_app()
    aplicacion, APPS = app, {"": app}

if __name__ == "__main__":
    from waitress import serve

    from crm.correo import iniciar_programador

    if os.environ.get("CRM_SIN_CORREOS") != "1":
        for a in APPS.values():
            iniciar_programador(a)  # agenda diaria por correo a la hora CRM_HORA_CORREOS

    puerto = int(os.environ.get("PORT", "8000"))
    if ENTIDADES:
        for clave, a in APPS.items():
            print(f"  {a.config['ENTIDAD_NOMBRE']}: http://localhost:{puerto}/{clave}/")
    print(f"CRM de Cobranza escuchando en http://localhost:{puerto}")
    serve(aplicacion, host="0.0.0.0", port=puerto, threads=8)
