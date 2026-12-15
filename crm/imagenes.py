"""Fotos tomadas con el celular: endereza, reduce el tamaño, mejora la lectura de documentos y une varias
fotos en un solo PDF (por ejemplo, las páginas de una cédula, un pagaré o un estado de cuenta)."""
import io

LADO_MAXIMO = 2200  # píxeles: suficiente para leer un documento, liviano para subir con datos móviles
CALIDAD = 82
EXT_IMAGEN = ("jpg", "jpeg", "png", "webp", "heic", "heif")


def _soporte_heic():
    """Fotos HEIC del iPhone: se convierten a JPG para que se vean en Windows, Android y cualquier navegador."""
    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except ImportError:  # sin la librería, el HEIC se guarda tal cual
        pass


def _abrir(datos):
    from PIL import Image, ImageOps

    _soporte_heic()
    img = Image.open(io.BytesIO(datos))
    img = ImageOps.exif_transpose(img)  # la foto queda derecha aunque el celular estuviera girado
    if img.mode not in ("RGB", "L"):
        fondo = Image.new("RGB", img.size, "white")
        fondo.paste(img, mask=img.convert("RGBA").split()[-1])
        img = fondo
    img.thumbnail((LADO_MAXIMO, LADO_MAXIMO))
    return img


def modo_documento(img):
    """Escala de grises con contraste reforzado: el texto se lee mejor y el archivo pesa menos."""
    from PIL import ImageOps

    return ImageOps.autocontrast(ImageOps.grayscale(img), cutoff=1)


def optimizar(datos, documento=False):
    """Devuelve (bytes JPEG, ext) o None si no es una imagen legible."""
    try:
        img = _abrir(datos)
    except Exception:
        return None
    if documento:
        img = modo_documento(img)
    salida = io.BytesIO()
    img.save(salida, "JPEG", quality=CALIDAD, optimize=True)
    return salida.getvalue()


def unir_en_pdf(lista_datos, documento=False):
    """Une varias fotos en un PDF (una página por foto). Devuelve bytes o None si ninguna es imagen."""
    paginas = []
    for datos in lista_datos:
        try:
            img = _abrir(datos)
        except Exception:
            continue
        paginas.append((modo_documento(img) if documento else img).convert("RGB"))
    if not paginas:
        return None
    salida = io.BytesIO()
    paginas[0].save(salida, "PDF", save_all=True, append_images=paginas[1:], resolution=150)
    return salida.getvalue()


# --------------------------------------------------------------------------
# Firma física: ¿foto o escaneo? ¿original o copia?
# --------------------------------------------------------------------------
SOPORTES = {"original": "Original", "copia": "Copia simple", "copia_certificada": "Copia certificada / notarizada",
            "no_sabe": "No sé"}
CAPTURAS = {"foto": "Foto con celular o cámara", "escaneo": "Escaneo", "digital": "Archivo digital",
            "desconocida": "Sin datos de origen"}
_ESCANERES = ("scan", "escan", "epson", "canon", "brother", "fujitsu", "kodak", "xerox", "ricoh", "kyocera",
              "lexmark", "sharp", "konica", "naps2", "camscanner", "adobe scan", "genius scan", "twain", "wia",
              "hp smart", "image capture", "officelens", "office lens")
_CELULARES = ("apple", "samsung", "xiaomi", "huawei", "motorola", "oppo", "vivo", "realme", "honor", "google",
              "oneplus", "nokia", "tecno", "infinix", "zte", "lg", "sony")


def _texto(v):
    if isinstance(v, bytes):
        v = v.decode("latin-1", "ignore")
    return str(v or "").strip("\x00 ").strip()


def _origen_por_exif(img):
    """Lee los datos internos (EXIF) que dejan la cámara del celular o el escáner."""
    try:
        exif = img.getexif()
    except Exception:
        exif = {}
    marca, modelo, programa = _texto(exif.get(271)), _texto(exif.get(272)), _texto(exif.get(305))
    fecha = _texto(exif.get(306))
    try:
        sub = exif.get_ifd(0x8769)
        fecha = _texto(sub.get(36867)) or fecha  # fecha y hora en que se tomó
    except Exception:
        sub = {}
    equipo = " ".join(x for x in (marca, modelo) if x)
    texto = f"{marca} {modelo} {programa}".lower()
    if any(e in texto for e in _ESCANERES):
        return "escaneo", equipo or programa, fecha
    if sub and (sub.get(33437) or sub.get(33434) or sub.get(37386)):  # apertura, exposición, distancia focal
        return "foto", equipo, fecha
    if any(c in texto for c in _CELULARES) and modelo:
        return "foto", equipo, fecha
    dpi = img.info.get("dpi")
    if dpi and round(float(dpi[0])) in (150, 200, 240, 300, 400, 600, 1200) and not equipo:
        return "escaneo", f"{round(float(dpi[0]))} ppp", fecha
    return "desconocida", equipo or programa, fecha


def _tinta(img):
    """Busca trazos de tinta de color (azul, sobre todo). Una firma original suele tener tinta azul; una
    fotocopia o una impresión en blanco y negro no. Es un indicio, no una prueba."""
    from PIL import Image

    muestra = img.convert("RGB")
    muestra.thumbnail((600, 600))
    hsv = muestra.convert("HSV")
    if hasattr(hsv, "get_flattened_data"):
        datos = list(hsv.get_flattened_data())
    else:
        datos = list(hsv.getdata())
    oscuros = azules = color = 0
    saturacion_total = 0
    for h, s, v in datos:
        saturacion_total += s
        if v < 190:  # no es papel blanco: texto, firma, sellos, sombras
            oscuros += 1
            if s > 80 and v > 25:
                color += 1
                if 135 <= h <= 190:  # azul (en escala 0-255)
                    azules += 1
    n = len(datos) or 1
    del Image
    return {"oscuros": oscuros, "azul": azules, "color": color,
            "saturacion_media": round(saturacion_total / n / 255, 3)}


def analizar(datos, soporte=None):
    """Analiza una imagen con firma física. Devuelve dict con captura, equipo, fecha, tinta y conclusión."""
    from PIL import Image

    _soporte_heic()
    try:
        img = Image.open(io.BytesIO(datos))
        captura, equipo, fecha = _origen_por_exif(img)
        tinta = _tinta(img)
    except Exception:
        return None
    oscuros = max(tinta["oscuros"], 1)
    proporcion_azul = tinta["azul"] / oscuros
    proporcion_color = tinta["color"] / oscuros
    if tinta["saturacion_media"] < 0.02 and proporcion_color < 0.01:
        indicio, nivel = "Imagen sin color: puede ser fotocopia, impresión o escaneo en blanco y negro.", "copia"
    elif proporcion_azul >= 0.03 or (tinta["azul"] >= 40 and proporcion_azul >= 0.01):
        indicio, nivel = "Se detectan trazos de tinta azul: indicio de firma original.", "original"
    elif proporcion_color >= 0.05:
        indicio, nivel = "Se detecta tinta de color (no azul): revise si es original.", "revisar"
    else:
        indicio, nivel = "Tinta negra o gris sin color: puede ser fotocopia o firma con esfero negro.", "copia"
    alerta = None
    if soporte == "original" and nivel == "copia":
        alerta = "Se declaró ORIGINAL, pero la imagen no muestra tinta de color: verifique que no sea una copia."
    elif soporte == "copia" and nivel == "original":
        alerta = "Se declaró COPIA, pero se detecta tinta azul: podría ser el original."
    return {"captura": captura, "equipo": equipo, "fecha_toma": fecha, "indicio": indicio, "nivel": nivel,
            "tinta_azul": round(proporcion_azul * 100, 1), "tinta_color": round(proporcion_color * 100, 1),
            "soporte": soporte, "alerta": alerta}


def analizar_pdf(datos):
    """En un PDF solo se puede saber con qué programa o equipo se generó (escáner o archivo digital)."""
    import re

    productor = " ".join(dict.fromkeys(_texto(m) for m in re.findall(rb"/(?:Producer|Creator)\s*\(([^)]{0,200})\)",
                                                                       datos[:30 * 1024 * 1024])))
    texto = productor.lower()
    if any(e in texto for e in _ESCANERES):
        captura = "escaneo"
    elif productor:
        captura = "digital"
    else:
        captura = "desconocida"
    return {"captura": captura, "equipo": productor[:120], "fecha_toma": "", "indicio": None, "nivel": None}


def combinar(analisis, soporte=None):
    """Une el análisis de varias fotos (páginas de un mismo documento)."""
    validos = [a for a in analisis if a]
    if not validos:
        return None
    res = dict(validos[0])
    niveles = [a["nivel"] for a in validos]
    mejor = next((a for a in validos if a["nivel"] == "original"), None) or \
        next((a for a in validos if a["nivel"] == "revisar"), None) or validos[0]
    res.update(indicio=mejor["indicio"], nivel=mejor["nivel"], tinta_azul=max(a["tinta_azul"] for a in validos),
               tinta_color=max(a["tinta_color"] for a in validos), paginas=len(validos), soporte=soporte, alerta=None)
    if soporte == "original" and all(n == "copia" for n in niveles):
        res["alerta"] = "Se declaró ORIGINAL, pero ninguna página muestra tinta de color: verifique que no sea una copia."
    elif soporte == "copia" and "original" in niveles:
        res["alerta"] = "Se declaró COPIA, pero se detecta tinta azul: podría ser el original."
    return res
