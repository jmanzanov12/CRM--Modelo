"""Lectura de archivos de cualquier core financiero, del más antiguo al más moderno.

Un core antiguo casi nunca entrega un Excel moderno: entrega un reporte de texto separado por `;` o `|`,
un archivo de ancho fijo (AS/400, COBOL), un .dbf de FoxPro, un Excel 97-2003 (.xls) o un XML. Este
módulo convierte todos esos formatos en la misma lista de filas que usa la carga por Excel, para que
la lógica de asignación sea una sola.

Formatos aceptados:
  * Excel .xlsx / .xlsm (2007 en adelante) y .xls (97-2003).
  * Texto delimitado .csv / .txt / .prn / .dat: detecta el separador (; , | tabulador) y la
    codificación (UTF-8 o Windows-1252/Latin-1, típica de sistemas antiguos).
  * Ancho fijo (sin separadores): se describe en un perfil (campo, posición inicial, largo).
  * dBase / FoxPro / Clipper .dbf.
  * XML (cualquier elemento que se repite con hijos) y JSON (lista de objetos).

Perfiles de core: el administrador guarda, por cada core, cómo se llaman sus columnas (o sus
posiciones en ancho fijo), el formato de fecha y si los montos vienen sin punto decimal. Así no hay
que tocar el código ni pedir al core que cambie su reporte.
"""
import csv
import io
import json
import os
import struct
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

EXTENSIONES = (".xlsx", ".xlsm", ".xls", ".csv", ".txt", ".prn", ".dat", ".dbf", ".xml", ".json")
EXTENSIONES_TEXTO = (".csv", ".txt", ".prn", ".dat")
CLAVE_PERFILES = "perfiles_integracion"

# Campos del CRM que se pueden mapear (los mismos de la plantilla de carga).
CAMPOS_CRM = {
    "cedula": "Cédula / RUC del socio", "nombre": "Nombre del socio", "numero_operacion": "Número de operación",
    "tipo_cartera": "Tipo de cartera", "producto": "Producto", "agencia": "Agencia", "monto_original": "Monto original",
    "saldo_capital": "Saldo de capital", "saldo_vencido": "Saldo vencido", "saldo_total": "Saldo total",
    "saldo_interes": "Interés", "saldo_mora": "Interés de mora", "saldo_otros": "Otros rubros",
    "dias_mora": "Días de mora", "cuotas_vencidas": "Cuotas vencidas", "calificacion": "Calificación de riesgo (A1…E)",
    "fecha_concesion": "Fecha de concesión",
    "fecha_vencimiento": "Fecha de vencimiento", "fecha_proximo_pago": "Fecha del próximo pago",
    "tipo_garantia": "Tipo de garantía (hipotecaria, autoliquidable)", "valor_garantia": "Valor de la garantía",
    "origen_operacion": "Origen (nueva, renovada, novación, refinanciamiento, reestructuración)",
    "novacion": "¿Es novación? (sí / no)", "gracia_meses": "Meses de gracia",
    "fecha_proximo_pago_capital": "Fecha del próximo pago de capital",
    "valor_cuota": "Valor de la cuota", "telefono": "Teléfono", "celular": "Celular", "email": "Correo",
    "ciudad": "Ciudad", "direccion": "Dirección", "direccion_trabajo": "Dirección de trabajo", "garante": "Garante",
    "cedula_garante": "Cédula del garante", "numero_juicio": "Número de juicio", "juzgado": "Juzgado",
    "estado_procesal": "Estado procesal", "tipo_proceso": "Tipo de proceso", "asignar_a": "Asignar a (usuario)",
    # Archivos de pagos del core
    "monto": "Monto del pago", "fecha": "Fecha del pago", "referencia": "Referencia del pago",
}
CAMPOS_FECHA = ("fecha_concesion", "fecha_vencimiento", "fecha_proximo_pago", "fecha_proximo_pago_capital",
                "fecha")
CAMPOS_DINERO = ("monto_original", "saldo_capital", "saldo_vencido", "saldo_total", "valor_cuota", "monto",
                 "saldo_interes", "saldo_mora", "saldo_otros", "valor_garantia")

FORMATOS_FECHA = {
    "": "Automático (dd/mm/aaaa, aaaa-mm-dd, aaaammdd)",
    "%Y%m%d": "aaaammdd (20261215)",
    "%d%m%Y": "ddmmaaaa (15122026)",
    "%d/%m/%Y": "dd/mm/aaaa",
    "%m/%d/%Y": "mm/dd/aaaa (formato de EE. UU.)",
    "%Y-%m-%d": "aaaa-mm-dd",
    "%d-%b-%Y": "dd-MMM-aaaa (15-DEC-2026, Oracle)",
    "CYYMMDD": "CAAMMDD (1261215, AS/400)",
    "juliana": "Juliana AAAADDD (2026349, AS/400)",
}


class FormatoError(Exception):
    pass


# --------------------------------------------------------------------------
# Perfiles
# --------------------------------------------------------------------------
def perfiles():
    """Perfiles guardados: {nombre: {...}}."""
    from .models import Configuracion, db

    fila = db.session.get(Configuracion, CLAVE_PERFILES)
    try:
        return json.loads(fila.valor) if fila and fila.valor else {}
    except ValueError:
        return {}


def guardar_perfiles(datos):
    from .models import Configuracion, db

    fila = db.session.get(Configuracion, CLAVE_PERFILES)
    if not fila:
        fila = Configuracion(clave=CLAVE_PERFILES)
        db.session.add(fila)
    fila.valor = json.dumps(datos, ensure_ascii=False)


def perfil(nombre):
    return perfiles().get(nombre) if nombre else None


# --------------------------------------------------------------------------
# Lectura cruda: cualquier formato -> lista de filas (listas de valores)
# --------------------------------------------------------------------------
def _bytes(archivo):
    if isinstance(archivo, (str, os.PathLike)):
        with open(archivo, "rb") as fh:
            return fh.read()
    if hasattr(archivo, "stream"):
        archivo.stream.seek(0)
        datos = archivo.stream.read()
        archivo.stream.seek(0)
        return datos
    if hasattr(archivo, "read"):
        if hasattr(archivo, "seek"):
            archivo.seek(0)
        return archivo.read()
    return bytes(archivo)


def decodificar(datos, codificacion=None):
    """UTF-8 (con o sin BOM) y, si falla, Windows-1252, que es lo que exportan Windows y los sistemas antiguos."""
    if codificacion:
        return datos.decode(codificacion, errors="replace")
    for cod in ("utf-8-sig", "cp1252"):
        try:
            return datos.decode(cod)
        except UnicodeDecodeError:
            continue
    return datos.decode("latin-1")


def _filas_excel(datos):
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(datos), read_only=True, data_only=True)
    except Exception as exc:
        raise FormatoError(f"No se pudo leer el archivo. ¿Es un Excel válido? ({exc})")
    filas = [list(f) for f in wb.worksheets[0].iter_rows(values_only=True)]
    wb.close()
    return filas


def _filas_xls(datos):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise FormatoError("Para leer .xls instale el paquete xlrd (pip install xlrd).")
    try:
        libro = xlrd.open_workbook(file_contents=datos)
    except Exception as exc:
        raise FormatoError(f"No se pudo leer el Excel 97-2003 (.xls): {exc}")
    hoja = libro.sheet_by_index(0)
    filas = []
    for r in range(hoja.nrows):
        fila = []
        for c in range(hoja.ncols):
            celda = hoja.cell(r, c)
            if celda.ctype == xlrd.XL_CELL_DATE:
                fila.append(xlrd.xldate.xldate_as_datetime(celda.value, libro.datemode))
            elif celda.ctype == xlrd.XL_CELL_EMPTY:
                fila.append(None)
            else:
                fila.append(celda.value)
        filas.append(fila)
    return filas


def _filas_texto(datos, separador=None, codificacion=None):
    texto = decodificar(datos, codificacion)
    if not separador:
        muestra = "\n".join(texto.splitlines()[:20])
        try:
            separador = csv.Sniffer().sniff(muestra, delimiters=";,|\t").delimiter
        except csv.Error:
            conteo = {s: muestra.count(s) for s in (";", "|", "\t", ",")}
            separador = max(conteo, key=conteo.get) if max(conteo.values()) else ";"
    elif separador == "\\t":
        separador = "\t"
    lector = csv.reader(io.StringIO(texto), delimiter=separador)
    return [[(v.strip() if isinstance(v, str) else v) or None for v in fila] for fila in lector]


def _filas_ancho_fijo(datos, columnas, codificacion=None, saltar=0):
    """columnas = [{"campo": "cedula", "desde": 1, "largo": 10}, ...] (posiciones contadas desde 1)."""
    if not columnas:
        raise FormatoError("El perfil de ancho fijo no tiene posiciones de columnas.")
    texto = decodificar(datos, codificacion)
    filas = [[c["campo"] for c in columnas]]
    for i, linea in enumerate(texto.splitlines()):
        if i < saltar or not linea.strip():
            continue
        filas.append([linea[int(c["desde"]) - 1:int(c["desde"]) - 1 + int(c["largo"])].strip() or None
                      for c in columnas])
    return filas


_PAGINAS_DBF = {0x01: "cp437", 0x02: "cp850", 0x03: "cp1252", 0x57: "cp1252", 0x58: "cp1252", 0x59: "cp1252",
                0x64: "cp852", 0x7D: "cp1255", 0xC8: "cp1250", 0xC9: "cp1251"}


def _filas_dbf(datos, codificacion=None):
    """Lector de dBase III / FoxPro / Clipper sin dependencias."""
    if len(datos) < 32:
        raise FormatoError("El archivo .dbf está vacío o dañado.")
    registros, largo_cab, largo_reg = struct.unpack("<IHH", datos[4:12])
    codificacion = codificacion or _PAGINAS_DBF.get(datos[29], "cp1252")
    campos, pos = [], 32
    while pos + 32 <= largo_cab and datos[pos] != 0x0D:
        d = datos[pos:pos + 32]
        nombre = d[:11].split(b"\x00")[0].decode("ascii", errors="ignore").strip()
        campos.append((nombre, chr(d[11]), d[16], d[17]))
        pos += 32
    filas = [[c[0] for c in campos]]
    for r in range(registros):
        inicio = largo_cab + r * largo_reg
        reg = datos[inicio:inicio + largo_reg]
        if len(reg) < largo_reg or reg[:1] == b"*":  # eliminado
            continue
        fila, p = [], 1
        for nombre, tipo, largo, dec in campos:
            crudo = reg[p:p + largo]
            p += largo
            if tipo == "I":
                fila.append(struct.unpack("<i", crudo)[0])
            elif tipo == "Y":
                fila.append(Decimal(struct.unpack("<q", crudo)[0]) / 10000)
            elif tipo == "B" and largo == 8:
                fila.append(struct.unpack("<d", crudo)[0])
            else:
                v = crudo.decode(codificacion, errors="replace").strip()
                if tipo == "D" and len(v) == 8 and v.isdigit():
                    fila.append(datetime.strptime(v, "%Y%m%d").date())
                elif tipo in ("N", "F") and v:
                    try:
                        fila.append(Decimal(v))
                    except InvalidOperation:
                        fila.append(v)
                elif tipo == "L":
                    fila.append(v.upper() in ("T", "Y", "S"))
                else:
                    fila.append(v or None)
        filas.append(fila)
    return filas


def _filas_xml(datos):
    import xml.etree.ElementTree as ET

    try:
        raiz = ET.fromstring(datos)
    except ET.ParseError as exc:
        raise FormatoError(f"El XML no es válido: {exc}")

    def sin_ns(tag):
        return tag.rsplit("}", 1)[-1]

    # Busca el elemento que más se repite y tiene hijos (cada uno es una fila).
    conteo = {}
    for el in raiz.iter():
        # Un registro es un elemento cuyos hijos son valores (sin más niveles adentro).
        if len(el) and all(not len(h) for h in el):
            conteo[sin_ns(el.tag)] = conteo.get(sin_ns(el.tag), 0) + 1
    if not conteo:
        raise FormatoError("El XML no tiene registros.")
    etiqueta = max(conteo, key=conteo.get)
    registros = [el for el in raiz.iter() if sin_ns(el.tag) == etiqueta]
    columnas = []
    datos_filas = []
    for el in registros:
        d = {sin_ns(k): v for k, v in el.attrib.items()}
        d.update({sin_ns(h.tag): (h.text or "").strip() or None for h in el if not len(h)})
        for k in d:
            if k not in columnas:
                columnas.append(k)
        datos_filas.append(d)
    return [columnas] + [[d.get(c) for c in columnas] for d in datos_filas]


def _filas_json(datos):
    try:
        contenido = json.loads(decodificar(datos))
    except ValueError as exc:
        raise FormatoError(f"El JSON no es válido: {exc}")
    if isinstance(contenido, dict):
        contenido = next((v for v in contenido.values() if isinstance(v, list)), [])
    if not isinstance(contenido, list) or not contenido:
        raise FormatoError("El JSON debe ser una lista de registros.")
    columnas = []
    for d in contenido:
        for k in d:
            if k not in columnas:
                columnas.append(k)
    return [columnas] + [[d.get(c) for c in columnas] for d in contenido]


def leer_tabla(archivo, nombre=None, conf=None):
    """Devuelve las filas crudas (la primera suele ser el encabezado) de cualquier formato aceptado."""
    conf = conf or {}
    nombre = (nombre or getattr(archivo, "filename", None) or str(archivo) or "").lower()
    ext = os.path.splitext(nombre)[1]
    formato = conf.get("formato") or ""
    datos = _bytes(archivo)
    if formato == "ancho_fijo":
        return _filas_ancho_fijo(datos, conf.get("posiciones"), conf.get("codificacion"),
                                 int(conf.get("saltar_lineas") or 0))
    if ext in (".xlsx", ".xlsm") or datos[:4] == b"PK\x03\x04":
        return _filas_excel(datos)
    if ext == ".xls" or datos[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return _filas_xls(datos)
    if ext == ".dbf":
        return _filas_dbf(datos, conf.get("codificacion"))
    if ext == ".xml" or datos.lstrip()[:1] == b"<":
        return _filas_xml(datos)
    if ext == ".json":
        return _filas_json(datos)
    if ext in EXTENSIONES_TEXTO or not ext:
        filas = _filas_texto(datos, conf.get("separador"), conf.get("codificacion"))
        saltar = int(conf.get("saltar_lineas") or 0)
        return filas[saltar:]
    raise FormatoError("Formato no reconocido. Use Excel (.xlsx o .xls), texto (.csv o .txt), .dbf, .xml o .json.")


# --------------------------------------------------------------------------
# Conversión de valores según el perfil
# --------------------------------------------------------------------------
def convertir_fecha(valor, formato):
    if valor in (None, "") or isinstance(valor, (date, datetime)):
        return valor
    texto = str(valor).strip()
    if isinstance(valor, float) and valor.is_integer():
        texto = str(int(valor))
    if not formato:
        return valor
    if texto.strip("0") == "":
        return None  # sistemas antiguos usan 00000000 o 0 para "sin fecha"
    if formato == "CYYMMDD":
        texto = texto.zfill(7)
        return date(1900 + int(texto[0]) * 100 + int(texto[1:3]), int(texto[3:5]), int(texto[5:7]))
    if formato == "juliana":
        return date(int(texto[:4]), 1, 1) + timedelta(days=int(texto[4:]) - 1)
    return datetime.strptime(texto, formato).date()


def convertir_monto(valor, decimales_implicitos):
    """COBOL y AS/400 suelen enviar 000012345 para 123.45 (dos decimales implícitos)."""
    if valor in (None, "") or not decimales_implicitos:
        return valor
    texto = str(valor).strip()
    negativo = texto.endswith("-") or texto.startswith("-")
    texto = texto.strip("-+ ")
    if not texto.isdigit():
        return valor
    monto = Decimal(texto) / (Decimal(10) ** int(decimales_implicitos))
    return -monto if negativo else monto


def aplicar_perfil(filas, conf, alias, obligatorias):
    """Ubica el encabezado (en las 10 primeras filas) y devuelve [{campo_crm: valor, "_fila": n}, ...]."""
    from .utils import normalizar, normalizar_camel

    conf = conf or {}
    mapa_perfil = {normalizar(k): v for k, v in (conf.get("columnas") or {}).items() if v}
    encabezado, inicio = None, 0
    for i, fila in enumerate(filas[:10]):
        from .importer import _RANGO_ALIAS

        mapeo, rango = {}, {}
        for j, c in enumerate(fila or []):
            n = normalizar(c)
            if n in mapa_perfil:
                campo, r = mapa_perfil[n], -1  # lo que dice el perfil del core manda
            else:
                clave = n if n in alias else normalizar_camel(c)
                campo, r = alias.get(clave), _RANGO_ALIAS.get(clave, 99)
            if not campo:
                continue
            previa = next((k for k, v in mapeo.items() if v == campo), None)
            if previa is None:
                mapeo[j], rango[campo] = campo, r
            elif r < rango[campo]:
                del mapeo[previa]
                mapeo[j], rango[campo] = campo, r
        if sum(1 for v in mapeo.values() if v in obligatorias) >= min(2, len(obligatorias)):
            encabezado, inicio = mapeo, i + 1
            break
    if not encabezado:
        return None, None
    formato_fecha = conf.get("formato_fecha") or ""
    decimales = conf.get("decimales_implicitos") or 0
    resultado = []
    for n, fila in enumerate(filas[inicio:], start=inicio + 1):
        if not fila or all(v is None or str(v).strip() == "" for v in fila):
            continue
        registro = {"_fila": n}
        # Fila de totales o pie del reporte: sin cédula, nombre ni operación. No es un caso; se omite.
        if all(fila[j] in (None, "") for j, c in encabezado.items() if c in obligatorias and j < len(fila)):
            continue
        for j, valor in enumerate(fila):
            campo = encabezado.get(j)
            if not campo or campo in registro:
                continue
            try:
                if campo in CAMPOS_FECHA:
                    valor = convertir_fecha(valor, formato_fecha)
                elif campo in CAMPOS_DINERO:
                    valor = convertir_monto(valor, decimales)
            except (ValueError, TypeError):
                pass  # la validación posterior informa la fila con error
            registro[campo] = valor
        resultado.append(registro)
    return encabezado, resultado


def columnas_detectadas(archivo, nombre=None, conf=None):
    """Para el asistente de perfiles: encabezados del archivo, ejemplos y el campo sugerido para cada uno."""
    from .importer import _ALIAS
    from .utils import normalizar, normalizar_camel

    filas = leer_tabla(archivo, nombre, conf)
    if not filas:
        raise FormatoError("El archivo está vacío.")
    # El encabezado es la primera fila con al menos 3 textos.
    idx = next((i for i, f in enumerate(filas[:10]) if sum(1 for v in f if isinstance(v, str) and v.strip()) >= 3), 0)
    cab = filas[idx]
    ejemplos = filas[idx + 1:idx + 4]
    salida = []
    for j, c in enumerate(cab):
        if c is None or str(c).strip() == "":
            continue
        salida.append({"columna": str(c).strip(), "sugerido": _ALIAS.get(normalizar(c)) or _ALIAS.get(normalizar_camel(c), ""),
                       "ejemplos": [str(f[j]) for f in ejemplos if j < len(f) and f[j] not in (None, "")][:3]})
    return salida
