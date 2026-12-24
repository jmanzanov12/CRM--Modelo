"""Alivios financieros: diferimiento de cuotas por El Niño (Res. JPRFM-2026-051-F)."""
from datetime import timedelta
from io import BytesIO

from openpyxl import load_workbook

from crm.alivios import enviar_avisos, eventos
from crm.models import AlivioFinanciero, Documento, Gestion, Notificacion, Operacion, Socio, User, db
from crm.utils import hoy
from tests.test_crm import app, excel, login, subir  # noqa: F401 (fixture)


def _cartera(c):
    r = subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1500, 0),
                  ("0401234567", "PEREZ JUAN", "OP2", "Matriz", 900, 0),
                  ("0402222222", "LOPEZ ANA", "OP3", "Norte", 800, 10)])
    assert "Carga aplicada" in r.get_data(as_text=True)


def _ids(app):
    with app.app_context():
        return {o.numero: (o.id, o.socio_id) for o in Operacion.query}


def _registrar(c, op_ids, socio_id, archivo=None, **extra):
    datos = {"operacion_id": op_ids, "tipo": "diferimiento_nino", "medio_solicitud": "fisica", "origen": "socio",
             "fecha_inicio": hoy().isoformat(), "dias": "90", "cuotas_diferidas": "3",
             "fecha_proximo_pago": (hoy() + timedelta(days=95)).isoformat(), "valor_proxima_cuota": "150",
             "fecha_ultima_cuota": (hoy() + timedelta(days=1200)).isoformat(), **extra}
    if archivo:
        datos["archivo"] = archivo
    return c.post(f"/socio/{socio_id}/alivio", data=datos, content_type="multipart/form-data", follow_redirects=True)


def test_registrar_sin_documento_ficha_y_alertas(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    ids = _ids(app)
    op1, socio = ids["OP1"]
    # Más de 90 días por El Niño: no se permite
    r = _registrar(c, [op1], socio, dias="91")
    assert "hasta 90 días" in r.get_data(as_text=True)
    r = _registrar(c, [op1, ids["OP2"][0]], socio)
    html = r.get_data(as_text=True)
    assert "registrado en 2 operación(es)" in html and "SIN documento de sustento" in html
    with app.app_context():
        a = AlivioFinanciero.query.filter_by(operacion_id=op1).one()
        assert a.fecha_fin == hoy() + timedelta(days=89) and a.estado == "vigente" and not a.tiene_sustento
        assert a.calificacion == "A1" and a.gestor.usuario == "g1"  # responsable del caso
        assert Gestion.query.filter_by(tipo="Alivio financiero registrado").count() == 2
    html = c.get(f"/socio/{socio}").get_data(as_text=True)
    for texto in ("Alivio financiero hasta", "Alivio financiero vigente", "Próxima cuota", "$ 150.00",
                  "Última cuota", "Sin documento de sustento", "Cuotas diferidas"):
        assert texto in html, texto
    # La misma operación no puede diferirse dos veces por El Niño
    r = _registrar(c, [op1], socio)
    assert "una sola vez" in r.get_data(as_text=True)
    alertas = c.get("/alertas").get_data(as_text=True)
    assert "Alivio sin documento de sustento" in alertas
    # El socio sin alivio lo dice en su ficha
    assert "Sin alivio financiero" in c.get(f"/socio/{ids['OP3'][1]}").get_data(as_text=True)


def test_sustento_queda_en_el_expediente_y_anular_no_borra(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    op1, socio = _ids(app)["OP1"]
    _registrar(c, [op1], socio)
    with app.app_context():
        aid = AlivioFinanciero.query.one().id
    r = c.post(f"/alivio/{aid}/sustento", data={"archivo": (BytesIO(b"%PDF-1.4 solicitud"), "solicitud.pdf")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "documento(s) de sustento guardado(s)" in r.get_data(as_text=True)
    with app.app_context():
        d = Documento.query.one()
        assert d.alivio_id == aid and d.socio_id == socio and d.tipo == "Solicitud de alivio financiero"
        assert AlivioFinanciero.query.one().tiene_sustento
    assert "Alivio sin documento de sustento" not in c.get("/alertas").get_data(as_text=True)
    assert "solicitud.pdf" in c.get("/documentos-cargados").get_data(as_text=True)
    c.post(f"/alivio/{aid}/anular", data={"motivo": "Registrado en el socio equivocado"})
    with app.app_context():
        a = AlivioFinanciero.query.one()
        assert a.anulado and a.estado == "anulado"
    assert "Sin alivio financiero" in c.get(f"/socio/{socio}").get_data(as_text=True)


def test_tablero_por_responsable_y_exportar(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    ids = _ids(app)
    _registrar(c, [ids["OP1"][0]], ids["OP1"][1])
    _registrar(c, [ids["OP3"][0]], ids["OP3"][1], archivo=(BytesIO(b"%PDF-1.4 x"), "acepta.pdf"))
    html = c.get("/alivios").get_data(as_text=True)
    assert "Alivios por abogado, gestor u oficial" in html and "G1" in html and "G2" in html
    assert "Sin documento de sustento" in html
    html = c.get("/alivios?sustento=no&estado=validos").get_data(as_text=True)
    assert '#alivios">PEREZ JUAN</a>' in html and '#alivios">LOPEZ ANA</a>' not in html
    wb = load_workbook(BytesIO(c.get("/alivios/exportar").data))
    assert wb.sheetnames == ["Alivios", "Por responsable", "Indicadores"]
    ind = {f[0]: f[1] for f in wb["Indicadores"].iter_rows(min_row=2, values_only=True)}
    assert ind["Socios con alivio activo"] == 2 and ind["Sin documento de sustento"] == 1
    por = {f[0]: f for f in wb["Por responsable"].iter_rows(min_row=2, values_only=True)}
    assert por["G1"][2] == 1 and por["G1"][5] == 1 and por["G2"][5] == 0
    # El gestor solo ve sus alivios
    login(c, "g2")
    html = c.get("/alivios").get_data(as_text=True)
    assert "LOPEZ ANA" in html and "PEREZ JUAN" not in html


def test_avisos_mensuales_al_usuario_admin_y_socio(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    op1, socio = _ids(app)["OP1"]
    with app.app_context():
        s = db.session.get(Socio, socio)
        s.email = "socio@example.com"
        for u in User.query.filter(User.usuario.in_(("admin", "g1"))):
            u.email = f"{u.usuario}@example.com"
        db.session.commit()
    _registrar(c, [op1], socio)
    with app.app_context():
        a = AlivioFinanciero.query.one()
        claves = [e[0] for e in eventos(a)]
        assert claves == ["mes1", "mes2", "fin", "pago"]
        mes1 = eventos(a)[0][1]
        app.extensions["correos_enviados"] = []
        r = enviar_avisos(mes1)
        assert r["usuarios"] == 1 and r["socios"] == 1
        correos = app.extensions["correos_enviados"]
        usuarios = [m for m in correos if "admin@example.com" in m["para"]]
        assert usuarios and "g1@example.com" in usuarios[0]["para"] and "recordatorio mensual" in usuarios[0]["asunto"]
        al_socio = [m for m in correos if m["para"] == ["socio@example.com"]]
        assert al_socio and "concluye el" in al_socio[0]["html"] and "$ 150.00" in al_socio[0]["html"]
        n = Notificacion.query.filter_by(tipo="alivio").one()
        assert n.estado == "enviado"
        assert Gestion.query.filter(Gestion.tipo.like("Aviso de alivio financiero%")).count() == 1
        # No se repite el mismo aviso (ni al día siguiente, dentro del reintento)
        assert enviar_avisos(mes1) == {"usuarios": 0, "socios": 0}
        assert enviar_avisos(mes1 + timedelta(days=1)) == {"usuarios": 0, "socios": 0}
        # Antes de concluir
        assert enviar_avisos(a.fecha_fin - timedelta(days=5))["socios"] == 1
        aid = a.id
    html = c.get(f"/alivio/{aid}").get_data(as_text=True)
    assert "Enviado al socio" in html and "Programado" in html


def test_carga_excel_y_solicitudes_en_lote(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    inicio = hoy().strftime("%d/%m/%Y")
    archivo = excel([("0401234567", "OP1", "El Niño", "Electrónica", inicio, 90, 3, "ab1"),
                     ("", "OP3", "Diferimiento El Niño", "física", inicio, 120, 3, ""),  # más de 90 días
                     ("", "OP9", "", "", inicio, 30, 1, "")],  # operación inexistente
                    encabezado=("Cédula", "Número de operación", "Tipo de alivio", "Medio de solicitud", "Fecha inicio",
                                "Días", "Cuotas diferidas", "Responsable"))
    r = c.post("/alivios/cargar", data={"accion": "excel", "archivo": (archivo, "alivios.xlsx")},
               content_type="multipart/form-data")
    html = r.get_data(as_text=True)
    assert "1 alivio(s) registrado(s)" in html and "hasta 90 días" in html and "OP9 no está en la cartera" in html
    with app.app_context():
        a = AlivioFinanciero.query.one()
        assert a.medio_solicitud == "electronica" and a.gestor.usuario == "ab1" and a.carga == "excel"
    # Repetir la carga no duplica
    archivo = excel([("0401234567", "OP1", "El Niño", "Electrónica", inicio, 90, 3, "ab1")],
                    encabezado=("Cédula", "Número de operación", "Tipo de alivio", "Medio de solicitud", "Fecha inicio",
                                "Días", "Cuotas diferidas", "Responsable"))
    r = c.post("/alivios/cargar", data={"accion": "excel", "archivo": (archivo, "alivios.xlsx")},
               content_type="multipart/form-data")
    assert "1 ya estaban registrados" in r.get_data(as_text=True)
    # Solicitudes en lote: por cédula en el nombre del archivo
    r = c.post("/alivios/cargar", data={"accion": "solicitudes", "archivo": [
        (BytesIO(b"%PDF-1.4 a"), "0401234567 solicitud.pdf"),
        (BytesIO(b"%PDF-1.4 b"), "0402222222.pdf"),
        (BytesIO(b"%PDF-1.4 c"), "sin datos.pdf")]}, content_type="multipart/form-data")
    html = r.get_data(as_text=True)
    assert "1 enlazada(s) a su alivio" in html and "aún no tiene alivio registrado" in html
    assert "1 no se pudieron asignar" in html
    with app.app_context():
        assert AlivioFinanciero.query.one().tiene_sustento
        assert Documento.query.count() == 2
    assert c.get("/alivios/plantilla").status_code == 200


def test_alivios_en_acuerdos_y_tablero(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    ids = _ids(app)
    _registrar(c, [ids["OP1"][0]], ids["OP1"][1])
    html = c.get("/acuerdos").get_data(as_text=True)
    assert "Alivios financieros (diferimientos)" in html and "sin documento de sustento" in html
    html = c.get("/acuerdos?tipo=alivio&estado=vigente").get_data(as_text=True)
    assert '#alivios">PEREZ JUAN</a>' in html and "Sin sustento" in html
    assert '#alivios">PEREZ JUAN</a>' not in c.get("/acuerdos?tipo=alivio&estado=cumplido").get_data(as_text=True)
    wb = load_workbook(BytesIO(c.get("/acuerdos/exportar?tipo=alivio&estado=vigente").data))
    assert wb.active.max_row == 2
    html = c.get("/tablero").get_data(as_text=True)
    assert "Alivios financieros activos" in html and "Alivios sin documento de sustento" in html


def test_registrar_desde_la_lista_con_documento(app):
    c = app.test_client()
    login(c, "admin")
    _cartera(c)
    html = c.get("/alivios").get_data(as_text=True)
    for texto in ("Registrar alivio con documento", "Carga masiva desde Excel", "Plantilla", "Subir solicitudes"):
        assert texto in html, texto
    r = c.post("/alivios/nuevo", data={
        "buscar": "0401234567", "tipo": "diferimiento_nino", "fecha_inicio": hoy().isoformat(), "dias": "60",
        "archivo": (BytesIO(b"%PDF-1.4 solicitud"), "solicitud.pdf")}, content_type="multipart/form-data",
        follow_redirects=True)
    assert "registrado en 2 operación(es)" in r.get_data(as_text=True)
    with app.app_context():
        assert AlivioFinanciero.query.count() == 2 and all(a.tiene_sustento for a in AlivioFinanciero.query)
    r = c.post("/alivios/nuevo", data={"buscar": "OP3", "fecha_inicio": hoy().isoformat(), "dias": "30"},
               follow_redirects=True)
    assert "LOPEZ ANA registrado en 1 operación(es)" in r.get_data(as_text=True)
    r = c.post("/alivios/nuevo", data={"buscar": "9999999999", "fecha_inicio": hoy().isoformat(), "dias": "30"},
               follow_redirects=True)
    assert "No se encontró" in r.get_data(as_text=True)
