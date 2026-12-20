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
    j = c.get("/demandas/sugerencia?pagare=no&cuantia=800").get_json()
    assert j["procedimiento"] == "monitorio"


def test_generar_con_garante_nuevo_y_medida(app):
    c = app.test_client()
    login(c, "admin")
    c.post("/admin/institucion", data={"institucion": "Cooperativa Demo", "procurador_titulo": "Ab.",
                                        "procurador_nombre": "Procurador Uno", "procurador_matricula": "17-0000-001"})
    _cartera(c)
    op1, s1 = _op(app, "D1")
    r = c.post(f"/demandas/operacion/{op1}", data={
        "procedimiento": "ejecutivo", "tiene_pagare": "si", "garantia": "garantes", "medida": "prohibicion",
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
