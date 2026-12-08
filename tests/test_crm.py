"""Pruebas automáticas de punta a punta. Ejecutar con:  pytest -q"""
from datetime import timedelta
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from config import TestConfig
from crm import create_app
from crm.models import Acuerdo, ApiKey, Gestion, Operacion, User, db
from crm.seed import cargar_catalogos
from crm.utils import hoy


class Cfg(TestConfig):
    pass


@pytest.fixture
def app(tmp_path):
    Cfg.UPLOAD_FOLDER = str(tmp_path / "docs")
    app = create_app(Cfg)
    with app.app_context():
        cargar_catalogos()
        for login, rol, recibe, agencia in [
            ("admin", "admin", "ninguna", None), ("sup", "supervisor", "ninguna", None),
            ("ab1", "abogado", "judicial", None), ("ab2", "abogado", "judicial", None),
            ("g1", "gestor", "extrajudicial", "Matriz"), ("g2", "gestor", "extrajudicial", "Norte"),
            ("jefe", "jefe_agencia", "ninguna", "Norte"),
        ]:
            u = User(usuario=login, nombre=login.upper(), rol=rol, recibe_cartera=recibe, agencia=agencia,
                     debe_cambiar_clave=False)
            u.set_password("clave12345")
            db.session.add(u)
        db.session.commit()
    yield app


def login(client, usuario):
    client.get("/salir")
    r = client.post("/ingresar", data={"usuario": usuario, "clave": "clave12345"})
    assert r.status_code == 302


def excel(filas, encabezado=("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo total", "Días mora")):
    wb = Workbook()
    ws = wb.active
    ws.append(["REPORTE DEL CORE"])  # fila de título que el lector debe saltar
    ws.append(list(encabezado))
    for f in filas:
        ws.append(list(f))
    b = BytesIO()
    wb.save(b)
    b.seek(0)
    return b


def subir(client, filas, tipo="extrajudicial", modo="completa", **kw):
    return client.post("/cargas", data={"tipo_cartera": tipo, "modo": modo,
                                        "archivo": (excel(filas, **kw), "cartera.xlsx")},
                       content_type="multipart/form-data", follow_redirects=True)


def test_carga_y_asignacion_automatica(app):
    c = app.test_client()
    login(c, "admin")
    r = subir(c, [
        ("401234567", "PEREZ JUAN", "OP1", "Matriz", "1.500,50", 40),  # cédula sin 0 inicial
        ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 10),
        ("0402222222", "LOPEZ ANA", "OP3", "Matriz", 300, 5),  # mismo socio -> mismo responsable
        ("", "SIN CEDULA", "OP4", "", 1, 1),  # error
    ])
    assert r.status_code == 200 and "Carga aplicada" in r.get_data(as_text=True)
    with app.app_context():
        op1 = Operacion.query.filter_by(numero="OP1").one()
        assert op1.socio.cedula == "0401234567"
        assert float(op1.saldo_total) == 1500.50
        assert op1.asignado_a.usuario == "g1"  # misma agencia
        assert Operacion.query.filter_by(numero="OP2").one().asignado_a.usuario == "g2"
        assert Operacion.query.filter_by(numero="OP3").one().asignado_a.usuario == "g2"  # sigue al socio
        assert Operacion.query.count() == 3

    # Segunda carga: OP1 continúa, OP2 sale, OP5 entra
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1400, 70),
              ("0403333333", "MORA LUIS", "OP5", "", 50, 3),
              ("0402222222", "LOPEZ ANA", "OP3", "Matriz", 300, 5)])
    with app.app_context():
        assert Operacion.query.filter_by(numero="OP2").one().estado == "retirada"
        op1 = Operacion.query.filter_by(numero="OP1").one()
        assert op1.dias_mora == 70 and op1.asignado_a.usuario == "g1"
        assert Operacion.query.filter_by(numero="OP5").one().asignado_a is not None

    # Pasa a judicial: OP1 se asigna a un abogado; no se retira de la extrajudicial
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1400, 200)], tipo="judicial")
    with app.app_context():
        op1 = Operacion.query.filter_by(numero="OP1").one()
        assert op1.tipo_cartera == "judicial" and op1.asignado_a.rol == "abogado" and op1.estado == "activa"

    # Reingreso de OP2 vuelve a su responsable anterior
    subir(c, [("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 10)], modo="parcial")
    with app.app_context():
        op2 = Operacion.query.filter_by(numero="OP2").one()
        assert op2.estado == "activa" and op2.asignado_a.usuario == "g2"
        assert Operacion.query.filter_by(numero="OP5").one().estado == "activa"  # parcial no retira


def test_reparto_equilibrado(app):
    c = app.test_client()
    login(c, "admin")
    filas = [(f"04000000{i:02d}", f"SOCIO {i}", f"J{i}", "", 100, 200) for i in range(10)]
    subir(c, filas, tipo="judicial")
    with app.app_context():
        conteo = {u: Operacion.query.join(User, Operacion.asignado_a_id == User.id)
                  .filter(User.usuario == u).count() for u in ("ab1", "ab2")}
        assert conteo == {"ab1": 5, "ab2": 5}


def test_ficha_gestion_acuerdo_pago_y_alertas(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1200, 40)])
    with app.app_context():
        op = Operacion.query.filter_by(numero="OP1").one()
        op_id, socio_id = op.id, op.socio_id
    login(c, "g1")
    # Búsqueda por cédula lleva directo a la ficha
    r = c.get("/buscar?q=0401234567")
    assert r.status_code == 302 and f"/socio/{socio_id}" in r.headers["Location"]
    r = c.get("/buscar?q=perez")
    assert r.status_code == 302
    # Gestión con promesa vencida -> alerta
    ayer = (hoy() - timedelta(days=1)).isoformat()
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "tipo": "Llamada telefónica",
                                   "resultado": "Promesa de pago", "monto_promesa": "100", "fecha_promesa": ayer,
                                   "observacion": "Pagará mañana"})
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Pagará mañana" in html and "Promesa de pago incumplida" in html and "Sin acuerdo de pago vigente" in html
    # Acuerdo: 200 de entrada + 4 cuotas
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acuerdo", "monto_total": "1000",
                                   "cuota_inicial": "200", "numero_cuotas": "4", "frecuencia_dias": "30"})
    with app.app_context():
        a = Acuerdo.query.one()
        assert a.estado == "vigente" and len(a.cuotas) == 5 and sum(x.monto for x in a.cuotas) == 1000
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Acuerdo de pago vigente" in html
    # Pago manual cubre entrada + 1 cuota
    c.post("/pago/nuevo", data={"operacion_id": op_id, "monto": "400"})
    with app.app_context():
        a = Acuerdo.query.one()
        assert float(a.total_pagado) == 400 and sum(1 for x in a.cuotas if x.pagada) == 2
    # Documento
    r = c.post("/documento/nuevo", data={"socio_id": socio_id, "operacion_id": op_id, "tipo": "Otro",
                                         "archivo": (BytesIO(b"%PDF-1.4 prueba"), "acta.pdf")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "acta.pdf" in r.get_data(as_text=True)
    r = c.post("/documento/nuevo", data={"socio_id": socio_id, "archivo": (BytesIO(b"x"), "virus.exe")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "no permitido" in r.get_data(as_text=True)
    # Gestión judicial actualiza el estado procesal
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "judicial", "estado_procesal": "Citado",
                                   "numero_juicio": "04333-2026-00001"})
    with app.app_context():
        op = db.session.get(Operacion, op_id)
        assert op.estado_procesal == "Citado" and op.numero_juicio == "04333-2026-00001"
        assert Gestion.query.count() == 3  # 2 + registro automático del acuerdo


def test_permisos(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1200, 40),
              ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 10)])
    with app.app_context():
        s1 = Operacion.query.filter_by(numero="OP1").one().socio_id
        s2 = Operacion.query.filter_by(numero="OP2").one().socio_id
    login(c, "g1")
    assert c.get(f"/socio/{s1}").status_code == 200
    assert c.get(f"/socio/{s2}").status_code == 403  # no es suyo
    assert c.get("/cargas").status_code == 403
    assert c.get("/admin/usuarios").status_code == 403
    assert "LOPEZ" not in c.get("/cartera").get_data(as_text=True)
    login(c, "jefe")  # agencia Norte
    assert c.get(f"/socio/{s2}").status_code == 200
    assert c.get(f"/socio/{s1}").status_code == 403
    # El jefe solo crea oficiales de su agencia
    c.post("/admin/usuarios/nuevo", data={"usuario": "of1", "nombre": "Oficial 1", "rol": "admin",
                                          "clave": "clave12345"})
    with app.app_context():
        of = User.query.filter_by(usuario="of1").one()
        assert of.rol == "oficial" and of.agencia == "Norte"
    login(c, "sup")
    assert c.get(f"/socio/{s1}").status_code == 200 and c.get(f"/socio/{s2}").status_code == 200


def test_exportaciones(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1200, 40)])
    for url in ("/cartera/exportar", "/gestiones/exportar", "/acuerdos/exportar?estado=",
                "/acuerdos/cuotas/exportar", "/cargas/1/exportar", "/cargas/plantilla"):
        r = c.get(url)
        assert r.status_code == 200, url
        wb = load_workbook(BytesIO(r.data))
        assert wb.active.max_row >= 1
    ws = load_workbook(BytesIO(c.get("/cartera/exportar").data)).active
    assert ws["A2"].value == "0401234567"


def test_plantilla_se_puede_cargar(app):
    c = app.test_client()
    login(c, "admin")
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "completa",
                                "archivo": (BytesIO(c.get("/cargas/plantilla").data), "plantilla.xlsx")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)


def test_todas_las_pantallas_cargan(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1200, 40)])
    for url in ("/", "/alertas", "/cartera", "/cartera?sin_gestion=1&orden=gestion", "/gestiones", "/acuerdos",
                "/cargas", "/cargas/1", "/admin/usuarios", "/admin/usuarios/nuevo", "/admin/usuarios/1",
                "/admin/catalogos", "/admin/integracion", "/admin/bitacora", "/mi-clave", "/buscar?q=xyz"):
        assert c.get(url).status_code == 200, url
    for usuario in ("g1", "ab1", "jefe", "sup"):
        login(c, usuario)
        for url in ("/", "/alertas", "/cartera", "/gestiones", "/acuerdos"):
            assert c.get(url).status_code == 200, (usuario, url)


def test_api(app):
    with app.app_context():
        key, token = ApiKey.generar("core")
        db.session.add(key)
        db.session.commit()
    c = app.test_client()
    h = {"X-API-Key": token}
    assert c.get("/api/v1/estado").status_code == 401
    assert c.get("/api/v1/estado", headers=h).json["ok"]
    r = c.post("/api/v1/cartera", headers=h, json={"tipo_cartera": "extrajudicial", "operaciones": [
        {"cedula": "0401234567", "nombre": "PEREZ JUAN", "numero_operacion": "OP1", "saldo_total": 500,
         "agencia": "Matriz"},
        {"cedula": "0401234567", "nombre": "PEREZ JUAN", "numero_operacion": "OP1"}]})
    assert r.json["nuevos"] == 1 and len(r.json["errores"]) == 1
    with app.app_context():
        op = Operacion.query.one()
        from crm.servicios import crear_acuerdo

        crear_acuerdo(op, User.query.filter_by(usuario="g1").one(), "acta", 300, 0, 3, 30, hoy(), None)
        db.session.commit()
    r = c.post("/api/v1/pagos", headers=h, json={"pagos": [
        {"numero_operacion": "OP1", "monto": 300, "referencia": "T1"},
        {"numero_operacion": "OP1", "monto": 300, "referencia": "T1"},
        {"numero_operacion": "NOEXISTE", "monto": 1}]})
    assert r.json["aplicados"] == 1 and len(r.json["errores"]) == 2
    s = c.get("/api/v1/socios/0401234567", headers=h).json
    assert s["acuerdos"][0]["estado"] == "cumplido" and s["operaciones"][0]["responsable"] == "g1"
    assert c.get("/api/v1/gestiones", headers=h).status_code == 200
    assert c.get("/api/v1/acuerdos?estado=cumplido", headers=h).json["acuerdos"]


def test_desactivar_usuario_redistribuye(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1200, 40)])
    with app.app_context():
        g1 = User.query.filter_by(usuario="g1").one()
        assert Operacion.query.one().asignado_a_id == g1.id
        gid = g1.id
    c.post(f"/admin/usuarios/{gid}", data={"usuario": "g1", "nombre": "G1", "rol": "gestor", "activo": "0",
                                           "recibe_cartera": "extrajudicial", "redistribuir": "1"})
    with app.app_context():
        assert Operacion.query.one().asignado_a.usuario == "g2"
    c.get("/salir")
    assert c.post("/ingresar", data={"usuario": "g1", "clave": "clave12345"}).status_code == 200  # no entra


def test_variacion_saldo_y_carga_por_usuario(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1000, 40),
              ("0402222222", "LOPEZ ANA", "OP2", "Matriz", 500, 10)])
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 700, 70)])  # OP1 bajó 300, OP2 salió
    with app.app_context():
        op1 = Operacion.query.filter_by(numero="OP1").one()
        assert float(op1.saldo_anterior) == 1000 and float(op1.variacion_saldo) == -300
        from crm.models import Carga
        ult = Carga.query.order_by(Carga.id.desc()).first()
        assert float(ult.saldo_reducido) == 300 and float(ult.saldo_retirado) == 500
    html = c.get("/cartera?variacion=bajo").get_data(as_text=True)
    assert "PEREZ JUAN" in html
    html = c.get("/cartera?variacion=subio").get_data(as_text=True)
    assert "PEREZ JUAN" not in html
    # Carga por usuario: todo a g2 y solo retira lo de g2
    with app.app_context():
        g2 = User.query.filter_by(usuario="g2").one().id
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "completa", "usuario_destino": g2,
                                "archivo": (excel([("0403333333", "MORA LUIS", "OP9", "Matriz", 50, 3)]), "u.xlsx")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)
    with app.app_context():
        assert Operacion.query.filter_by(numero="OP9").one().asignado_a.usuario == "g2"
        assert Operacion.query.filter_by(numero="OP1").one().estado == "activa"  # de g1, no se retira


def test_tablero_e_historicos(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1000, 40)])
    with app.app_context():
        op = Operacion.query.one()
        op_id, socio_id = op.id, op.socio_id
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "tipo": "Llamada telefónica",
                                   "resultado": "Promesa de pago", "monto_promesa": "100",
                                   "fecha_promesa": hoy().isoformat(), "observacion": "x"})
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acta", "monto_total": "600",
                                   "cuota_inicial": "0", "numero_cuotas": "3"})
    c.post(f"/socio/{socio_id}/datos", data={"celular": "0999999999", "fuente": "visita"})
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 800, 40)])
    r = c.get("/tablero")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Tablero de indicadores" in html
    assert c.get("/tablero?seccion=gestion&tipo=extrajudicial").status_code == 200
    with app.app_context():
        from crm.tablero import _filtros, indicadores
        with app.test_request_context("/tablero"):
            from flask_login import login_user
            login_user(User.query.filter_by(usuario="admin").one())
            d = indicadores(_filtros())
    assert float(d["reduccion"]) == 200 and d["promesas"] == 1 and d["promesas_cumplidas"] == 1
    assert d["actas"] == 1 and d["socios_datos_nuevos"] == 1 and d["casos_con_acuerdo"] == 1
    for url in ("/tablero/exportar", f"/socio/{socio_id}/exportar", "/historico/exportar",
                "/historico/exportar?todo=1"):
        r = c.get(url)
        assert r.status_code == 200, url
        wb = load_workbook(BytesIO(r.data))
        assert len(wb.sheetnames) >= 1
    wb = load_workbook(BytesIO(c.get(f"/socio/{socio_id}/exportar").data))
    assert {"Socios", "Operaciones", "Gestiones", "Acuerdos y actas", "Cuotas", "Pagos"} <= set(wb.sheetnames)
    assert wb["Gestiones"].max_row >= 3
    # Los datos conseguidos no se pisan con la siguiente carga del core
    with app.app_context():
        from crm.models import Socio
        assert db.session.get(Socio, socio_id).celular == "0999999999"
    login(c, "g2")
    assert c.get(f"/socio/{socio_id}/exportar").status_code == 403
    assert c.get("/tablero").status_code == 200


def test_plan_de_pagos_libre_y_modificacion(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    with app.app_context():
        op_id = Operacion.query.one().id
    h = hoy()
    plan = [(h + timedelta(days=5), "500", "Cuota"), (h + timedelta(days=35), "500", "Cuota"),
            (h + timedelta(days=40), "2000", "Abono extraordinario"), (h + timedelta(days=65), "500", "Cuota")]
    r = c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acta", "modo_plan": "personalizado",
                                       "plan_fecha": [p[0].isoformat() for p in plan],
                                       "plan_valor": [p[1] for p in plan], "plan_desc": [p[2] for p in plan]},
               follow_redirects=True)
    assert "pago(s) programado(s)" in r.get_data(as_text=True)
    with app.app_context():
        a = Acuerdo.query.one()
        assert float(a.monto_total) == 3500 and [float(x.monto) for x in a.cuotas] == [500, 500, 2000, 500]
        assert a.cuotas[2].descripcion == "Abono extraordinario" and a.tipo == "acta"
        aid = a.id
    c.post("/pago/nuevo", data={"operacion_id": op_id, "monto": "700"})  # 500 + 200 de la segunda
    # Modificar: lo pendiente pasa a 2 cuotas de 1400
    r = c.post(f"/acuerdo/{aid}/plan", data={"plan_fecha": [(h + timedelta(days=30)).isoformat(),
                                                             (h + timedelta(days=60)).isoformat()],
                                             "plan_valor": ["1400", "1400"], "plan_desc": ["Cuota", "Cuota"],
                                             "motivo": "reprogramación"}, follow_redirects=True)
    assert "Plan de pagos actualizado" in r.get_data(as_text=True)
    with app.app_context():
        a = db.session.get(Acuerdo, aid)
        assert float(a.total_pagado) == 700 and float(a.monto_total) == 3500
        assert sorted(float(x.monto) for x in a.cuotas) == [200, 500, 1400, 1400]
    # Plan desde Excel
    wb = Workbook()
    ws = wb.active
    ws.append(["Fecha de pago", "Valor a pagar", "Concepto"])
    ws.append([h + timedelta(days=10), 300, "Cuota"])
    ws.append([h + timedelta(days=20), 1000, "Abono"])
    b = BytesIO()
    wb.save(b)
    b.seek(0)
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acuerdo", "modo_plan": "personalizado",
                                   "plan_excel": (b, "plan.xlsx")}, content_type="multipart/form-data")
    with app.app_context():
        a = Acuerdo.query.filter_by(estado="vigente").one()
        assert float(a.monto_total) == 1300 and a.cuotas[1].descripcion == "Abono extraordinario"
        assert db.session.get(Acuerdo, aid).estado == "anulado"
    assert c.get(f"/acuerdo/{a.id}/plan").status_code == 200


def test_alertas_por_correo_y_reasignacion(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 5000, 40)])
    with app.app_context():
        for u in User.query.all():
            u.email = f"{u.usuario}@coop.test"
        db.session.commit()
        op = Operacion.query.one()
        op_id = op.id
        assert op.asignado_a.usuario == "g1"
    h = hoy()
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acuerdo", "modo_plan": "personalizado",
                                   "plan_fecha": [h.isoformat(), (h - timedelta(days=3)).isoformat(),
                                                  (h + timedelta(days=2)).isoformat()],
                                   "plan_valor": ["500", "100", "500"], "plan_desc": ["Cuota"] * 3})
    enviados = app.extensions["correos_enviados"]
    assert enviados[-1]["para"] == ["g1@coop.test"]  # aviso del acuerdo registrado por el admin
    with app.app_context():
        from crm.correo import enviar_agenda_diaria
        r = enviar_agenda_diaria()
        assert r["enviados"] == 1
        assert enviar_agenda_diaria()["enviados"] == 0  # no repite el mismo día
    agenda = [e for e in enviados if e["asunto"].startswith("Agenda")][-1]
    assert agenda["para"] == ["g1@coop.test"] and "1 pago(s) hoy, 1 vencido(s)" in agenda["asunto"]
    assert any(e["para"] == ["admin@coop.test"] and e["asunto"].startswith("Resumen") for e in enviados)
    # Reasignación: aviso al nuevo y la agenda pasa a él
    with app.app_context():
        g2 = User.query.filter_by(usuario="g2").one().id
    c.post(f"/operacion/{op_id}/reasignar", data={"usuario_id": g2})
    assert enviados[-1]["para"] == ["g2@coop.test"] and "asignados" in enviados[-1]["asunto"]
    with app.app_context():
        from crm.correo import pendientes_del_dia
        assert g2 in pendientes_del_dia() and User.query.filter_by(usuario="g1").one().id not in pendientes_del_dia()
    assert c.get("/admin/correos").status_code == 200
    r = c.post("/admin/correos", data={"accion": "prueba"}, follow_redirects=True)
    assert "Correo de prueba enviado" in r.get_data(as_text=True)


def test_seguimiento(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 5000, 40),
              ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 10)])
    with app.app_context():
        op_id = Operacion.query.filter_by(numero="OP1").one().id
    h = hoy()
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acuerdo", "modo_plan": "personalizado",
                                   "plan_fecha": [(h - timedelta(days=2)).isoformat(), (h + timedelta(days=3)).isoformat()],
                                   "plan_valor": ["100", "200"], "plan_desc": ["Cuota", "Cuota"]})
    html = c.get("/seguimiento?vista=vencidos").get_data(as_text=True)
    assert "PEREZ JUAN" in html and "LOPEZ ANA" not in html
    assert "PEREZ JUAN" in c.get("/seguimiento?vista=proximos").get_data(as_text=True)
    html = c.get("/seguimiento?vista=sin_acuerdo").get_data(as_text=True)
    assert "LOPEZ ANA" in html and "PEREZ JUAN" not in html
    for v in ("acuerdos", "sin_gestion", "todos"):
        assert c.get(f"/seguimiento?vista={v}").status_code == 200
    r = c.get("/seguimiento/exportar?vista=vencidos")
    assert load_workbook(BytesIO(r.data)).active["B2"].value == "PEREZ JUAN"
    login(c, "g2")  # solo ve lo suyo (OP2)
    html = c.get("/seguimiento?vista=todos").get_data(as_text=True)
    assert "LOPEZ ANA" in html and "PEREZ JUAN" not in html
