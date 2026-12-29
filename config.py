"""Configuración del CRM.

Todos los valores se pueden cambiar con variables de entorno, sin tocar el código.
Por ejemplo, para usar PostgreSQL en producción:
    DATABASE_URL=postgresql://usuario:clave@servidor/crm
"""
import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")

# Lee el archivo .env (si existe) para no tener que configurar variables a mano.
_env = os.path.join(BASE_DIR, ".env")
if os.path.exists(_env):
    with open(_env, encoding="utf-8") as fh:
        for linea in fh:
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                clave, valor = linea.split("=", 1)
                os.environ.setdefault(clave.strip(), valor.strip())


def _clave_secreta():
    """SECRET_KEY de la variable de entorno; si no existe, una al azar guardada en instance/.clave_secreta
    (se crea la primera vez). Así ninguna instalación queda con una clave conocida."""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    import secrets

    ruta = os.path.join(INSTANCE_DIR, ".clave_secreta")
    try:
        if not os.path.exists(ruta):
            os.makedirs(INSTANCE_DIR, exist_ok=True)
            with open(ruta, "w", encoding="utf-8") as fh:
                fh.write(secrets.token_hex(32))
        with open(ruta, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:  # carpeta de solo lectura: clave al azar por proceso (las sesiones se cierran al reiniciar)
        return secrets.token_hex(32)


def _url_base(url):
    """PostgreSQL siempre con el controlador psycopg2 (el instalado): SQLAlchemy 2.1 usa otro por defecto
    y algunos servicios entregan la dirección como postgres://."""
    for prefijo in ("postgres://", "postgresql://"):
        if url.startswith(prefijo):
            return "postgresql+psycopg2://" + url[len(prefijo):]
    return url


class Config:
    # Clave para firmar las sesiones: variable SECRET_KEY o una al azar propia de esta instalación.
    SECRET_KEY = _clave_secreta()

    # Base de datos: SQLite por defecto (un archivo), PostgreSQL/MySQL/SQL Server en producción.
    SQLALCHEMY_DATABASE_URI = _url_base(os.environ.get(
        "DATABASE_URL", "sqlite:///" + os.path.join(INSTANCE_DIR, "crm.db")
    ))
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Carpeta donde se guardan los documentos cargados (demandas, actas, etc.).
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", os.path.join(INSTANCE_DIR, "documentos"))
    # Versión, funciones y normas de esta entidad (llega en su paquete; vea crm/paquete.py).
    ARCHIVO_PAQUETE = os.environ.get("CRM_ARCHIVO_PAQUETE", os.path.join(BASE_DIR, "paquete.json"))
    MAX_CONTENT_LENGTH = int(os.environ.get("MAX_UPLOAD_MB", "100")) * 1024 * 1024
    ALLOWED_EXTENSIONS = {"pdf", "jpg", "jpeg", "png", "webp", "heic", "heif", "doc", "docx", "odt", "rtf", "tif",
                          "tiff", "bmp", "gif", "xls", "xlsx", "csv", "txt", "msg", "eml"}

    # Zona horaria y moneda (supuesto: Ecuador).
    TIMEZONE = os.environ.get("CRM_TIMEZONE", "America/Guayaquil")
    MONEDA = os.environ.get("CRM_MONEDA", "$")
    NOMBRE_INSTITUCION = os.environ.get("CRM_INSTITUCION", "Cooperativa")
    # Marca del producto y firma propietaria: siempre visibles, aunque cada cliente ponga su logo y colores.
    MARCA = os.environ.get("CRM_MARCA", "ManzCore 360")
    FIRMA = os.environ.get("CRM_FIRMA", "Ab. José Alberto Manzano Villena")

    # Reglas de alertas.
    DIAS_SIN_GESTION = int(os.environ.get("CRM_DIAS_SIN_GESTION", "8"))
    DIAS_AVISO_CUOTA = int(os.environ.get("CRM_DIAS_AVISO_CUOTA", "3"))

    # Cierre de sesión por inactividad (minutos).
    PERMANENT_SESSION_LIFETIME = int(os.environ.get("CRM_SESION_MINUTOS", "60")) * 60

    # Con HTTPS (detrás de un proxy), la cookie de sesión solo viaja cifrada.
    SESSION_COOKIE_SECURE = os.environ.get("CRM_DETRAS_DE_PROXY") == "1" or os.environ.get("CRM_COOKIE_SEGURA") == "1"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"

    ITEMS_POR_PAGINA = 50

    # Correo para alertas (agenda diaria, acuerdos, reasignaciones).
    MAIL_SERVER = os.environ.get("MAIL_SERVER")  # p. ej. smtp.office365.com o smtp.gmail.com
    MAIL_PORT = int(os.environ.get("MAIL_PORT", "587"))
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD")
    MAIL_USE_TLS = os.environ.get("MAIL_USE_TLS", "1") == "1"
    MAIL_USE_SSL = os.environ.get("MAIL_USE_SSL", "0") == "1"
    MAIL_FROM = os.environ.get("MAIL_FROM")
    MAIL_SUPPRESS_SEND = False
    # Los avisos al socio salen desde el correo institucional del usuario (0 = siempre desde la cuenta general)
    REMITENTE_USUARIO = os.environ.get("CRM_REMITENTE_USUARIO", "1") == "1"
    # 1 = no envía SMS ni WhatsApp de verdad (los registra como simulados); útil para probar.
    CRM_SIN_MENSAJES = os.environ.get("CRM_SIN_MENSAJES") == "1"
    HORA_CORREOS = os.environ.get("CRM_HORA_CORREOS", "07:00")
    CORREO_COPIA = os.environ.get("CRM_CORREO_COPIA", "")
    URL_PUBLICA = os.environ.get("CRM_URL_PUBLICA", "")

    # Firma electrónica: 1 = consulta en línea a la entidad emisora si el certificado está revocado.
    FIRMA_REVISAR_REVOCACION = os.environ.get("CRM_FIRMA_REVOCACION", "1") == "1"

    # Mapas: capa de calles (OpenStreetMap por defecto; puede usar otro proveedor de mosaicos).
    MAPA_MOSAICOS = os.environ.get("CRM_MAPA_MOSAICOS", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    MAPA_ATRIBUCION = os.environ.get("CRM_MAPA_ATRIBUCION", "© colaboradores de OpenStreetMap")


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    WTF_CSRF_ENABLED = False
    MAIL_SUPPRESS_SEND = True
    FIRMA_REVISAR_REVOCACION = False
