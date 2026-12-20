"""Demandas: solo para vencidas o castigadas, sugerencia del procedimiento, garantes agregados y Word con los
datos que faltan resaltados en amarillo. Datos ficticios."""
from datetime import date
from io import BytesIO

from docx import Document as Docx
from docx.enum.text import WD_COLOR_INDEX

from crm.demandas import sugerir_procedimiento
from crm.models import Demanda, Documento, GaranteOperacion, Gestion, Operacion, db
from tests.test_crm import app, login, subir  # noqa: F401 (fixture)

ENC = ("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo capital", "Saldo total", "Días mora", "Estado",
       "Fecha vencimiento", "Garante", "Cédula garante", "Monto original")


def _cartera(c):
    r = subir(c, [("0401234567", "PEREZ JUAN", "D1", "Matriz", 2000, 2500, 400, "VENCIDA", "10/06/2025", "", "", 3000),
                  ("0402222222", "LOPEZ ANA", "D2", "Norte", 900, 950, 20, "VIGENTE", "10/06/2027", "GOMEZ LUIS", "0407654321", 1000),
                  ("0403333333", "RUIZ EVA", "D3", "Norte", 700, 800, 900, "VENCIDA", "10/01/2020", "", "", 1500)],
              tipo="judicial", encabezado=ENC)
    assert "Carga aplicada" in r.get_data(as_text=True)


def _op(app, numero):
    with app.app_context():
        o = Operacion.query.filter_by(numero=numero).one()
        return o.id, o.socio_id


def test_regla_del_procedimiento(app):
    with app.app_context():
        h = date(2026, 12, 20)
        assert sugerir_procedimiento(date(2023, 10, 10), True, 3000, 24100, h)[0] == "ejecutivo"
        assert sugerir_procedimiento(date(2021, 12, 20), True, 3000, 24100, h)[0] == "ordinario"  # 5 años justos
        assert sugerir_procedimiento(date(2021, 12, 21), True, 3000, 24100, h)[0] == "ejecutivo"
        assert sugerir_procedimiento(None, False, 3000, 24100, h)[0] == "monitorio"
        assert sugerir_procedimiento(None, False, 30000, 24100, h)[0] == "ordinario"
        # Documento que sustenta la demanda
        assert sugerir_procedimiento(date(2023, 10, 10), "escritura", 3000, 24100, h)[0] == "ejecutivo"
        assert sugerir_procedimiento(date(2023, 10, 10), "letra_cambio", 3000, 24100, h)[0] == "ejecutivo"
        assert sugerir_procedimiento(date(2023, 10, 10), "pagare_prescrito", 3000, 24100, h)[0] == "ordinario"
        assert sugerir_procedimiento(date(2023, 10, 10), "contrato", 3000, 24100, h)[0] == "monitorio"
        assert sugerir_procedimiento(date(2023, 10, 10), "otro", 30000, 24100, h)[0] == "ordinario"
        assert "2415" in sugerir_procedimiento(date(2015, 1, 1), "pagare", 3000, 24100, h)[1]  # aviso de 10 años


def test_boton_solo_en_vencidas_y_castigadas(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    op1, s1 = _op(app, "D1")
    op2, s2 = _op(app, "D2")
    assert "Generar demanda" in c.get(f"/socio/{s1}").get_data(as_text=True)
    assert "Generar demanda" not in c.get(f"/socio/{s2}").get_data(as_text=True)
    r = c.get(f"/demandas/operacion/{op2}", follow_redirects=True)
    assert "solo se genera para operaciones vencidas o castigadas" in r.get_data(as_text=True)
    # Pantalla Demandas: búsqueda por cédula y conteo de vencidos sin juicio
    html = c.get("/demandas/?cedula=0401234567").get_data(as_text=True)
    assert "PEREZ JUAN" in html and f"/demandas/operacion/{op1}" in html
    assert "Demandas" in c.get("/").get_data(as_text=True)
    # Un gestor no genera demandas
    login(c, "g1")
    assert c.get("/demandas/").status_code == 403


def test_sugerencia_en_pantalla(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    op1, _ = _op(app, "D1")
    op3, _ = _op(app, "D3")
    assert 'id="proc_ejecutivo" value="ejecutivo" required checked' in c.get(f"/demandas/operacion/{op1}").get_data(as_text=True)
    assert 'id="proc_ordinario" value="ordinario" required checked' in c.get(f"/demandas/operacion/{op3}").get_data(as_text=True)
    j = c.get("/demandas/sugerencia?documento=contrato&cuantia=800").get_json()
    assert j["procedimiento"] == "monitorio"
    assert c.get("/demandas/sugerencia?pagare=no&cuantia=800").get_json()["procedimiento"] == "monitorio"
    assert "Documento que sustenta la demanda" in c.get(f"/demandas/operacion/{op1}").get_data(as_text=True)


def test_documento_otro_exige_cual_y_sale_en_el_word(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    op1, _ = _op(app, "D1")
    base = {"procedimiento": "monitorio", "garantia": "ninguna", "medida": "ninguna", "documento": "otro",
            "documento_otro": "", "cuantia": "2500"}
    html = c.post(f"/demandas/operacion/{op1}", data=base, follow_redirects=True).get_data(as_text=True)
    assert "Escriba cuál es el documento" in html
    with app.app_context():
        assert Demanda.query.count() == 0
    c.post(f"/demandas/operacion/{op1}", data={**base, "documento_otro": "Acta de reconocimiento de deuda"})
    with app.app_context():
        d = Demanda.query.one()
        assert d.documento_base == "otro" and d.documento_otro == "Acta de reconocimiento de deuda"
    w = Docx(BytesIO(c.get(f"/documento/{d.documento_id}").data))
    texto = "\n".join(p.text for p in w.paragraphs)
    assert "Acta de reconocimiento de deuda" in texto and "pagaré a la orden" not in texto.lower()


def test_generar_con_garante_nuevo_y_medida(app):
    c = app.test_client()
    login(c, "admin")
    c.post("/admin/institucion", data={"institucion": "Cooperativa Demo", "procurador_titulo": "Ab.",
                                        "procurador_nombre": "Procurador Uno", "procurador_matricula": "17-0000-001"})
    _cartera(c)
    op1, s1 = _op(app, "D1")
    r = c.post(f"/demandas/operacion/{op1}", data={
        "procedimiento": "ejecutivo", "documento": "pagare", "garantia": "garantes", "medida": "prohibicion",
        "medida_detalle": "", "medida_oficio": "Quito", "nuevo_nombre": ["torres mario", ""], "nuevo_cedula": ["0405555555", ""],
        "nuevo_calidad": ["garante", "garante"], "nuevo_email": ["mario@ejemplo.com", ""], "nuevo_direccion": ["", ""],
        "unidad_judicial": "Unidad Judicial Civil de Prueba", "citacion": "electronica", "email_citacion": "juan@ejemplo.com",
        "monto": "3000", "capital": "2000", "cuantia": "2500", "fecha_mora": "2023-10-10"}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Demanda generada" in html and "Descargar Word" in html
    with app.app_context():
        d = Demanda.query.one()
        assert (d.procedimiento, d.garantia, d.medida, d.demandados) == ("ejecutivo", "garantes", "prohibicion", 2)
        assert d.campos_pendientes > 0
        g = GaranteOperacion.query.one()
        assert g.nombre == "TORRES MARIO" and g.operacion_id == op1
        assert Gestion.query.filter_by(operacion_id=op1, tipo="Demanda generada").count() == 1
        doc = db.session.get(Documento, d.documento_id)
        assert doc.tipo == "Demanda" and doc.socio_id == s1
    # El Word: garante como demandado, medida con el bien resaltado para completar
    w = Docx(BytesIO(c.get(f"/documento/{d.documento_id}").data))
    texto = "\n".join(p.text for p in w.paragraphs)
    assert "TORRES MARIO" in texto and "garante solidario" in texto and "PROHIBICIÓN DE ENAJENAR" in texto
    assert "Unidad Judicial Civil de Prueba".upper() in texto and "USD $3.000,00" in texto
    assert "EJECUTIVO" in texto and "mario@ejemplo.com" in texto
    amarillos = [r.text for p in w.paragraphs for r in p.runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW]
    assert any("ubicación, linderos" in t for t in amarillos)
    assert any("cuenta de ahorros" in t for t in amarillos)
    # El garante agregado se propone en la siguiente demanda
    assert "Agregado por" in c.get(f"/demandas/operacion/{op1}").get_data(as_text=True)
    # Exportación a Excel
    assert c.get("/demandas/exportar").status_code == 200


def test_hipoteca_no_suma_otra_medida(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    op3, _ = _op(app, "D3")
    c.post(f"/demandas/operacion/{op3}", data={"procedimiento": "ordinario", "garantia": "hipoteca", "medida": "embargo",
                                               "hipoteca_bien": "Casa en la parroquia Ejemplo"})
    with app.app_context():
        d = Demanda.query.one()
        assert d.medida == "ninguna" and d.garantia == "hipoteca"
    w = Docx(BytesIO(c.get(f"/documento/{d.documento_id}").data))
    texto = "\n".join(p.text for p in w.paragraphs)
    assert "Modelo provisional" in texto and "ORDINARIO" in texto and "Casa en la parroquia Ejemplo" in texto
    assert "MEDIDA CAUTELAR" not in texto


# --------------------------------------------------------------------------
# Demandas masivas con Excel de ida y vuelta
# --------------------------------------------------------------------------
def _xlsx(filas):
    from openpyxl import Workbook

    wb = Workbook()
    for f in filas:
        wb.active.append(list(f))
    b = BytesIO()
    wb.save(b)
    b.seek(0)
    return b


def _token(html):
    import re

    return re.search(r"/demandas/masivas/generar/([\w\-]+)", html).group(1)


def test_candidatos_lote_y_semaforo(app):
    import zipfile

    from openpyxl import load_workbook

    from crm.models import LoteDemanda

    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    # 1. Candidatos: solo vencidas sin juicio, con el procedimiento sugerido
    wb = load_workbook(BytesIO(c.get("/demandas/masivas/candidatos").data))
    filas = list(wb.active.iter_rows(values_only=True))
    ops = [f[2] for f in filas[1:]]
    assert ops == ["D3", "D1"] or sorted(ops) == ["D1", "D3"]
    sug = {f[2]: f[10] for f in filas[1:]}
    assert sug == {"D1": "ejecutivo", "D3": "ordinario"}
    # 2. Lote ejecutivo: D1 (lista con datos del Excel), D2 (vigente: fuera), D3 (aviso de la regla), una cédula inexistente
    excel = _xlsx([("Cédula", "Operación", "Cuenta de ahorros", "Tasa de interés", "Saldo total", "Notaría"),
                   ("0401234567", "D1", "400000000001", "24,63%", "9999", "Notaría Primera"),
                   ("0402222222", "", "", "", "", ""),
                   ("", "D3", "", "", "", ""),
                   ("0499999999", "", "", "", "", "")])
    r = c.post("/demandas/masivas/revisar", data={"procedimiento": "ejecutivo", "modelo": "predeterminado",
                                                  "excel": (excel, "lote.xlsx")}, content_type="multipart/form-data")
    html = r.get_data(as_text=True)
    assert "Quedan fuera" in html and "No está en el CRM" in html and "solo vencidas o castigadas" in html
    assert "La regla sugiere ordinario" in html  # D3 lleva más de 5 años
    assert "se usa el del CRM" in html  # el saldo del Excel difiere: manda el CRM
    assert "notaria" in html  # columna extra reconocida como campo
    r = c.post(f"/demandas/masivas/generar/{_token(html)}", follow_redirects=True)
    assert "Lote 1 generado: 2 demandas" in r.get_data(as_text=True)
    with app.app_context():
        lote = LoteDemanda.query.one()
        assert (lote.generadas, lote.excluidas, lote.procedimiento) == (2, 2, "ejecutivo")
        assert Demanda.query.filter_by(lote_id=lote.id).count() == 2
        d1 = Demanda.query.join(Operacion).filter(Operacion.numero == "D1").one()
        assert float(d1.cuantia) == 2500  # saldo del CRM, no el del Excel
    z = zipfile.ZipFile(BytesIO(c.get("/demandas/masivas/lote/1/zip").data))
    nombres = z.namelist()
    assert "resumen_lote_1.xlsx" in nombres and len(nombres) == 3
    w = Docx(BytesIO(z.read(next(n for n in nombres if "PEREZ JUAN" in n))))
    texto = "\n".join(p.text for p in w.paragraphs)
    assert "400000000001" in texto and "24,63%" in texto and "EJECUTIVO" in texto and "MEDIDA CAUTELAR" not in texto
    # Un segundo lote con los mismos casos: ya tienen demanda, quedan fuera
    r = c.post("/demandas/masivas/revisar", data={"procedimiento": "ejecutivo", "modelo": "predeterminado",
                                                  "excel": (_xlsx([("Operación",), ("D1",)]), "l.xlsx")},
               content_type="multipart/form-data")
    assert "Ya tiene una demanda generada" in r.get_data(as_text=True)


def test_lote_ordinario_con_modelo_word_propio(app):
    import zipfile

    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    modelo = Docx()
    modelo.add_paragraph("DEMANDA ORDINARIA contra {{nombre}}, C.C. {{cedula}}, por {{cuantia}} ({{cuantia_letras}}).")
    modelo.add_paragraph("Notaría: {{notaria}}. Dato raro: {{campo_inventado}}.")
    b = BytesIO()
    modelo.save(b)
    b.seek(0)
    r = c.post("/demandas/masivas/revisar", data={
        "procedimiento": "ordinario", "base": "contrato", "modelo": "nuevo", "modelo_nombre": "Ordinario por contrato",
        "modelo_word": (b, "ordinario.docx"), "excel": (_xlsx([("Operación", "Notaría"), ("D3", "Notaría Tercera")]), "l.xlsx")},
        content_type="multipart/form-data")
    html = r.get_data(as_text=True)
    assert "campo_inventado" in html and "Ordinario por contrato" in html
    r = c.post(f"/demandas/masivas/generar/{_token(html)}", follow_redirects=True)
    assert "1 demandas" in r.get_data(as_text=True)
    z = zipfile.ZipFile(BytesIO(c.get("/demandas/masivas/lote/1/zip").data))
    w = Docx(BytesIO(z.read(next(n for n in z.namelist() if n.endswith(".docx")))))
    texto = "\n".join(p.text for p in w.paragraphs)
    assert "RUIZ EVA" in texto and "Notaría Tercera" in texto and "[COMPLETAR: campo inventado]" in texto
    assert "OCHOCIENTOS" in texto
    # El modelo queda guardado para el siguiente lote
    assert "Ordinario por contrato" in c.get("/demandas/").get_data(as_text=True)


def test_numeros_de_juicio_por_excel(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    op1, _ = _op(app, "D1")
    c.post(f"/demandas/operacion/{op1}", data={"procedimiento": "ejecutivo", "garantia": "ninguna", "medida": "ninguna"})
    r = c.post("/demandas/masivas/juicios", data={"excel": (_xlsx([("Cédula", "Número de juicio", "Unidad judicial"),
                                                                    ("0401234567", "17230-2026-00001", "Unidad Civil Demo"),
                                                                    ("0499999999", "17230-2026-00002", "")]), "j.xlsx")},
               content_type="multipart/form-data", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Números de juicio asociados: 1" in html and "No está en el CRM" in html
    with app.app_context():
        o = db.session.get(Operacion, op1)
        assert o.numero_juicio == "17230-2026-00001" and o.tipo_proceso == "ejecutivo" and o.juzgado == "Unidad Civil Demo"
        assert Demanda.query.one().estado == "presentada"
