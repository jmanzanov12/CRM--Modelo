"""Lectura de documentos: muestra Word, PDF, imágenes, Excel y texto dentro del CRM y saca su texto
para poder buscarlos por lo que dicen.

  * Word (.docx) y OpenDocument (.odt): texto y tablas, en el orden del documento.
  * Word antiguo (.doc) y .rtf: se convierten con LibreOffice si está instalado en el servidor.
  * PDF: texto del PDF; si es un escaneo (páginas que son fotos), se lee con reconocimiento de texto (OCR).
  * Fotos e imágenes escaneadas (.jpg, .png, .tif…): reconocimiento de texto (OCR) en español.
  * Excel, .txt y correos .eml: su contenido.

El OCR usa Tesseract (gratuito). Si no está instalado, el CRM igual muestra el documento; solo no lee
el texto de fotos y escaneos. Instalación en Windows: docs/SERVIDOR_WINDOWS.md (variable TESSERACT_CMD).
"""
import html
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

MAX_PAGINAS_OCR = 30
MAX_TEXTO = 2_000_000  # caracteres guardados por documento
EXT_IMAGEN_OCR = ("jpg", "jpeg", "png", "webp", "heic", "heif", "tif", "tiff", "bmp", "gif")
METODOS = {"word": "Word", "pdf": "Texto del PDF", "ocr": "Reconocimiento de texto (OCR)", "excel": "Excel",
           "texto": "Texto", "correo": "Correo", "": "Sin texto"}


# --------------------------------------------------------------------------
# OCR
# --------------------------------------------------------------------------
def _tesseract():
    try:
        import pytesseract
    except ImportError:
        return None
    ruta = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
    if not ruta:
        for candidata in (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                          r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
            if os.path.exists(candidata):
                ruta = candidata
                break
    if not ruta:
        return None
    pytesseract.pytesseract.tesseract_cmd = ruta
    return pytesseract


def ocr_disponible():
    return _tesseract() is not None


def _idiomas(pt):
    try:
        disponibles = set(pt.get_languages(config=""))
    except Exception:
        disponibles = set()
    elegidos = [i for i in ("spa", "eng") if i in disponibles]
    return "+".join(elegidos) or None


def ocr_imagen(imagen):
    """Texto de una imagen de PIL (o bytes). Devuelve '' si no hay OCR."""
    pt = _tesseract()
    if pt is None:
        return ""
    from PIL import Image, ImageOps

    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except Exception:
        pass
    if isinstance(imagen, (bytes, bytearray)):
        imagen = Image.open(io.BytesIO(imagen))
    imagen = ImageOps.exif_transpose(imagen)
    if imagen.mode not in ("L", "RGB"):
        imagen = imagen.convert("RGB")
    # Fotos pequeñas: se agrandan para que el OCR distinga letras
    if max(imagen.size) < 1600:
        f = 1600 / max(imagen.size)
        imagen = imagen.resize((int(imagen.width * f), int(imagen.height * f)))
    try:
        return pt.image_to_string(imagen, lang=_idiomas(pt), timeout=90) or ""
    except Exception:
        return ""


# --------------------------------------------------------------------------
# Extracción de texto por formato
# --------------------------------------------------------------------------
def _docx_bloques(ruta):
    """[('p', estilo, texto) | ('tabla', [[celdas]])] en el orden del documento."""
    from docx import Document as Docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = Docx(ruta)
    bloques = []
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, d)
            bloques.append(("p", (p.style.name if p.style is not None else "") or "", p.text))
        elif tag == "tbl":
            t = Table(el, d)
            filas = []
            for fila in t.rows:
                celdas = []
                for c in fila.cells:
                    if not celdas or c.text != celdas[-1]:  # celdas combinadas se repiten
                        celdas.append(c.text)
                filas.append(celdas)
            bloques.append(("tabla", filas))
    return bloques


def _texto_bloques(bloques):
    partes = []
    for b in bloques:
        if b[0] == "p":
            partes.append(b[2])
        else:
            partes.extend(" | ".join(c.strip() for c in fila) for fila in b[1])
    return "\n".join(partes)


def _odt_texto(ruta):
    with zipfile.ZipFile(ruta) as z:
        xml = z.read("content.xml").decode("utf-8", "replace")
    xml = re.sub(r"<text:(?:p|h)\b[^>]*>", "\n", xml)
    xml = re.sub(r"<text:(?:tab|s)\b[^>]*/>", " ", xml)
    return html.unescape(re.sub(r"<[^>]+>", "", xml)).strip()


def _convertir_con_libreoffice(ruta, formato="docx"):
    """Word 97-2003 (.doc) o .rtf → .docx con LibreOffice, si está instalado. Devuelve la ruta nueva o None."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    for candidata in (r"C:\Program Files\LibreOffice\program\soffice.exe",
                      r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if not soffice and os.path.exists(candidata):
            soffice = candidata
    if not soffice:
        return None
    salida = tempfile.mkdtemp(prefix="crm_doc_")
    try:
        subprocess.run([soffice, "--headless", "--convert-to", formato, "--outdir", salida, ruta],
                       capture_output=True, timeout=120, check=False)
    except Exception:
        return None
    for nombre in os.listdir(salida):
        if nombre.endswith("." + formato):
            return os.path.join(salida, nombre)
    return None


def _rtf_texto(ruta):
    with open(ruta, "rb") as fh:
        datos = fh.read().decode("cp1252", "replace")
    datos = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("cp1252", "replace"), datos)
    datos = re.sub(r"\\par[d]?\b ?", "\n", datos)
    datos = re.sub(r"\{\\\*[^{}]*\}|\\[a-zA-Z]+-?\d* ?|[{}]", "", datos)
    return datos.strip()


def _pdf_texto(ruta, con_ocr=True):
    from pypdf import PdfReader

    lector = PdfReader(ruta)
    paginas = []
    escaneadas = 0
    for i, pagina in enumerate(lector.pages):
        try:
            texto = pagina.extract_text() or ""
        except Exception:
            texto = ""
        if len(texto.strip()) < 25 and con_ocr and i < MAX_PAGINAS_OCR and ocr_disponible():
            # Página escaneada: se lee la foto de la página
            leido = []
            try:
                for img in pagina.images:
                    leido.append(ocr_imagen(img.image))
            except Exception:
                pass
            if any(t.strip() for t in leido):
                texto = "\n".join(leido)
                escaneadas += 1
        paginas.append(texto)
    metodo = "ocr" if escaneadas and escaneadas >= len(paginas) / 2 else "pdf"
    return "\n\f\n".join(paginas), metodo


def _excel_filas(ruta, ext, limite=None):
    if ext == "xls":
        import xlrd

        hoja = xlrd.open_workbook(ruta).sheet_by_index(0)
        filas = [hoja.row_values(i) for i in range(hoja.nrows)]
    else:
        from openpyxl import load_workbook

        wb = load_workbook(ruta, read_only=True, data_only=True)
        filas = [list(f) for f in wb.worksheets[0].iter_rows(values_only=True)]
    return filas[:limite] if limite else filas


def _eml_texto(ruta):
    from email import policy
    from email.parser import BytesParser

    with open(ruta, "rb") as fh:
        msg = BytesParser(policy=policy.default).parse(fh)
    cuerpo = msg.get_body(preferencelist=("plain", "html"))
    texto = cuerpo.get_content() if cuerpo else ""
    if cuerpo is not None and cuerpo.get_content_type() == "text/html":
        texto = html.unescape(re.sub(r"<[^>]+>", " ", texto))
    cab = "\n".join(f"{k}: {msg.get(k, '')}" for k in ("From", "To", "Date", "Subject"))
    return f"{cab}\n\n{texto}"


def _leer_texto_plano(ruta):
    with open(ruta, "rb") as fh:
        datos = fh.read(MAX_TEXTO)
    for cod in ("utf-8-sig", "cp1252"):
        try:
            return datos.decode(cod)
        except UnicodeDecodeError:
            continue
    return datos.decode("latin-1", "replace")


def extraer_texto(ruta, ext, con_ocr=True):
    """(texto, método). Nunca lanza error: si no se puede leer, devuelve ('', '')."""
    ext = (ext or "").lower().lstrip(".")
    try:
        if ext == "docx":
            texto, metodo = _texto_bloques(_docx_bloques(ruta)), "word"
        elif ext == "odt":
            texto, metodo = _odt_texto(ruta), "word"
        elif ext in ("doc", "rtf"):
            convertido = _convertir_con_libreoffice(ruta)
            if convertido:
                texto, metodo = _texto_bloques(_docx_bloques(convertido)), "word"
            elif ext == "rtf":
                texto, metodo = _rtf_texto(ruta), "word"
            else:
                texto, metodo = "", ""
        elif ext == "pdf":
            texto, metodo = _pdf_texto(ruta, con_ocr)
        elif ext in EXT_IMAGEN_OCR:
            texto, metodo = (ocr_imagen(open(ruta, "rb").read()), "ocr") if con_ocr else ("", "")
        elif ext in ("xlsx", "xls"):
            texto = "\n".join(" | ".join("" if v is None else str(v) for v in f) for f in _excel_filas(ruta, ext))
            metodo = "excel"
        elif ext in ("txt", "csv"):
            texto, metodo = _leer_texto_plano(ruta), "texto"
        elif ext == "eml":
            texto, metodo = _eml_texto(ruta), "correo"
        else:
            texto, metodo = "", ""
    except Exception:
        return "", ""
    texto = re.sub(r"[ \t]+\n", "\n", (texto or "").replace("\x00", "")).strip()[:MAX_TEXTO]
    return texto, (metodo if texto else "")


# --------------------------------------------------------------------------
# Vista dentro del CRM
# --------------------------------------------------------------------------
def tipo_vista(ext):
    ext = (ext or "").lower()
    if ext == "pdf":
        return "pdf"
    if ext in ("jpg", "jpeg", "png", "webp", "gif", "bmp"):
        return "imagen"
    if ext in ("docx", "odt", "doc", "rtf"):
        return "word"
    if ext in ("xlsx", "xls"):
        return "excel"
    if ext in ("txt", "csv", "eml"):
        return "texto"
    return "otro"


def word_html(ruta, ext):
    """HTML seguro (todo escapado) de un Word para verlo en el navegador. None si no se puede."""
    try:
        if ext in ("doc", "rtf"):
            ruta = _convertir_con_libreoffice(ruta)
            if not ruta:
                return None
        elif ext == "odt":
            return "".join(f"<p>{html.escape(p)}</p>" for p in _odt_texto(ruta).split("\n") if p.strip())
        partes = []
        for b in _docx_bloques(ruta):
            if b[0] == "p":
                estilo, texto = b[1].lower(), html.escape(b[2])
                if not texto.strip():
                    partes.append('<p class="mb-2">&nbsp;</p>')
                elif "title" in estilo or "título" in estilo or "heading" in estilo:
                    partes.append(f'<p class="fw-bold fs-5 mb-2">{texto}</p>')
                else:
                    partes.append(f'<p class="mb-2">{texto}</p>')
            else:
                filas = "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in f) + "</tr>" for f in b[1])
                partes.append(f'<div class="table-responsive"><table class="table table-bordered table-sm">{filas}</table></div>')
        return "".join(partes)
    except Exception:
        return None


def excel_filas(ruta, ext, limite=300):
    try:
        return [["" if v is None else v for v in f] for f in _excel_filas(ruta, ext, limite)]
    except Exception:
        return None
