"""Exportar la ficha del socio a Excel o PDF eligiendo qué secciones salen."""
from io import BytesIO

from openpyxl import load_workbook
from pypdf import PdfReader

from crm.exportar_ficha import CLAVES
from tests.test_alivios import _cartera, _ids, _registrar
from tests.test_crm import app, login  # noqa: F401 (fixture)


def _preparar(c, app):
    login(c, "admin")
    _cartera(c)
    op1, socio = _ids(app)["OP1"]
    c.post("/gestion/nueva", data={"operacion_id": op1, "categoria": "prejudicial", "interlocutor": "titular",
                                   "tipo": "Llamada telefónica", "resultado": "Promesa de pago",
                                   "observacion": "Dice que paga el viernes"})
    c.post("/acuerdo/nuevo", data={"operacion_id": op1, "tipo": "acuerdo", "monto_total": "1000",
                                   "cuota_inicial": "200", "numero_cuotas": "4", "frecuencia_dias": "30"})
    c.post("/pago/nuevo", data={"operacion_id": op1, "monto": "200"})
    _registrar(c, [op1], socio)
    return socio


def test_ficha_ofrece_exportar_con_casillas(app):
    c = app.test_client()
    socio = _preparar(c, app)
    html = c.get(f"/socio/{socio}").get_data(as_text=True)
    assert "Exportar ficha" in html and 'id="modalExportarFicha"' in html
    for clave in CLAVES:
        assert f'value="{clave}"' in html, clave


def test_excel_solo_con_lo_elegido(app):
    c = app.test_client()
    socio = _preparar(c, app)
    r = c.get(f"/socio/{socio}/exportar-ficha?formato=xlsx&sec=resumen&sec=historial&sec=alivios")
    assert r.status_code == 200 and r.mimetype.endswith("spreadsheetml.sheet")
    wb = load_workbook(BytesIO(r.data))
    assert wb.sheetnames == ["Ficha", "Resumen de la deuda", "Alivios financieros", "Historial de gestión"]
    resumen = {f[0]: f[1] for f in wb["Resumen de la deuda"].iter_rows(min_row=2, values_only=True)}
    assert resumen["Saldo total de la obligación"] == 2400 and "Acuerdo" in resumen["Acuerdo vigente"]
    assert "SIN SUSTENTO" in resumen["Alivio financiero"]
    historial = [f for f in wb["Historial de gestión"].iter_rows(min_row=2, values_only=True)]
    assert any("Dice que paga el viernes" in (f[6] or "") for f in historial)
    assert any(f[1] == "Pago" for f in historial)


def test_todas_las_secciones_excel_y_pdf(app):
    c = app.test_client()
    socio = _preparar(c, app)
    todas = "&".join(f"sec={k}" for k in CLAVES)
    r = c.get(f"/socio/{socio}/exportar-ficha?formato=xlsx&{todas}")
    assert r.status_code == 200 and len(load_workbook(BytesIO(r.data)).sheetnames) > len(CLAVES)
    r = c.get(f"/socio/{socio}/exportar-ficha?formato=pdf&{todas}")
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    texto = "".join(p.extract_text() for p in PdfReader(BytesIO(r.data)).pages)
    for t in ("ManzCore 360", "PEREZ JUAN", "Resumen de la deuda", "Historial de gesti", "Alivios financieros",
              "Dice que paga el viernes", "Gastos judiciales"):
        assert t in texto, t
    # Sin secciones elegidas sale lo principal; con rango de fechas no falla
    assert c.get(f"/socio/{socio}/exportar-ficha?formato=pdf&desde=2020-01-01&hasta=2020-01-31").status_code == 200
    # Queda en la bitácora
    assert "Exportación a PDF" in c.get("/admin/bitacora").get_data(as_text=True)


def test_quien_no_ve_al_socio_no_exporta(app):
    c = app.test_client()
    socio = _preparar(c, app)
    login(c, "g2")  # gestor de otra agencia
    assert c.get(f"/socio/{socio}/exportar-ficha?formato=pdf").status_code == 403
