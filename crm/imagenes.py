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
