"""Control de reasignaciones: causal obligatoria, registro que no se borra, recuperado en 30 días y rotación."""
from datetime import timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook

from crm.models import HistorialAsignacion, HistorialProtegido, Operacion, User, db
from crm.utils import ahora
from tests.test_crm import app, login, subir  # noqa: F401  (app es fixture)

FILAS = [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 5000, 40), ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 10)]


def _ids(app):
    with app.app_context():
        op = Operacion.query.filter_by(numero="OP1").one()
        g2 = User.query.filter_by(usuario="g2").one().id
        return op.id, op.socio_id, g2


def test_causal_obligatoria_y_registro(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, FILAS)
    op_id, socio_id, g2 = _ids(app)
    # Sin causal o con «Otra» sin detalle: no se reasigna
    r = c.post(f"/operacion/{op_id}/reasignar", data={"usuario_id": g2}, follow_redirects=True)
    assert "causal de la reasignación" in r.get_data(as_text=True)
    r = c.post(f"/operacion/{op_id}/reasignar", data={"usuario_id": g2, "causal": "Otra (detallar)"}, follow_redirects=True)
    assert "escriba el detalle" in r.get_data(as_text=True)
    r = c.post(f"/operacion/{op_id}/reasignar", data={"usuario_id": g2, "causal": "Inventada"}, follow_redirects=True)
    assert "no está en la lista" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Operacion, op_id).asignado_a.usuario == "g1"
    c.post(f"/operacion/{op_id}/reasignar", data={"usuario_id": g2, "causal": "Renuncia del abogado o usuario",
                                                  "motivo": "Renunció el 19-12"})
    with app.app_context():
        h = HistorialAsignacion.query.filter_by(operacion_id=op_id).order_by(HistorialAsignacion.id.desc()).first()
        assert h.causal == "Renuncia del abogado o usuario" and h.motivo == "Renunció el 19-12"
        assert h.forma == "manual" and float(h.saldo) == 5000 and h.realizado_por.usuario == "admin"
        assert h.anterior.usuario == "g1" and h.nuevo.usuario == "g2" and h.es_reasignacion
        inicial = HistorialAsignacion.query.filter_by(operacion_id=op_id).order_by(HistorialAsignacion.id).first()
        assert inicial.causal == "Asignación inicial" and inicial.forma == "carga" and not inicial.es_reasignacion
        # El registro no se borra nunca
        db.session.delete(h)
        with pytest.raises(HistorialProtegido):
            db.session.flush()
        db.session.rollback()
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Renuncia del abogado o usuario" in html and "Reasignación individual" in html and "Causal…" in html


def test_reasignacion_en_lote_pide_causal(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, FILAS)
    op_id, _, g2 = _ids(app)
    r = c.post("/cartera/reasignar", data={"usuario_id": g2, "ids": [op_id]}, follow_redirects=True)
    assert "causal de la reasignación" in r.get_data(as_text=True)
    c.post("/cartera/reasignar", data={"usuario_id": g2, "ids": [op_id], "causal": "Redistribución de carga de trabajo"})
    with app.app_context():
        h = HistorialAsignacion.query.filter_by(operacion_id=op_id).order_by(HistorialAsignacion.id.desc()).first()
        assert h.causal == "Redistribución de carga de trabajo" and h.forma == "lote"


def test_recuperado_en_30_dias_y_despues(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, FILAS)
    op_id, _, g2 = _ids(app)
    c.post(f"/operacion/{op_id}/reasignar", data={"usuario_id": g2, "causal": "Terminación del contrato"})
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 3000, 10), FILAS[1]])  # bajó 2.000 al día siguiente
    with app.app_context():
        from werkzeug.datastructures import MultiDict

        from crm.reasignaciones import analizar, filtrar, resumir

        filas = analizar(filtrar(MultiDict()))
        assert len(filas) == 1
        f = filas[0]
        assert float(f["rec30"]) == 2000 and float(f["rec_despues"]) == 0 and f["semana"] and f["pct30"] == 40.0
        R = resumir(filas)
        assert R["total"]["n"] == 1 and R["causal"][0]["nombre"] == "Terminación del contrato"
        assert R["recibe"][0]["nombre"] == User.query.filter_by(usuario="g2").one().nombre
        # Si la reasignación fue hace 40 días, esa baja ya es gestión propia del nuevo (eficacia general)
        from crm.models import Carga

        h = HistorialAsignacion.query.filter_by(operacion_id=op_id, forma="manual").one()
        h.fecha = ahora() - timedelta(days=40)
        for x in HistorialAsignacion.query.filter(HistorialAsignacion.causal == "Asignación inicial"):
            x.fecha = ahora() - timedelta(days=50)
        Carga.query.order_by(Carga.id).first().fecha = ahora() - timedelta(days=50)
        db.session.commit()
        f = analizar(filtrar(MultiDict()))[0]
        assert float(f["rec30"]) == 0 and float(f["rec_despues"]) == 2000 and f["eficacia"] == 40.0 and not f["semana"]
        assert f["dias_con_nuevo"] >= 40
    html = c.get("/reasignaciones/").get_data(as_text=True)
    assert "Reasignaciones y rotación" in html and "Terminación del contrato" in html
    r = c.get("/reasignaciones/?exportar=1")
    wb = load_workbook(BytesIO(r.data))
    assert {"Reasignaciones", "Por causal", "Por quién reasignó", "Todas las asignaciones"} <= set(wb.sheetnames)
    ws = wb["Reasignaciones"]
    assert ws.cell(1, 10).value == "Causal" and ws.cell(2, 10).value == "Terminación del contrato"
    assert wb["Todas las asignaciones"].max_row >= 4  # 2 iniciales + reasignación
    # Solo administración y líder
    login(c, "g1")
    assert c.get("/reasignaciones/").status_code in (302, 403)


def test_desactivar_usuario_reasigna_con_causal(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, FILAS)
    with app.app_context():
        g1 = User.query.filter_by(usuario="g1").one()
        datos = {"usuario": g1.usuario, "nombre": g1.nombre, "rol": g1.rol, "agencia": g1.agencia or "",
                 "email": g1.email or "", "recibe_cartera": g1.recibe_cartera, "peso_asignacion": "1", "activo": "0",
                 "redistribuir": "1", "causal": "Terminación del contrato"}
        uid, op_id = g1.id, Operacion.query.filter_by(numero="OP1").one().id
    c.post(f"/admin/usuarios/{uid}", data=datos)
    with app.app_context():
        h = HistorialAsignacion.query.filter_by(operacion_id=op_id).order_by(HistorialAsignacion.id.desc()).first()
        assert h.causal == "Terminación del contrato" and h.forma == "redistribucion" and h.anterior_id == uid
