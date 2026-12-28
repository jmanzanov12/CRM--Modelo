"""Historial del socio por día, mes o periodo; gestiones automáticas identificadas; informe SEPS por fechas."""
from datetime import date, datetime
from io import BytesIO

import pytest
from docx import Document
from openpyxl import load_workbook

from crm import historial
from crm.models import Acuerdo, Gestion, Pago, db
from tests.test_alivios import _cartera, _ids
from tests.test_crm import app, login  # noqa: F401 (fixture)

AUTO = Gestion.FRASE_AUTOMATICA + " Estimado socio"


def _preparar(c, app):
    login(c, "admin")
    _cartera(c)
    op, socio = _ids(app)["OP1"]
    with app.app_context():
        def g(f, tipo, origen="web", obs="No contesta", contacto=None):
            db.session.add(Gestion(socio_id=socio, operacion_id=op, usuario_id=1, tipo=tipo, resultado="x", origen=origen,
                                   observacion=obs, fecha=f, fecha_contacto=contacto or f))
        g(datetime(2026, 10, 30, 9, 15), "Llamada de octubre")
        g(datetime(2026, 11, 10, 9, 42), "Llamada de noviembre")
        g(datetime(2026, 11, 10, 15, 7), "Correo automático", "automatico", AUTO)
        g(datetime(2026, 11, 30, 23, 50), "WhatsApp automático", "automatico", AUTO)
        g(datetime(2026, 12, 1, 8, 0), "Visita de diciembre")
        g(datetime(2026, 12, 2, 10, 0), "Aviso enviado a mano", "automatico", "Aviso enviado por el asesor")
        for f in (date(2026, 11, 5), date(2026, 12, 5)):
            db.session.add(Pago(operacion_id=op, socio_id=socio, fecha=f, monto=10, origen="manual", usuario_id=1))
            db.session.add(Acuerdo(operacion_id=op, socio_id=socio, usuario_id=1, fecha=f, monto_total=100 + f.month))
        db.session.commit()
    return op, socio


def _hoja(respuesta, nombre=None):
    assert respuesta.status_code == 200, respuesta.status
    wb = load_workbook(BytesIO(respuesta.data))
    ws = wb[nombre] if nombre else wb.active
    return [dict(zip([x.value for x in ws[1]], f)) for f in ws.iter_rows(min_row=2, values_only=True)]


def test_leer_periodo():
    assert historial.leer_periodo({"periodo": "mes", "mes": "2028-02"}) == (date(2028, 2, 1), date(2028, 2, 29))
    assert historial.leer_periodo({"periodo": "dia", "dia": "2026-11-10"}) == (date(2026, 11, 10),) * 2
    assert historial.leer_periodo({"periodo": "todo", "desde": "2026-01-01"}) == (None, None)
    assert historial.leer_periodo({}) == (None, None)
    for malo in ({"periodo": "mes", "mes": "2026-13"}, {"periodo": "mes"}, {"periodo": "dia"}, {"desde": "ayer"},
                 {"periodo": "rango", "desde": "2026-11-01"}, {"desde": "2026-12-01", "hasta": "2026-11-01"}):
        with pytest.raises(ValueError):
            historial.leer_periodo(malo)
    assert historial.nombre_periodo(date(2026, 11, 1), date(2026, 11, 30)) == "Noviembre 2026"
    assert historial.nombre_periodo(date(2026, 11, 1), date(2026, 11, 29)) == "Del 01/11/2026 al 29/11/2026"


def test_ficha_agrupada_con_hora_y_etiqueta(app):
    c = app.test_client()
    _, socio = _preparar(c, app)
    html = c.get(f"/socio/{socio}").get_data(as_text=True)
    assert 'data-mes="2026-11"' in html and 'data-dia="2026-11-10"' in html and "Martes 10/11/2026" in html
    assert "10/11/2026 09:42" in html
    assert html.count('data-quien="automatica"') == 2  # el aviso enviado a mano cuenta como persona
    assert "4 de personas, 2 automáticas" in html
    assert "modalInformeSeps" in html and "Historial completo" in html
    assert c.get(f"/socio/{socio}/registrar").status_code == 200


def test_exporta_lo_que_se_ve(app):
    c = app.test_client()
    _, socio = _preparar(c, app)
    base = f"/socio/{socio}/exportar-ficha?formato=xlsx&sec=historial"

    def gestiones(filtro):
        return [f["Gestión"] for f in _hoja(c.get(base + filtro), "Historial de gestión")]

    assert gestiones("&periodo=mes&mes=2026-11") == ["WhatsApp automático", "Correo automático", "Llamada de noviembre",
                                                     "Pago $ 10.00"]
    assert gestiones("&desde=2026-11-10&hasta=2026-11-10") == ["Correo automático", "Llamada de noviembre"]
    assert gestiones("&periodo=mes&mes=2026-11&quien=automatica") == ["WhatsApp automático", "Correo automático"]
    assert gestiones("&quien=persona") == ["Aviso enviado a mano", "Visita de diciembre", "Llamada de noviembre",
                                           "Llamada de octubre"]
    assert len(gestiones("")) == 8
    assert c.get(f"/socio/{socio}/exportar-ficha?formato=pdf&sec=historial&periodo=mes&mes=2026-11").status_code == 200


def test_informe_seps_de_un_mes_y_completo(app):
    c = app.test_client()
    _, socio = _preparar(c, app)
    url = f"/socio/{socio}/informe-seps"
    r = c.get(url + "?periodo=mes&mes=2026-11&formato=xlsx")
    assert "2026-11-01_a_2026-11-30" in r.headers["Content-Disposition"]
    filas = _hoja(r, "Gestiones")
    assert [f["Tipo"] for f in filas] == ["Llamada de noviembre", "Correo automático", "WhatsApp automático"]
    assert [f["Realizada por"] for f in filas] == ["Persona", "Automática (CRM)", "Automática (CRM)"]
    assert [f["Monto"] for f in _hoja(r, "Acuerdos")] == [111]
    assert [f["Monto"] for f in _hoja(r, "Antecedentes acuerdos")] == [112]
    assert len(_hoja(r, "Pagos")) == len(_hoja(r, "Antecedentes pagos")) == 1

    def word(q):
        doc = Document(BytesIO(c.get(url + q).data))
        return "\n".join(p.text for p in doc.paragraphs) + "\n".join(
            x.text for t in doc.tables for f in t.rows for x in f.cells)

    texto = word("?periodo=mes&mes=2026-11")
    assert "Noviembre 2026 (del 01/11/2026 al 30/11/2026)" in texto and "Antecedentes" in texto
    assert "Llamada de noviembre" in texto and "Llamada de octubre" not in texto and "Automática (CRM)" in texto
    texto = word("?periodo=todo")
    assert "Llamada de octubre" in texto and "Visita de diciembre" in texto and "Antecedentes" not in texto
    assert [f["Tipo"] for f in _hoja(c.get(url + "?periodo=dia&dia=2026-10-30&formato=xlsx"), "Gestiones")] == ["Llamada de octubre"]
    # Con fechas incompletas no se emite un informe con otro periodo
    r = c.get(url + "?periodo=dia", follow_redirects=True)
    assert "No se generó el informe SEPS" in r.get_data(as_text=True)


def test_menu_gestiones_por_socio_y_quien(app):
    c = app.test_client()
    _, socio = _preparar(c, app)
    rango = "desde=2026-10-01&hasta=2026-12-31"
    with app.app_context():
        from crm.models import Socio
        cedula = db.session.get(Socio, socio).cedula
    total = lambda q: len(_hoja(c.get(f"/gestiones/exportar?{rango}&{q}")))  # noqa: E731
    assert total("q=juan+perez") == total(f"q={cedula}") == total("") == 6
    assert total("q=nadie") == total("q=%25") == 0
    assert total("quien=automatica") == 2 and total("quien=persona") == 4
    html = c.get(f"/gestiones?{rango}&q=perez&quien=automatica").get_data(as_text=True)
    assert "Correo automático" in html and "Visita de diciembre" not in html and "Mes anterior" in html


def test_mes_en_curso_abierto_y_anteriores_plegados(monkeypatch):
    class G:
        automatica = False

    def linea(*fechas):
        return [{"tipo": "gestion", "fecha": f, "quien": "persona", "obj": G} for f in sorted(fechas, reverse=True)]

    def estados(meses):
        return [(m["clave"], m["estado"]) for m in meses]

    monkeypatch.setattr(historial, "hoy", lambda: date(2026, 12, 28))
    dic = [datetime(2026, 12, d, 9) for d in range(1, 13)]
    nov = [datetime(2026, 11, d, 9) for d in range(1, 13)]
    octubre = [datetime(2026, 10, 5, 9)]
    assert estados(historial.agrupar(linea(*dic, *nov, *octubre))) == [
        ("2026-12", "abierto"), ("2026-11", "cerrado"), ("2026-10", "cerrado")]
    # A inicio de mes: completa hasta 10 con las últimas del mes anterior
    meses = historial.agrupar(linea(*dic[:3], *nov, *octubre))
    assert estados(meses) == [("2026-12", "abierto"), ("2026-11", "parcial"), ("2026-10", "cerrado")]
    assert meses[1]["visibles"] == 7
    # Sin gestiones este mes: se dice expresamente
    meses = historial.agrupar(linea(*nov))
    assert estados(meses) == [("2026-12", "abierto"), ("2026-11", "parcial")] and meses[0]["dias"] == []
    assert historial.agrupar([]) == []
    assert len(historial.del_mes(linea(*dic, *dic, *nov))) == 24 and len(historial.del_mes(linea(*nov, *octubre))) == 12
