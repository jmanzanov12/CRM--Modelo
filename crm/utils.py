"""Funciones de apoyo usadas en todo el sistema."""
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from flask import current_app, has_app_context


def _tz():
    nombre = current_app.config.get("TIMEZONE", "America/Guayaquil") if has_app_context() else "America/Guayaquil"
    return ZoneInfo(nombre)


def ahora():
    """Fecha y hora local (sin zona) de la institución."""
    return datetime.now(_tz()).replace(tzinfo=None, microsecond=0)


def hoy():
    return ahora().date()


def normalizar(texto):
    """'Número de Operación ' -> 'numero_de_operacion'. Sirve para leer encabezados de Excel."""
    if texto is None:
        return ""
    texto = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode()
    texto = re.sub(r"[^a-zA-Z0-9]+", "_", texto.strip().lower())
    return texto.strip("_")


def normalizar_camel(texto):
    """'nombreCompleto' -> 'nombre_completo'. Algunos cores exportan los encabezados en camelCase."""
    if texto is None:
        return ""
    return normalizar(re.sub(r"(?<=[a-záéíóúñ0-9])(?=[A-ZÁÉÍÓÚÑ])", "_", str(texto)))


def a_decimal(valor):
    if valor is None or valor == "":
        return None
    if isinstance(valor, (int, float, Decimal)):
        return Decimal(str(valor)).quantize(Decimal("0.01"))
    texto = str(valor).strip().replace("$", "").replace(" ", "")
    # Acepta 1.234,56 y 1,234.56
    if "," in texto and "." in texto:
        if texto.rfind(",") > texto.rfind("."):
            texto = texto.replace(".", "").replace(",", ".")
        else:
            texto = texto.replace(",", "")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        return Decimal(texto).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(f"valor numérico no válido: {valor}")


def a_entero(valor):
    d = a_decimal(valor)
    return int(d) if d is not None else None


def a_fecha_hora(valor):
    """«2026-12-08T10:30» (campo datetime-local) o «08/12/2026 10:30» → datetime. Vacío → None."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        return valor.replace(microsecond=0)
    texto = str(valor).strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(texto, fmt)
        except ValueError:
            continue
    raise ValueError(f"fecha y hora no válida: {valor}")


def a_fecha(valor):
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, (int, float)) and 19000101 <= valor <= 29991231:  # aaaammdd numérico (AS/400, COBOL)
        valor = str(int(valor))
    elif isinstance(valor, (int, float)):  # número de serie de Excel
        return date(1899, 12, 30) + timedelta(days=int(valor))
    texto = str(valor).strip()
    if len(texto) == 8 and texto.isdigit():
        try:
            return datetime.strptime(texto, "%Y%m%d").date()
        except ValueError:
            pass
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(texto[:10], fmt).date()
        except ValueError:
            continue
    raise ValueError(f"fecha no válida: {valor} (use dd/mm/aaaa)")


def limpiar_cedula(valor):
    """Quita espacios/guiones y recupera ceros a la izquierda que Excel suele borrar."""
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = re.sub(r"[^0-9A-Za-z]", "", str(valor))
    if texto.isdigit() and len(texto) in (9, 12):  # cédula (10) o RUC (13) sin el 0 inicial
        texto = "0" + texto
    return texto.upper()


def limpiar_texto(valor):
    if valor is None:
        return None
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = str(valor).strip()
    return texto or None


def dinero(valor):
    if valor is None:
        valor = 0
    moneda = current_app.config.get("MONEDA", "$") if has_app_context() else "$"
    return f"{moneda} {Decimal(valor):,.2f}"


def fecha_txt(valor):
    if not valor:
        return ""
    if isinstance(valor, datetime):
        return valor.strftime("%d/%m/%Y %H:%M")
    return valor.strftime("%d/%m/%Y")


def auditar(accion, detalle="", usuario=None):
    from flask_login import current_user

    from .models import Auditoria, db

    uid = usuario.id if usuario else (current_user.id if current_user and current_user.is_authenticated else None)
    db.session.add(Auditoria(usuario_id=uid, accion=accion, detalle=(detalle or "")[:500]))


def cedula_valida(cedula):
    """Valida cédula ecuatoriana (10 dígitos, dígito verificador) o RUC (13 dígitos que empiezan con una cédula
    válida o con RUC de sociedad). Devuelve True/False."""
    if not cedula or not cedula.isdigit() or len(cedula) not in (10, 13):
        return False
    provincia, tercero = int(cedula[:2]), int(cedula[2])
    if not (1 <= provincia <= 24 or provincia == 30):
        return False
    if len(cedula) == 13 and tercero in (6, 9):  # RUC de entidades públicas o sociedades
        return cedula[10:] != "000"
    if tercero >= 6:
        return False
    total = 0
    for i, d in enumerate(cedula[:9]):
        v = int(d) * (2 if i % 2 == 0 else 1)
        total += v - 9 if v > 9 else v
    verificador = (10 - total % 10) % 10
    return verificador == int(cedula[9]) and (len(cedula) == 10 or cedula[10:] != "000")
