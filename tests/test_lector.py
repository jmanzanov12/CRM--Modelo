"""Leer Word, PDF e imágenes dentro del CRM y buscarlos por lo que dicen."""
from io import BytesIO

import pytest
from docx import Document as Docx
from PIL import Image, ImageDraw, ImageFont

from crm.lector import extraer_texto, ocr_disponible
from crm.models import Documento, Operacion
from tests.test_crm import app, login, subir  # noqa: F401 (fixture)


def _docx():
    d = Docx()
    d.add_heading("Acta transaccional", 1)
    d.add_paragraph("El socio reconoce la deuda del pagaré número 4455.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Cuota", "Valor"
    t.cell(1, 0).text, t.cell(1, 1).text = "1", "150,00"
    b = BytesIO()
    d.save(b)
    return b.getvalue()


def _pdf_con_texto():
    """PDF mínimo con texto (sin librerías extra)."""
    contenido = b"BT /F1 18 Tf 72 720 Td (Citacion al demandado juicio 17230) Tj ET"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(contenido) + contenido + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    salida, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(salida))
        salida += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(salida)
    salida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    salida += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return salida


def _foto_con_texto():
    img = Image.new("RGB", (1400, 300), "white")
    try:
        fuente = ImageFont.truetype("DejaVuSans.ttf", 64)
    except OSError:
        fuente = ImageFont.load_default(size=64)
    ImageDraw.Draw(img).text((40, 100), "PAGARE A LA ORDEN 9876", fill="black", font=fuente)
    b = BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def test_extraer_texto_word_y_pdf(tmp_path):
    w = tmp_path / "acta.docx"
    w.write_bytes(_docx())
    texto, metodo = extraer_texto(str(w), "docx")
    assert metodo == "word" and "pagaré número 4455" in texto and "1 | 150,00" in texto
    p = tmp_path / "citacion.pdf"
    p.write_bytes(_pdf_con_texto())
    texto, metodo = extraer_texto(str(p), "pdf")
    assert metodo == "pdf" and "juicio 17230" in texto
    assert extraer_texto(str(tmp_path / "no_existe.docx"), "docx") == ("", "")


@pytest.mark.skipif(not ocr_disponible(), reason="Tesseract no instalado")
def test_ocr_de_foto(tmp_path):
    f = tmp_path / "foto.png"
    f.write_bytes(_foto_con_texto())
    texto, metodo = extraer_texto(str(f), "png")
    assert metodo == "ocr" and "9876" in texto and "PAGARE" in texto.upper()
    # PDF escaneado (la página es una foto)
    Image.open(BytesIO(_foto_con_texto())).save(tmp_path / "escaneo.pdf")
    texto, metodo = extraer_texto(str(tmp_path / "escaneo.pdf"), "pdf")
    assert metodo == "ocr" and "9876" in texto


def test_ver_y_buscar_documentos_en_el_crm(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1500, 40)])
    with app.app_context():
        op = Operacion.query.one()
        op_id, socio_id = op.id, op.socio_id
    for nombre, datos in [("acta.docx", _docx()), ("citacion.pdf", _pdf_con_texto())] + \
            ([("pagare.png", _foto_con_texto())] if ocr_disponible() else []):
        r = c.post("/documento/nuevo", data={"socio_id": socio_id, "operacion_id": op_id, "tipo": "Prueba",
                                             "archivo": (BytesIO(datos), nombre)},
                   content_type="multipart/form-data", follow_redirects=True)
        assert r.status_code == 200
    with app.app_context():
        docs = {d.nombre_original: d for d in Documento.query}
        assert docs["acta.docx"].texto_metodo == "word" and docs["citacion.pdf"].texto_metodo == "pdf"
        ids = {k: v.id for k, v in docs.items()}
    # Visor: Word se ve como página dentro del CRM, con su texto al lado
    html = c.get(f"/documento/{ids['acta.docx']}/leer").get_data(as_text=True)
    assert "hoja-word" in html and "pagaré número 4455" in html and "<td>150,00</td>" in html
    html = c.get(f"/documento/{ids['citacion.pdf']}/leer").get_data(as_text=True)
    assert "<iframe" in html and "juicio 17230" in html
    # Búsqueda por lo que dice el documento
    html = c.get("/documentos-cargados?contenido=pagaré 4455").get_data(as_text=True)
    assert "acta.docx" in html and "citacion.pdf" not in html
    html = c.get("/documentos-cargados?contenido=17230").get_data(as_text=True)
    assert "citacion.pdf" in html and "acta.docx" not in html
    if ocr_disponible():
        assert "pagare.jpg" in c.get("/documentos-cargados?contenido=9876").get_data(as_text=True)
    # Otro usuario sin esa cartera no puede leerlo
    login(c, "g2")
    assert c.get(f"/documento/{ids['acta.docx']}/leer").status_code in (403, 404)
