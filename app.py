"""Punto de entrada.

Desarrollo:   flask --app app run --debug
Producción:   python app.py   (usa el servidor Waitress, apto para Windows y Linux)

Varias entidades (cooperativas/empresas) con información separada: vea crm/entidades.py.
Comandos de mantenimiento por entidad:  CRM_ENTIDAD=entidad1 flask --app app actualizar-db
"""
import os

from crm import create_app
from crm.creador import registrar_comando
from crm.entidades import crear_aplicaciones, leer_entidades

ENTIDADES = leer_entidades()

if os.environ.get("CRM_SOLO_CONSOLA") == "1":
    # Equipo del creador: solo la consola privada, para entidades que usan el CRM en sus propios servidores.
    aplicacion, APPS = crear_aplicaciones([])
    app = aplicacion.consola
    if app is None:
        raise SystemExit("Defina CRM_CREADOR_CLAVE_HASH (se obtiene con: flask --app app clave-creador).")
elif ENTIDADES:
    aplicacion, APPS = crear_aplicaciones(ENTIDADES)
    _clave = os.environ.get("CRM_ENTIDAD")
    if _clave and _clave not in APPS:
        raise SystemExit(f"La entidad '{_clave}' no existe. Entidades: {', '.join(APPS)}")
    # `flask --app app <comando>` trabaja sobre la entidad indicada en CRM_ENTIDAD
    app = APPS[_clave] if _clave else next(iter(APPS.values()))
else:
    app = create_app()
    aplicacion, APPS = app, {"": app}
    if os.environ.get("CRM_EXPOSICION") == "1" and __name__ == "__main__":
        from crm.exposicion import montar

        aplicacion, _ = montar(app)  # muestra en internet: dos cooperativas ficticias y la consola

if APPS:
    registrar_comando(app)

if os.environ.get("CRM_DETRAS_DE_PROXY") == "1":
    # Detrás de Caddy, Nginx o IIS: respeta el dominio y el HTTPS que informa el proxy.
    from werkzeug.middleware.proxy_fix import ProxyFix

    aplicacion = ProxyFix(aplicacion, x_for=1, x_proto=1, x_host=1)

if __name__ == "__main__":
    from waitress import serve

    from crm.correo import iniciar_programador

    from crm.respaldos import iniciar_respaldos

    if os.environ.get("CRM_SIN_CORREOS") != "1":
        for a in APPS.values():
            iniciar_programador(a)  # agenda diaria por correo a la hora CRM_HORA_CORREOS
    if os.environ.get("CRM_SIN_RESPALDOS") != "1":
        for a in APPS.values():
            iniciar_respaldos(a)  # respaldo diario a la hora CRM_HORA_RESPALDO

    from crm.intercambio import iniciar_integracion

    if os.environ.get("CRM_SIN_INTEGRACION") != "1":
        for a in APPS.values():
            iniciar_integracion(a)  # carpeta de intercambio y eventos en línea con el core

    puerto = int(os.environ.get("PORT", "8000"))
    if ENTIDADES:
        print(f"  {len(APPS)} entidad(es) configurada(s). Direcciones en la consola del creador.")
    print(f"CRM de Cobranza escuchando en http://localhost:{puerto}")
    # Con proxy, escuche solo en la propia máquina (CRM_HOST=127.0.0.1) para que nadie salte el proxy.
    serve(aplicacion, host=os.environ.get("CRM_HOST", "0.0.0.0"), port=puerto, threads=8)
