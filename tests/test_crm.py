"""Pruebas automáticas de punta a punta. Ejecutar con:  pytest -q"""
from datetime import datetime, timedelta
from decimal import Decimal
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
            ("admin", "admin", "ninguna", None), ("sup", "lider", "ninguna", None),
            ("ab1", "abogado", "judicial", None), ("ab2", "abogado", "judicial", None),
            ("g1", "gestor", "extrajudicial", "Matriz"), ("g2", "gestor", "extrajudicial", "Norte"),
            ("jefe", "jefe_agencia", "ninguna", "Norte"),
        ]:
            u = User(usuario=login, nombre=login.upper(), rol=rol, recibe_cartera=recibe, agencia=agencia,
                     debe_cambiar_clave=False)
            u.set_password("clave12345")
            db.session.add(u)
        # Las pruebas corren a cualquier hora: reglas de contacto amplias (la prueba de la norma las ajusta)
        abrir_reglas_de_contacto()
        db.session.commit()
    yield app


def abrir_reglas_de_contacto():
    from crm.models import Configuracion
    for k, v in {"cumplimiento_dias": "0,1,2,3,4,5,6", "cumplimiento_desde": "00:00",
                 "cumplimiento_hasta": "23:59", "cumplimiento_maximo_diario": "20"}.items():
        db.session.merge(Configuracion(clave=k, valor=v))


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
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular", "tipo": "Llamada telefónica",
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
    c.post("/admin/usuarios/nuevo", data={"usuario": "of1", "nombre": "Oficial 1", "email": "of1@coop.example", "rol": "admin",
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
                "/admin/catalogos", "/admin/integracion", "/admin/bitacora", "/mi-clave", "/admin/cumplimiento", "/mi-lista", "/plazos", "/gastos", "/comparativo", "/ayuda", "/ayuda/funcionamiento", "/ayuda/sistemas", "/buscar?q=xyz"):
        assert c.get(url).status_code == 200, url
    for usuario in ("g1", "ab1", "jefe", "sup"):
        login(c, usuario)
        for url in ("/", "/alertas", "/cartera", "/gestiones", "/acuerdos", "/mi-lista", "/plazos", "/ayuda"):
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
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular", "tipo": "Llamada telefónica",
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
    c.post(f"/operacion/{op_id}/reasignar", data={"usuario_id": g2, "causal": "Terminación del contrato"})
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


def test_modelos_documentos_y_correo_al_socio(app):
    from docx import Document as Docx

    from crm.documentos import numero_a_letras, valor_en_letras
    from crm.models import Documento, EnvioCorreo, Plantilla, Socio

    assert numero_a_letras(1500) == "mil quinientos"
    assert numero_a_letras(21000) == "veintiún mil"
    assert numero_a_letras(101) == "ciento un" and numero_a_letras(1_250_021) == "un millón doscientos cincuenta mil veintiún"
    with app.app_context():
        assert valor_en_letras(2000.5).startswith("DOS MIL CON 50/100")
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    h = hoy()
    # Tabla de pagos simulada (con columnas de capital, interés y fila de totales) vista antes de guardar
    wb = Workbook()
    ws = wb.active
    ws.append(["N°", "Fecha de vencimiento", "Capital", "Interés", "Dividendo", "Saldo"])
    ws.append([1, h + timedelta(days=5), 450, 50, 500, 1500])
    ws.append([2, h + timedelta(days=35), 1900, 100, 2000, 0])
    ws.append(["TOTAL", None, 2350, 150, 2500, None])
    b = BytesIO()
    wb.save(b)
    b.seek(0)
    r = c.post("/plan/leer", data={"archivo": (b, "simulacion.xlsx")}, content_type="multipart/form-data")
    assert r.status_code == 200 and [x[1] for x in r.get_json()["plan"]] == [500, 2000]
    with app.app_context():
        op = Operacion.query.one()
        op_id, socio_id = op.id, op.socio_id
        acta = Plantilla.query.filter_by(nombre="Acta transaccional (modelo base)").one()
        correo = Plantilla.query.filter_by(tipo="correo").first()
        acta_id, correo_id = acta.id, correo.id
    # Acuerdo + acta generada en el mismo paso
    r = c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acta", "modo_plan": "personalizado",
                                       "plan_fecha": [(h + timedelta(days=5)).isoformat(),
                                                      (h + timedelta(days=35)).isoformat()],
                                       "plan_valor": ["500", "2000"], "plan_desc": ["Cuota", "Abono extraordinario"],
                                       "modelo_doc": acta_id})
    assert "descargar_doc=" in r.headers["Location"]
    with app.app_context():
        d = Documento.query.one()
        ruta = f"{app.config['UPLOAD_FOLDER']}/{d.socio_id}/{d.archivo}"
        doc = Docx(ruta)
        texto = "\n".join(p.text for p in doc.paragraphs)
        assert "PEREZ JUAN" in texto and "0401234567" in texto and "{{" not in texto
        assert "DOS MIL QUINIENTOS CON 00/100" in texto  # total en letras
        assert len(doc.tables) == 1 and len(doc.tables[0].rows) == 4  # encabezado + 2 pagos + total
    # Modelo propio en Word, con campos partidos en varios "runs"
    w = Docx()
    p = w.add_paragraph("Señor ")
    p.add_run("{{nom")
    p.add_run("bre}}, saldo {{saldo_total}}")
    w.add_paragraph("{{tabla_pagos}}")
    b = BytesIO()
    w.save(b)
    b.seek(0)
    r = c.post("/modelos/nuevo", data={"nombre": "Mi carta", "tipo": "notificacion", "cartera": "todas",
                                       "contenido": "", "archivo": (b, "carta.docx")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Modelo guardado" in r.get_data(as_text=True)
    with app.app_context():
        mid = Plantilla.query.filter_by(nombre="Mi carta").one().id
    r = c.post(f"/operacion/{op_id}/generar", data={"modelo_id": mid})
    assert r.status_code == 302
    with app.app_context():
        d = Documento.query.order_by(Documento.id.desc()).first()
        doc = Docx(f"{app.config['UPLOAD_FOLDER']}/{d.socio_id}/{d.archivo}")
        assert doc.paragraphs[0].text.startswith("Señor PEREZ JUAN, saldo $ 10,000.00")
        assert len(doc.tables) == 1
    # Campo inexistente: se avisa
    r = c.post("/modelos/nuevo", data={"nombre": "X", "tipo": "correo", "asunto": "Hola", "contenido": "{{nombr}}"},
               follow_redirects=True)
    assert "{{nombr}}" in r.get_data(as_text=True)
    # Correo al socio: vista previa con datos y envío
    r = c.get(f"/socio/{socio_id}/correo?modelo_id={correo_id}")
    assert "PEREZ JUAN" in r.get_data(as_text=True)
    r = c.post(f"/socio/{socio_id}/correo", data={"operacion_id": op_id, "para": "juan@correo.com",
                                                   "guardar_email": "1", "asunto": "Recordatorio",
                                                   "cuerpo": "Hola Juan"}, follow_redirects=True)
    assert "Correo enviado" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Socio, socio_id).email == "juan@correo.com"
        assert Gestion.query.filter_by(tipo="Correo electrónico", resultado="Notificación enviada").count() == 1
    # Envío masivo desde Seguimiento (no repite el mismo día)
    r = c.post("/seguimiento/notificar?vista=todos", data={"modelo_id": correo_id}, follow_redirects=True)
    assert "1 correo(s) enviado(s)" in r.get_data(as_text=True)
    r = c.post("/seguimiento/notificar?vista=todos", data={"modelo_id": correo_id}, follow_redirects=True)
    assert "ya lo habían recibido hoy" in r.get_data(as_text=True)
    with app.app_context():
        assert EnvioCorreo.query.filter_by(tipo="socio", estado="enviado").count() == 2
    for url in ("/modelos", f"/modelos/{acta_id}", f"/modelos/{acta_id}/word", f"/socio/{socio_id}", "/seguimiento"):
        assert c.get(url).status_code == 200, url
    login(c, "g1")
    assert c.get("/modelos/nuevo").status_code == 403


def test_reclamos_aviso_y_lo_establecido(app):
    """Reclamo = aviso con lo establecido para todos (decisión de José, 20-12-2026). Solo el administrador lo crea o
    cambia; las reglas frenan gestiones, acuerdos, avisos y demandas; el acuerdo del reclamo va aparte del CRM."""
    from crm.models import AcuerdoReclamo, Notificacion, Reclamo, ReclamoNovedad, ReclamoRecordatorio

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40),
              ("0402222222", "LOPEZ ANA", "OP2", "Matriz", 500, 10)])
    with app.app_context():
        op = Operacion.query.filter_by(numero="OP1").one()
        op_id, socio_id, resp = op.id, op.socio_id, op.asignado_a.usuario
        op.socio.email = "socio@correo.com"
        db.session.commit()
    # Sin lo establecido no se guarda
    c.post(f"/socio/{socio_id}/reclamo", data={"causa": "Suplantación de identidad", "regla": "suspendida"})
    with app.app_context():
        assert Reclamo.query.count() == 0
    r = c.post(f"/socio/{socio_id}/reclamo", data={
        "tipo": "reclamo", "causa": "Suplantación de identidad", "origen": "Superintendencia (SEPS)",
        "numero_tramite": "SEPS-1", "motivo": "El socio niega haber firmado el crédito", "regla": "suspendida",
        "estado": "en_tramite", "instrucciones": "No cobrar la operación hasta la resolución"}, follow_redirects=True)
    texto = r.get_data(as_text=True)
    assert "Suplantación de identidad" in texto and "No cobrar la operación hasta la resolución" in texto
    with app.app_context():
        rec = Reclamo.query.one()
        rid = rec.id
        assert rec.regla_efectiva == "suspendida" and rec.estado_efectivo == "en_tramite"
        assert Gestion.query.count() == 0  # no se mezcla con las gestiones del asesor
        assert ReclamoNovedad.query.count() == 1
    # La ficha muestra el aviso a todos y el líder no puede crearlo
    login(c, "sup")
    assert "Cobranza suspendida" in c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert c.post(f"/socio/{socio_id}/reclamo", data={"causa": "Otro"}).status_code == 403
    assert c.get("/reclamos").status_code == 200
    # El responsable ve el detalle, no puede gestionar ni acordar, pero sí agrega novedades
    login(c, resp)
    texto = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "El socio niega haber firmado el crédito" in texto and "cobranza suspendida" in texto
    assert c.get(f"/reclamo/{rid}").status_code == 200
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular",
                                   "tipo": "Llamada telefónica", "observacion": "x"})
    c.post(f"/reclamo/{rid}/novedad", data={"texto": "El socio llamó; se le derivó a reclamos"})
    with app.app_context():
        assert Gestion.query.filter_by(operacion_id=op_id).count() == 0
        assert ReclamoNovedad.query.filter_by(texto="El socio llamó; se le derivó a reclamos").count() == 1
    assert c.post(f"/reclamo/{rid}", data={"causa": "Otro"}).status_code == 403
    # «Solo según lo establecido»: se gestiona, pero no hay acuerdos normales
    login(c, "admin")
    c.post(f"/reclamo/{rid}", data={"causa": "Suplantación de identidad", "regla": "segun_establecido",
                                    "numero_tramite": "SEPS-1",
                                    "estado": "con_acuerdo", "instrucciones": "Cobrar solo según el acuerdo del reclamo"})
    login(c, resp)
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular",
                                   "tipo": "Llamada telefónica", "observacion": "x", "leido_reclamo": "1"})
    h = hoy()
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acuerdo", "modo_plan": "personalizado",
                                   "plan_fecha": [(h + timedelta(days=5)).isoformat()], "plan_valor": ["800"],
                                   "plan_desc": ["Cuota"]})
    with app.app_context():
        assert Gestion.query.filter_by(operacion_id=op_id, tipo="Llamada telefónica").count() == 1
        assert Acuerdo.query.count() == 0
        assert ReclamoNovedad.query.filter(ReclamoNovedad.texto.like("Cambió%regla%")).count() == 1
        from crm.reclamos import bloqueo_demanda, frena_automaticos
        op = db.session.get(Operacion, op_id)
        assert frena_automaticos(op) and bloqueo_demanda(op)
    # Acuerdo del reclamo, aparte de los saldos del CRM, con cuotas iguales
    login(c, "admin")
    c.post(f"/reclamo/{rid}/acuerdo", data={"tipo": "acuerdo_pago", "descripcion": "Paga 2 cuotas sin mora",
                                            "monto_acordado": "600", "modo_cuotas": "iguales", "numero_cuotas": "2",
                                            "fecha_primera_cuota": (h + timedelta(days=3)).isoformat(),
                                            "avisar_socio": "1"})
    with app.app_context():
        a = AcuerdoReclamo.query.one()
        assert len(a.cuotas) == 2 and a.saldo_crm == 10000 and a.diferencia_crm == 9400
        assert db.session.get(Operacion, op_id).saldo_total == 10000  # el CRM no cambia
        from crm.reclamos import enviar_avisos
        res = enviar_avisos(h)
        assert res["socios"] >= 1
        assert Notificacion.query.filter(Notificacion.tipo == "reclamo_cuota").count() >= 1
        cuota_id = a.cuotas[0].id
    c.post(f"/reclamo/acuerdo/{a.id}/pago", data={"cuota_id": cuota_id, "valor": "300"})
    with app.app_context():
        assert AcuerdoReclamo.query.one().total_pagado == 300
    # Recordatorio para el responsable: aparece en sus alertas y lo marca como hecho
    with app.app_context():
        uid = User.query.filter_by(usuario=resp).one().id
    c.post(f"/reclamo/{rid}/recordatorio", data={"texto": "Llamar al socio", "fecha": h.isoformat(), "hora": "10:00",
                                                 "para_id": uid})
    login(c, resp)
    assert "Llamar al socio" in c.get("/alertas").get_data(as_text=True)
    with app.app_context():
        rec_id = ReclamoRecordatorio.query.one().id
    c.post(f"/reclamo/recordatorio/{rec_id}/hecho", data={"nota": "Contestó"})
    with app.app_context():
        assert ReclamoRecordatorio.query.one().hecho
    # Tablero y Excel con filtros por mes, año y día
    login(c, "admin")
    assert "SEPS-1" in c.get("/reclamos").get_data(as_text=True)
    for filtro in ({"mes": f"{h.year}-{h.month:02d}"}, {"anio": str(h.year)}, {"dia": h.isoformat()},
                   {"regla": "segun_establecido"}):
        assert "PEREZ JUAN" in c.get("/reclamos", query_string=filtro).get_data(as_text=True), filtro
    assert "PEREZ JUAN" not in c.get("/reclamos", query_string={"anio": str(h.year - 1)}).get_data(as_text=True)
    r = c.get("/reclamos/exportar")
    wb = load_workbook(BytesIO(r.data))
    assert {"Resumen", "Reclamos", "Acuerdos del reclamo", "Cuotas", "Novedades", "Recordatorios"} <= set(wb.sheetnames)
    # Atendido: exige el comentario de la causa; no se recomienda gestionar (sin avisos automáticos, sin bloqueo)
    c.post(f"/reclamo/{rid}", data={"causa": "Suplantación de identidad", "estado": "atendido_sin_resolucion",
                                    "instrucciones": "No gestionar"})
    with app.app_context():
        assert db.session.get(Reclamo, rid).estado_efectivo == "con_acuerdo"
    c.post(f"/reclamo/{rid}", data={"causa": "Suplantación de identidad", "estado": "atendido_sin_resolucion",
                                    "instrucciones": "No gestionar", "comentario_cierre": "Se entregó la explicación"})
    with app.app_context():
        r_ = db.session.get(Reclamo, rid)
        op = db.session.get(Operacion, op_id)
        assert r_.regla_efectiva == "no_recomendado" and frena_automaticos(op) and not bloqueo_demanda(op)
    assert "Se entregó la explicación" in c.get(f"/socio/{socio_id}").get_data(as_text=True)
    # Improcedente: la cobranza sigue normal y queda en el historial
    c.post(f"/reclamo/{rid}", data={"causa": "Suplantación de identidad", "estado": "improcedente",
                                    "instrucciones": "Reclamo atendido", "comentario_cierre": "Firma verificada"})
    with app.app_context():
        op = db.session.get(Operacion, op_id)
        assert not frena_automaticos(op) and db.session.get(Reclamo, rid).cerrado
    texto = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Resultado del reclamo: Improcedente" in texto and "aviso-reclamo-" not in texto
    login(c, resp)
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acuerdo", "modo_plan": "personalizado",
                                   "plan_fecha": [(h + timedelta(days=5)).isoformat()], "plan_valor": ["800"],
                                   "plan_desc": ["Cuota"]})
    with app.app_context():
        assert Acuerdo.query.count() == 1


def test_reclamo_version_anterior_mantiene_su_regla(app):
    from crm.models import Reclamo, Socio

    with app.app_context():
        s = Socio(cedula="0401234567", nombre="X")
        db.session.add(s)
        db.session.flush()
        r1 = Reclamo(socio_id=s.id, calificacion="fundado", solo_administracion=True)
        r2 = Reclamo(socio_id=s.id, calificacion="infundado", solo_administracion=True)
        r3 = Reclamo(socio_id=s.id, calificacion="fundado")
        assert (r1.regla_efectiva, r2.regla_efectiva, r3.regla_efectiva) == ("suspendida", "precaucion",
                                                                             "segun_establecido")


def test_movil_gps_foto_y_api_de_gestiones(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    # Aplicación instalable
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.get_json()["display"] == "standalone"
    assert "serviceWorker" in c.get("/").get_data(as_text=True)
    assert c.get("/sw.js").mimetype == "application/javascript"
    assert c.get("/sin-conexion").status_code == 200 and c.get("/instalar").status_code == 200
    with app.app_context():
        op = Operacion.query.one()
        op_id, socio_id = op.id, op.socio_id
        key, token = ApiKey.generar("pruebas")
        db.session.add(key)
        db.session.commit()
    # Gestión de campo con GPS y foto
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular", "tipo": "Visita domiciliaria",
                                   "resultado": "Promesa de pago", "observacion": "Visita", "latitud": "-2.900128",
                                   "longitud": "-79.004531", "movil": "1",
                                   "foto": (BytesIO(b"\xff\xd8\xff\xe0foto"), "visita.jpg")},
           content_type="multipart/form-data")
    with app.app_context():
        from crm.models import Documento
        g = Gestion.query.filter_by(tipo="Visita domiciliaria").one()
        assert g.latitud == -2.900128 and g.origen == "movil" and "google.com/maps" in g.mapa_url
        assert Documento.query.filter_by(tipo="Fotografía de visita").count() == 1
    assert "Ver ubicación" in c.get(f"/socio/{socio_id}").get_data(as_text=True)
    # Otro sistema registra una gestión por API
    h = {"X-API-Key": token}
    r = c.post("/api/v1/gestiones", json={"numero_operacion": "OP1", "tipo": "Mensaje de WhatsApp",
                                          "resultado": "Contactado - sin compromiso", "observacion": "bot"}, headers=h)
    assert r.status_code == 201 and r.get_json()["gestion"]["origen"] == "api"
    assert c.post("/api/v1/gestiones", json={"numero_operacion": "NO"}, headers=h).status_code == 404
    assert c.get("/api/v1/reclamos", headers=h).get_json() == {"reclamos": []}
    assert "reclamos" in c.get("/api/v1/socios/0401234567", headers=h).get_json()


def test_registro_manual_y_union_con_carga(app):
    from crm.models import Socio

    c = app.test_client()
    login(c, "g1")
    # Obligatorios: cédula válida y nombres
    r = c.post("/socio/nuevo", data={"cedula": "0401234567", "nombre": "x"}, follow_redirects=True)
    assert "no es válida" in r.get_data(as_text=True)
    r = c.post("/socio/nuevo", data={"cedula": "1710034065", "nombre": "Mora Ruiz Carla", "celular": "0991112222",
                                     "direccion": "Calle A y B", "saldo_total": "3000"}, follow_redirects=True)
    texto = r.get_data(as_text=True)
    assert "Socio registrado" in texto and "MORA RUIZ CARLA" in texto and "provisional" in texto
    with app.app_context():
        op = Operacion.query.one()
        assert op.provisional and op.numero.startswith("PROV-1710034065") and op.asignado_a.usuario == "g1"
        op_id = op.id
    # Acuerdo con condonación (deuda 3000, acordado 2000)
    h = hoy()
    c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acta", "modo_plan": "personalizado",
                                   "plan_fecha": [(h + timedelta(days=10)).isoformat()], "plan_valor": ["2000"],
                                   "plan_desc": ["Cuota"], "deuda_original": "3000",
                                   "motivo_condonacion": "intereses de mora"})
    with app.app_context():
        a = Acuerdo.query.one()
        assert float(a.valor_condonado) == 1000 and float(a.deuda_original) == 3000
    # Carga masiva completa: une el caso, completa vacíos y respeta lo manual y el acuerdo
    login(c, "admin")
    subir(c, [("1710034065", "MORA R CARLA DEL CORE", "OP-REAL-9", "Matriz", 3500, 70, "Dir del core", "core@correo.com"),
              ("0402222222", "LOPEZ ANA", "OP2", "Matriz", 500, 10, "", "")],
          encabezado=("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo total", "Días mora", "Dirección",
                      "Email"))
    with app.app_context():
        op = db.session.get(Operacion, op_id)
        s = db.session.get(Socio, op.socio_id)
        assert op.numero == "OP-REAL-9" and not op.provisional and op.estado == "activa"
        assert float(op.saldo_total) == 3500 and op.asignado_a.usuario == "g1"
        assert s.nombre == "MORA RUIZ CARLA" and s.direccion == "Calle A y B" and s.email == "core@correo.com"
        a = Acuerdo.query.one()
        assert a.estado == "vigente" and float(a.monto_total) == 2000 and float(a.valor_condonado) == 1000
        assert Operacion.query.count() == 2
    # Un caso manual que aún no llega del core no se retira en la carga completa
    login(c, "g1")
    c.post("/socio/nuevo", data={"cedula": "1710034065001", "nombre": "Empresa X"})
    login(c, "admin")
    subir(c, [("0402222222", "LOPEZ ANA", "OP2", "Matriz", 500, 10)])
    with app.app_context():
        assert Operacion.query.filter(Operacion.numero.like("PROV-%")).one().estado == "activa"
    # Completar datos
    with app.app_context():
        sid = Socio.query.filter_by(cedula="1710034065001").one().id
    login(c, "g1")
    r = c.post(f"/socio/{sid}/completar", data={"nombre": "EMPRESA X S.A.", "numero_operacion": "OP-77",
                                                "email": "x@x.com"}, follow_redirects=True)
    assert "Datos completados" in r.get_data(as_text=True)
    with app.app_context():
        assert Operacion.query.filter_by(numero="OP-77").one().provisional is False



def test_acta_con_procurador_pide_datos_y_pega_tablas(app):
    from docx import Document as Docx

    from crm.models import Configuracion, Documento, Plantilla

    c = app.test_client()
    login(c, "admin")
    subir(c, [("1710034065", "GARCIA PAZ ANA", "OP1", "Matriz", 12000, 60)])
    r = c.post("/admin/institucion", data={"institucion": "Cooperativa Demo Ltda.", "procurador_nombre": "PROCURADOR DEMO",
                                           "procurador_titulo": "Ab.", "ciudad": "Quito"}, follow_redirects=True)
    assert "Datos de la institución guardados" in r.get_data(as_text=True)
    with app.app_context():
        assert Configuracion.valores()["institucion"] == "Cooperativa Demo Ltda."
        op_id = Operacion.query.one().id
        mid = Plantilla.query.filter(Plantilla.nombre.like("Acta transaccional con procurador%")).one().id
    h = hoy()
    r = c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acta", "modo_plan": "personalizado",
                                       "plan_fecha": [(h + timedelta(days=10)).isoformat()], "plan_valor": ["6346.81"],
                                       "plan_desc": ["Cuota"], "deuda_original": "11327.75", "modelo_doc": mid})
    assert "/generar?" in r.headers["Location"]
    pagina = c.get(r.headers["Location"]).get_data(as_text=True)
    assert "Antecedentes" in pagina and "Estado civil del socio" in pagina
    with app.app_context():
        aid = Acuerdo.query.one().id
    r = c.post(f"/operacion/{op_id}/generar", data={
        "modelo_id": mid, "acuerdo_id": aid, "completado": "1", "campo_tratamiento_socio": "la señora",
        "campo_estado_civil_socio": "casada", "campo_edad_socio": "39", "campo_ocupacion_socio": "Docente",
        "campo_antecedentes": "1.1. Primer antecedente.\n1.2. Segundo antecedente.",
        "campo_controversia": "2.1. La socia reclama.",
        "campo_liquidacion": "Cuota\tFecha\tTotal\n46\t22/05/2026\t$1.123,46\nTOTAL\t\t$1.123,46",
        "campo_condiciones_especiales": "", "campo_forma_de_pago_detalle": ""})
    assert "descargar_doc=" in r.headers["Location"]
    with app.app_context():
        d = Documento.query.one()
        doc = Docx(f"{app.config['UPLOAD_FOLDER']}/{d.socio_id}/{d.archivo}")
        texto = "\n".join(p.text for p in doc.paragraphs)
        assert "Cooperativa Demo Ltda." in texto and "Ab. PROCURADOR DEMO" in texto and "la señora GARCIA PAZ ANA" in texto
        assert "1.2. Segundo antecedente." in texto and "{{" not in texto
        assert "ONCE MIL TRESCIENTOS VEINTISIETE CON 75/100" in texto  # deuda reconocida en letras
        assert "del año dos mil veintiséis" in texto or "del año dos mil" in texto
        assert len(doc.tables) == 2  # liquidación pegada + tabla de pagos
        assert doc.tables[0].rows[1].cells[2].text == "$1.123,46"


def _entidades_de_prueba(tmp_path, monkeypatch, hash_creador=None):
    import json

    from crm.entidades import crear_aplicaciones, leer_entidades

    if hash_creador:
        monkeypatch.setenv("CRM_CREADOR_CLAVE_HASH", hash_creador)
    else:
        monkeypatch.delenv("CRM_CREADOR_CLAVE_HASH", raising=False)
    monkeypatch.delenv("CRM_CREADOR_DOMINIO", raising=False)
    ruta = tmp_path / "entidades.json"
    ruta.write_text(json.dumps({"entidades": [
        {"clave": "uno9", "nombre": "Coop Uno"},
        {"clave": "dos7", "nombre": "Coop Dos"},
        {"clave": "tres5", "nombre": "Coop Tres", "dominio": "crm.coop-c.test"}]}), encoding="utf-8")

    class Base(TestConfig):
        TESTING = True

    entidades = leer_entidades(str(ruta))
    for e in entidades:  # bases en memoria y carpetas temporales para la prueba
        e["config"] = {"DATABASE_URL": "sqlite://", "UPLOAD_FOLDER": str(tmp_path / e["clave"])}
    wsgi, apps = crear_aplicaciones(entidades, Base)
    for clave, a in apps.items():
        with a.app_context():
            cargar_catalogos()
            u = User(usuario="jose", nombre=f"JOSE {clave}", rol="admin", debe_cambiar_clave=False)
            u.set_password(f"clave-{clave}-123")
            db.session.add(u)
            db.session.commit()
    return wsgi, apps


def test_varias_entidades_con_informacion_separada(tmp_path, monkeypatch):
    from werkzeug.test import Client

    wsgi, apps = _entidades_de_prueba(tmp_path, monkeypatch)
    c = Client(wsgi)
    # La dirección principal no revela ninguna entidad
    for ruta in ("/", "/cualquier-cosa", "/creador/"):
        texto = c.get(ruta).get_data(as_text=True)
        assert "Coop Uno" not in texto and "uno9" not in texto and "dos7" not in texto
    # Entra a la entidad A y carga cartera
    r = c.post("/uno9/ingresar", data={"usuario": "jose", "clave": "clave-uno9-123"})
    assert r.status_code == 302
    cookie = r.headers["Set-Cookie"]
    assert "Path=/uno9/" in cookie and "dos7" not in cookie  # la cookie solo viaja a su entidad
    r = c.post("/uno9/cargas", data={"tipo_cartera": "extrajudicial", "modo": "completa",
                                      "archivo": (excel([("0401234567", "SOCIO DE A", "OP-A", "Matriz", 100, 5)]),
                                                  "c.xlsx")}, content_type="multipart/form-data")
    with apps["uno9"].app_context():
        assert Operacion.query.count() == 1
    with apps["dos7"].app_context():
        assert Operacion.query.count() == 0  # la otra entidad no ve nada
    # Dentro de A no hay ningún enlace ni mención a otras entidades
    inicio_a = c.get("/uno9/").get_data(as_text=True)
    assert "Coop Dos" not in inicio_a and "dos7" not in inicio_a and "Cambiar de entidad" not in inicio_a
    # La sesión de A no sirve en B, y la clave de A no abre B
    assert c.get("/dos7/").status_code == 302
    assert c.post("/dos7/ingresar", data={"usuario": "jose", "clave": "clave-uno9-123"}).status_code != 302
    assert c.post("/dos7/ingresar", data={"usuario": "jose", "clave": "clave-dos7-123"}).status_code == 302
    assert "SOCIO DE A" not in c.get("/dos7/buscar?q=SOCIO").get_data(as_text=True)
    assert c.get("/uno9/").status_code == 200 and c.get("/dos7/").status_code == 200
    assert c.get("/dos7/manifest.webmanifest").get_json()["scope"] == "/dos7/"
    # La entidad con dominio propio solo responde en su dominio, y no por ruta
    assert c.get("/tres5/").status_code == 404
    d = Client(wsgi)
    r = d.get("/", base_url="http://crm.coop-c.test/")
    assert r.status_code == 302 and "/ingresar" in r.headers["Location"]
    assert d.get("/uno9/", base_url="http://crm.coop-c.test/").status_code == 404
    r = d.post("/ingresar", base_url="http://crm.coop-c.test/", data={"usuario": "jose", "clave": "clave-tres5-123"})
    assert r.status_code == 302 and "Path=/;" in r.headers["Set-Cookie"] + ";"
    assert "Coop Tres" in d.get("/", base_url="http://crm.coop-c.test/").get_data(as_text=True)


def test_consola_del_creador(tmp_path, monkeypatch):
    import re

    from werkzeug.security import generate_password_hash
    from werkzeug.test import Client

    wsgi, apps = _entidades_de_prueba(tmp_path, monkeypatch, generate_password_hash("clave-del-creador-123"))
    c = Client(wsgi)
    assert c.get("/creador/").status_code == 302
    assert "incorrecta" in c.post("/creador/ingresar", data={"clave": "otra"}).get_data(as_text=True)
    assert c.post("/creador/ingresar", data={"clave": "clave-del-creador-123"}).status_code == 302
    html = c.get("/creador/").get_data(as_text=True)
    assert "Entidades que usan el CRM en este servidor: 3" in html
    assert "Coop Uno" in html and "Coop Dos" in html and "https://crm.coop-c.test/" in html
    csrf = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
    # Sin el token no se puede crear nada
    assert c.post("/creador/entidad/dos7/administrador", data={"usuario": "adm"}).status_code == 400
    r = c.post("/creador/entidad/dos7/administrador", data={"_csrf": csrf, "usuario": "Admin.B", "nombre": "Admin B"})
    assert r.status_code == 302
    html = c.get("/creador/").get_data(as_text=True)
    clave = re.search(r"clave temporal <code>([^<]+)</code>", html).group(1)
    with apps["dos7"].app_context():
        u = User.query.filter_by(usuario="admin.b").one()
        assert u.rol == "admin" and u.debe_cambiar_clave and u.check_password(clave)
    with apps["uno9"].app_context():
        assert User.query.filter_by(usuario="admin.b").count() == 0
    # El administrador nuevo entra solo a su entidad y no ve la consola
    e = Client(wsgi)
    assert e.post("/dos7/ingresar", data={"usuario": "admin.b", "clave": clave}).status_code == 302
    assert e.post("/uno9/ingresar", data={"usuario": "admin.b", "clave": clave}).status_code != 302
    assert "Coop Uno" not in e.get("/creador/", follow_redirects=True).get_data(as_text=True)
    # Bloqueo por intentos fallidos
    f = Client(wsgi)
    for _ in range(5):
        f.post("/creador/ingresar", data={"clave": "x"})
    assert "Demasiados intentos" in f.post("/creador/ingresar",
                                           data={"clave": "clave-del-creador-123"}).get_data(as_text=True)


def test_dominio_propio_detras_de_proxy(tmp_path, monkeypatch):
    from werkzeug.middleware.proxy_fix import ProxyFix
    from werkzeug.test import Client

    wsgi, _ = _entidades_de_prueba(tmp_path, monkeypatch)
    c = Client(ProxyFix(wsgi, x_for=1, x_proto=1, x_host=1))
    cab = {"X-Forwarded-Host": "crm.coop-tres.test".replace("coop-tres", "coop-c"), "X-Forwarded-Proto": "https"}
    r = c.get("/ingresar", headers=cab, base_url="http://127.0.0.1:8000/")
    assert r.status_code == 200 and "Coop Tres" in r.get_data(as_text=True)
    r = c.get("/", headers=cab, base_url="http://127.0.0.1:8000/")
    assert r.headers["Location"].startswith(("https://crm.coop-c.test/", "/ingresar"))


def test_consola_del_creador_desactivada_sin_clave(tmp_path, monkeypatch):
    from werkzeug.test import Client

    wsgi, _ = _entidades_de_prueba(tmp_path, monkeypatch)
    r = Client(wsgi).post("/creador/ingresar", data={"clave": "x"})
    assert r.status_code in (404, 405)


def test_logo_de_la_entidad(app):
    import os

    c = app.test_client()
    assert c.get("/admin/logo").status_code == 404
    assert "logo-abogado.png" in c.get("/ingresar").get_data(as_text=True)
    login(c, "admin")
    ruta = os.path.join(os.path.dirname(__file__), "..", "crm", "static", "iconos", "icono-192.png")
    with open(ruta, "rb") as fh:
        c.post("/admin/institucion", data={"logo": (BytesIO(fh.read()), "logo.png")}, content_type="multipart/form-data")
    c.get("/salir")
    pagina = c.get("/ingresar").get_data(as_text=True)
    assert "/admin/logo" in pagina and c.get("/admin/logo").status_code == 200


def test_etapas_procesales_por_proceso_y_agregadas_por_usuarios(app):
    from crm.models import Catalogo
    from crm.seed import cargar_etapas_procesales
    with app.app_context():
        etapas = {e.valor: e for e in Catalogo.etapas()}
        assert etapas["Copias para citar"].categoria == "comun"
        cats = {e.categoria for e in etapas.values()}
        assert {"comun", "ejecutivo", "monitorio", "ordinario", "ejecucion"} <= cats
        # Migración: una etapa vieja sin categoría pasa a "comun"; la carga es idempotente
        db.session.add(Catalogo(grupo="estado_procesal", valor="Etapa antigua", orden=999))
        db.session.commit()
        total = Catalogo.query.filter_by(grupo="estado_procesal").count()
        cargar_etapas_procesales()
        cargar_etapas_procesales()
        assert Catalogo.query.filter_by(grupo="estado_procesal").count() == total
        assert Catalogo.query.filter_by(valor="Etapa antigua").one().categoria == "comun"

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPJ", "Matriz", 1400, 200, "Juicio monitorio")], tipo="judicial",
          encabezado=("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo total", "Días mora", "Tipo de proceso"))
    with app.app_context():
        op = Operacion.query.filter_by(numero="OPJ").one()
        assert op.tipo_proceso == "monitorio"
        op_id, socio_id, abogado = op.id, op.socio_id, op.asignado_a.usuario

    # El abogado agrega una etapa que no está en la lista desde la gestión
    login(c, abogado)
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert 'data-cat="monitorio"' in html and "__nueva__" in html
    # El procedimiento ya guardado (monitorio) no se cambia sin confirmación y motivo
    r = c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "judicial", "tipo_proceso": "ejecutivo",
                                       "estado_procesal": "__nueva__", "nueva_etapa": "  Oficio al  registrador ",
                                       "observacion": "Se pidió oficio"}, follow_redirects=True)
    assert "Corregir datos del juicio" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Operacion, op_id).tipo_proceso == "monitorio"
        assert not Catalogo.query.filter_by(grupo="estado_procesal", valor="Oficio al registrador").first()
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "judicial", "tipo_proceso": "ejecutivo",
                                   "estado_procesal": "__nueva__", "nueva_etapa": "  Oficio al  registrador ",
                                   "observacion": "Se pidió oficio", "confirmar_cambio_juicio": "1",
                                   "motivo_cambio_juicio": "El core lo clasificó mal"})
    with app.app_context():
        from crm.models import CambioJuicio
        cj = CambioJuicio.query.filter_by(operacion_id=op_id).one()
        assert (cj.campo, cj.anterior, cj.nuevo) == ("tipo_proceso", "monitorio", "ejecutivo")
        nueva = Catalogo.query.filter_by(grupo="estado_procesal", valor="Oficio al registrador").one()
        assert nueva.categoria == "ejecutivo" and nueva.creado_por.usuario == abogado
        op = db.session.get(Operacion, op_id)
        assert op.estado_procesal == "Oficio al registrador" and op.tipo_proceso == "ejecutivo"
    # Repetirla (en otras mayúsculas) no la duplica
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "judicial", "tipo_proceso": "ejecutivo",
                                   "estado_procesal": "__nueva__", "nueva_etapa": "OFICIO AL REGISTRADOR"})
    with app.app_context():
        assert Catalogo.query.filter(db.func.lower(Catalogo.valor) == "oficio al registrador").count() == 1
    # Sin nombre no se registra
    r = c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "judicial",
                                       "estado_procesal": "__nueva__", "nueva_etapa": ""}, follow_redirects=True)
    assert "nombre de la nueva etapa" in r.get_data(as_text=True)

    # El administrador agrega una etapa con su tipo de proceso y nota
    login(c, "admin")
    c.post("/admin/catalogos", data={"accion": "agregar", "grupo": "estado_procesal", "valor": "Razón de no pago",
                                     "categoria": "monitorio", "nota": "Práctica"})
    with app.app_context():
        e = Catalogo.query.filter_by(valor="Razón de no pago").one()
        assert (e.categoria, e.nota, e.creado_por.usuario) == ("monitorio", "Práctica", "admin")
    html = c.get("/admin/catalogos").get_data(as_text=True)
    assert "Agregada por" in html and "Monitorio" in html


def test_norma_de_contacto_e_informe_seps(app):
    from datetime import datetime

    from docx import Document

    from crm.cumplimiento import evaluar_historial, feriados_sugeridos, problemas_de_horario
    from crm.models import Auditoria, Configuracion, Socio

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPN", "Matriz", 900, 40)])
    with app.app_context():
        op = Operacion.query.filter_by(numero="OPN").one()
        op_id, socio_id, resp = op.id, op.socio_id, op.asignado_a.usuario
        # Reglas por defecto (LODC art. 49): lunes a viernes 07:00-20:00, una por día y medio
        for k in ("cumplimiento_dias", "cumplimiento_desde", "cumplimiento_hasta", "cumplimiento_maximo_diario"):
            db.session.delete(db.session.get(Configuracion, k))
        db.session.add(Configuracion(clave="cumplimiento_feriados", valor="2026-12-25 Navidad"))
        db.session.commit()
        assert problemas_de_horario(datetime(2026, 12, 7, 10, 0)) == []  # lunes
        assert "sábado" in problemas_de_horario(datetime(2026, 12, 5, 10, 0))[0]
        assert "horario" in problemas_de_horario(datetime(2026, 12, 7, 21, 0))[0]
        assert "feriado" in problemas_de_horario(datetime(2026, 12, 25, 10, 0))[0]
        assert feriados_sugeridos(2027)[datetime(2027, 3, 26).date()] == "Viernes Santo"

    login(c, resp)
    base = {"operacion_id": op_id, "categoria": "prejudicial", "tipo": "Llamada telefónica", "resultado": "No contesta"}
    # Sin indicar con quién se habló, no se registra
    r = c.post("/gestion/nueva", data={**base, "fecha_contacto": "2026-12-07T10:00"}, follow_redirects=True)
    assert "con quién se habló" in r.get_data(as_text=True)
    # Lunes 10:00: se registra
    c.post("/gestion/nueva", data={**base, "interlocutor": "nadie", "fecha_contacto": "2026-12-07T10:00"})
    # Segunda llamada el mismo día: bloqueada; por WhatsApp sí se puede
    r = c.post("/gestion/nueva", data={**base, "interlocutor": "titular", "fecha_contacto": "2026-12-07T15:00"},
               follow_redirects=True)
    assert "Ya hubo 1 gestión" in r.get_data(as_text=True)
    c.post("/gestion/nueva", data={**base, "tipo": "Mensaje de WhatsApp", "interlocutor": "titular",
                                   "fecha_contacto": "2026-12-07T15:00"})
    # Sábado: bloqueada. Con un tercero no se negocia
    r = c.post("/gestion/nueva", data={**base, "interlocutor": "titular", "fecha_contacto": "2026-12-05T10:00"},
               follow_redirects=True)
    assert "sábado" in r.get_data(as_text=True)
    r = c.post("/gestion/nueva", data={**base, "interlocutor": "tercero", "resultado": "Promesa de pago",
                                       "fecha_contacto": "2026-12-08T10:00"}, follow_redirects=True)
    assert "tercero" in r.get_data(as_text=True)
    # El socio llamó por su cuenta el sábado: se registra sin observación
    c.post("/gestion/nueva", data={**base, "interlocutor": "titular", "iniciativa_socio": "1",
                                   "resultado": "Promesa de pago", "fecha_contacto": "2026-12-05T10:00"})
    # Modo «avisar»: se registra con justificación
    with app.app_context():
        db.session.add(Configuracion(clave="cumplimiento_modo", valor="avisar"))
        db.session.commit()
    r = c.post("/gestion/nueva", data={**base, "interlocutor": "titular", "fecha_contacto": "2026-12-07T21:30"},
               follow_redirects=True)
    assert "Escriba la justificación" in r.get_data(as_text=True)
    c.post("/gestion/nueva", data={**base, "tipo": "Correo electrónico", "interlocutor": "titular",
                                   "fecha_contacto": "2026-12-07T21:30", "justificacion": "El socio pidió que le escriban de noche"})
    with app.app_context():
        gs = Gestion.query.filter_by(socio_id=socio_id).order_by(Gestion.id).all()
        assert [g.medio for g in gs] == ["llamada", "mensaje", "llamada", "correo"]
        assert gs[2].cumplimiento.startswith("Contacto iniciado")
        assert "Justificación: El socio pidió" in gs[3].cumplimiento
        assert all(not v for k, v in evaluar_historial(gs[:3]).items())

    # El socio pide no ser contactado por correo: no se le envían correos
    c.post(f"/socio/{socio_id}/medios", data={"no_contactar": ["correo"], "motivo": "Oficio del socio"})
    with app.app_context():
        assert db.session.get(Socio, socio_id).no_contactar == "correo"
        db.session.merge(Configuracion(clave="cumplimiento_modo", valor="bloquear"))
        db.session.commit()
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "No contactar por: Correo electrónico" in html
    r = c.post("/gestion/nueva", data={**base, "tipo": "Correo electrónico", "interlocutor": "titular",
                                       "fecha_contacto": "2026-12-04T10:00"}, follow_redirects=True)
    assert "pidió no ser contactado" in r.get_data(as_text=True)

    # Informe para la SEPS (solo administración y líderes) y bitácora de accesos
    assert c.get(f"/socio/{socio_id}/informe-seps").status_code == 403
    login(c, "sup")
    r = c.get(f"/socio/{socio_id}/informe-seps")
    assert r.status_code == 200
    doc = Document(BytesIO(r.data))
    texto = "\n".join(p.text for p in doc.paragraphs) + "\n".join(
        cel.text for t in doc.tables for fila in t.rows for cel in fila.cells)
    assert "PEREZ JUAN" in texto and "Ley Orgánica de Defensa del Consumidor, art. 49" in texto
    assert "Contacto iniciado por el socio" in texto and "Justificación: El socio pidió" in texto
    assert "Correo electrónico" in texto and "Dentro de la norma" in texto
    r = c.get(f"/socio/{socio_id}/informe-seps?formato=xlsx")
    wb = load_workbook(BytesIO(r.data))
    assert wb["Gestiones"].max_row == 5 and "Cumplimiento" in wb["Gestiones"]["O1"].value
    with app.app_context():
        acciones = {a.accion for a in Auditoria.query.all()}
        assert {"Consulta de ficha", "Informe de gestiones para la SEPS", "Exportación a Excel",
                "Medios de contacto del socio"} <= acciones


def test_bloqueo_por_intentos_y_respaldo(app, tmp_path, monkeypatch):
    c = app.test_client()
    for _ in range(5):
        c.post("/ingresar", data={"usuario": "g1", "clave": "mala"})
    r = c.post("/ingresar", data={"usuario": "g1", "clave": "clave12345"})
    assert r.status_code == 429 and "bloqueado" in r.get_data(as_text=True)
    with app.app_context():
        u = User.query.filter_by(usuario="g1").one()
        assert u.bloqueado_hasta is not None
        u.bloqueado_hasta = None
        db.session.commit()
    login(c, "g1")

    import sqlite3

    from crm.respaldos import respaldar
    monkeypatch.setenv("CRM_CARPETA_RESPALDOS", str(tmp_path / "resp"))
    dbfile = tmp_path / "base.db"
    sqlite3.connect(dbfile).execute("create table t (x)").connection.commit()
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{dbfile}"
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "a.txt").write_text("hola")
    app.config["UPLOAD_FOLDER"] = str(tmp_path / "docs")
    destino = respaldar(app)
    import os
    assert os.path.exists(os.path.join(destino, "crm.db")) and os.path.exists(os.path.join(destino, "documentos.zip"))


def test_gestion_de_cobranza_y_avance_procesal_a_la_vez(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPJ2", "Matriz", 5000, 400)], tipo="judicial")
    with app.app_context():
        op = Operacion.query.filter_by(numero="OPJ2").one()
        op_id, socio_id, abogado = op.id, op.socio_id, op.asignado_a.usuario
    login(c, abogado)
    r = c.post("/gestion/nueva", data={
        "operacion_id": op_id, "categoria": ["prejudicial", "judicial"],
        "tipo": "Llamada telefónica", "interlocutor": "titular", "resultado": "Promesa de pago",
        "monto_promesa": "300", "fecha_promesa": hoy().isoformat(), "observacion": "Ofrece abonar",
        "tipo_proceso": "ejecutivo", "estado_procesal": "Copias para citar",
        "observacion_procesal": "Se pagaron las copias para citar"}, follow_redirects=True)
    assert "Gestión de cobranza y avance procesal" in r.get_data(as_text=True)
    with app.app_context():
        gs = Gestion.query.filter_by(operacion_id=op_id).order_by(Gestion.id).all()
        assert [(g.categoria, g.tipo) for g in gs] == [("prejudicial", "Llamada telefónica"), ("judicial", "Actuación procesal")]
        assert gs[0].resultado == "Promesa de pago" and gs[1].observacion == "Se pagaron las copias para citar"
        op = db.session.get(Operacion, op_id)
        assert op.estado_procesal == "Copias para citar" and op.tipo_proceso == "ejecutivo"
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Ofrece abonar" in html and "Se pagaron las copias para citar" in html


def test_funciones_de_lideres(app):
    from datetime import date

    from crm.lideres import sumar_dias_habiles
    from crm.models import Configuracion, GastoJudicial, Meta, Plazo

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPL1", "Matriz", 9000, 400), ("0402222222", "LOPEZ ANA", "OPL2", "Matriz", 100, 300)],
          tipo="judicial")
    with app.app_context():
        op = Operacion.query.filter_by(numero="OPL1").one()
        op_id, socio_id, abogado = op.id, op.socio_id, op.asignado_a
        abogado_id, abogado_login = abogado.id, abogado.usuario
        db.session.merge(Configuracion(clave="cumplimiento_feriados", valor="2026-12-25 Navidad"))
        db.session.commit()
        # Viernes 18/12 + 5 días hábiles: 21, 22, 23, 24, (25 feriado), 28
        assert sumar_dias_habiles(date(2026, 12, 18), 5) == date(2026, 12, 28)

    # Mi lista de hoy: en el mismo estado de cartera, el de mayor provisión en juego va primero, con su explicación
    html = c.get("/mi-lista").get_data(as_text=True)
    assert html.index("PEREZ JUAN") < html.index("LOPEZ ANA") and "días de mora" in html
    r = c.get("/mi-lista/siguiente")
    assert f"/socio/{socio_id}" in r.headers["Location"]
    r = c.get(f"/mi-lista/siguiente?saltar={socio_id}")
    assert f"/socio/{socio_id}" not in r.headers["Location"]
    login(c, abogado_login)

    # Plazo en días hábiles y audiencia; aparecen en alertas
    c.post(f"/operacion/{op_id}/plazo", data={"tipo": "termino", "descripcion": "Término para contestar",
                                             "fecha_inicio": "2026-12-18", "dias": "5", "habiles": "1"})
    c.post(f"/operacion/{op_id}/plazo", data={"tipo": "audiencia", "descripcion": "Audiencia única",
                                             "vence": (hoy() + timedelta(days=1)).isoformat() + "T09:30", "lugar": "Sala 3"})
    with app.app_context():
        plazos = Plazo.query.order_by(Plazo.id).all()
        assert plazos[0].vence.date() == date(2026, 12, 28) and plazos[1].lugar == "Sala 3"
    assert "Audiencia única" in c.get("/alertas").get_data(as_text=True)
    assert "Audiencia única" in c.get("/plazos").get_data(as_text=True)
    c.post(f"/plazo/{plazos[1].id}/cumplido")
    with app.app_context():
        assert db.session.get(Plazo, plazos[1].id).cumplido

    # Gastos judiciales (peritaje pendiente de pago con alerta)
    c.post(f"/operacion/{op_id}/gasto", data={"concepto": "Peritaje (avalúo)", "valor": "250", "reembolsable": "1",
                                             "pendiente": "1", "fecha_limite": (hoy() + timedelta(days=2)).isoformat()})
    assert "Pago pendiente: Peritaje (avalúo)" in c.get("/alertas").get_data(as_text=True)
    assert "Peritaje (avalúo)" in c.get("/gastos").get_data(as_text=True)
    with app.app_context():
        gasto = GastoJudicial.query.one()
        assert not gasto.pagado and gasto.tipo == "peritaje"
        assert gasto.reembolsable is False  # nunca se carga al socio, aunque llegue el campo
        gid = gasto.id
    c.post(f"/gasto/{gid}/pagado")
    with app.app_context():
        assert db.session.get(GastoJudicial, gid).pagado

    # Indicadores de gastos por juicio y de toda la cartera, separados por tipo
    c.post(f"/operacion/{op_id}/gasto", data={"tipo": "descerrajamiento", "valor": "120"})
    c.post(f"/operacion/{op_id}/gasto", data={"tipo": "depositario", "concepto": "Custodia del vehículo", "valor": "300"})
    c.post(f"/operacion/{op_id}/gasto", data={"tipo": "copias", "valor": "15.50"})
    c.post(f"/operacion/{op_id}/gasto", data={"tipo": "copias", "valor": "-3"})  # rechazado
    with app.app_context():
        from crm.gastos_judiciales import resumir

        gastos = GastoJudicial.query.all()
        assert len(gastos) == 4
        R = resumir(gastos)
        assert R["total"] == Decimal("685.50") and R["n_juicios"] == 1 and R["promedio_juicio"] == Decimal("685.50")
        por_tipo = {t["clave"]: t["valor"] for t in R["tipos"]}
        assert por_tipo["peritaje"] == 250 and por_tipo["descerrajamiento"] == 120 and por_tipo["copias"] == Decimal("15.50")
        assert R["juicios"][0]["tipos"]["depositario"] == 300
    html = c.get("/gastos").get_data(as_text=True)
    assert "Toda la cartera" in html and "Descerrajamientos" in html and "Depositarios judiciales" in html
    assert "No se cargan al socio" in html and "685.50" in html
    html = c.get("/gastos?q=0401234567").get_data(as_text=True)
    assert "Lo gastado en este proceso" in html
    html = c.get("/gastos?tipo=copias").get_data(as_text=True)
    assert "Total con los filtros" in html
    r = c.get("/gastos?exportar=1")
    assert r.status_code == 200 and r.mimetype.endswith("sheet")
    wb = load_workbook(BytesIO(r.data))
    assert {"Resumen", "Por tipo de gasto", "Por juicio", "Por responsable", "Por mes", "Detalle"} <= set(wb.sheetnames)
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Se cobra al socio" not in html and "no se carga al socio" in html and "Descerrajamientos: " in html
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPL1", "Matriz", 8000, 400), ("0402222222", "LOPEZ ANA", "OPL2", "Matriz", 100, 5)],
          tipo="judicial")

    # Metas y comparativo
    c.post("/comparativo", data={"mes": f"{hoy():%Y-%m}", f"rec_{abogado_id}": "2000", f"acu_{abogado_id}": "3"})
    with app.app_context():
        assert Meta.query.filter_by(usuario_id=abogado_id).one().recuperacion == 2000
    html = c.get(f"/comparativo?mes={hoy():%Y-%m}").get_data(as_text=True)
    assert "50.0%" in html
    assert c.get(f"/comparativo?mes={hoy():%Y-%m}&exportar=1").status_code == 200


def test_whatsapp_con_modelo_respeta_la_norma(app):
    from crm.documentos import cargar_modelos_base
    from crm.models import Socio

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPW", "Matriz", 900, 40)])
    with app.app_context():
        cargar_modelos_base()
        op = Operacion.query.filter_by(numero="OPW").one()
        op.socio.celular = "0991234567"
        db.session.commit()
        op_id, socio_id = op.id, op.socio_id
    html = c.get(f"/operacion/{op_id}/whatsapp").get_data(as_text=True)
    assert "PEREZ JUAN" in html and "WhatsApp: recordatorio" in html
    r = c.post(f"/operacion/{op_id}/whatsapp", data={"texto": "Buenos días, le recordamos su cuota."})
    assert r.headers["Location"].startswith("https://wa.me/593991234567?text=Buenos")
    with app.app_context():
        g = Gestion.query.filter_by(socio_id=socio_id).one()
        assert (g.tipo, g.medio, g.interlocutor) == ("Mensaje de WhatsApp", "mensaje", "titular")
        db.session.get(Socio, socio_id).no_contactar = "mensaje"
        db.session.commit()
    r = c.post(f"/operacion/{op_id}/whatsapp", data={"texto": "Otro"}, follow_redirects=True)
    assert "No se puede enviar ahora" in r.get_data(as_text=True)


def test_alerta_de_abandono_mensual_y_diaria_desde_5_meses(app):
    from crm.abandono import enviar_alertas_judiciales, juicios_sin_impulso, sumar_meses
    from crm.models import Configuracion

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPA", "Matriz", 5000, 400), ("0402222222", "LOPEZ ANA", "OPB", "Matriz", 900, 90),
              ("0403333333", "RUIZ LUIS", "OPS", "Matriz", 900, 90)], tipo="judicial")
    with app.app_context():
        admin = User.query.filter_by(usuario="admin").one()
        admin.email = "admin@coop.test"
        ops = {o.numero: o for o in Operacion.query.filter(Operacion.numero.in_(["OPA", "OPB", "OPS"]))}
        op = ops["OPA"]
        op.asignado_a.email = "abogado@coop.test"
        for o in ops.values():
            o.numero_juicio = f"17230-2026-{o.id:05d}"
            o.asignado_a_id = op.asignado_a_id

        def judicial(o, dias, etapa, impulso=True):
            db.session.add(Gestion(operacion_id=o.id, socio_id=o.socio_id, usuario_id=o.asignado_a_id, categoria="judicial",
                                   tipo="Actuación procesal", estado_procesal=etapa, impulso=impulso,
                                   fecha=datetime.combine(hoy() - timedelta(days=dias), datetime.min.time())))
        judicial(op, 155, "Citado")  # algo más de 5 meses
        judicial(op, 10, "Copias para citar", impulso=False)  # no impulsa: no reinicia el conteo
        judicial(ops["OPB"], 40, "Demanda calificada / admitida")  # 1 mes
        judicial(ops["OPS"], 200, "Sentencia")  # con sentencia: no corre el abandono
        db.session.commit()
        op_id, abogado = op.id, op.asignado_a.usuario
        riesgo = {r[0].numero: r for r in juicios_sin_impulso()}
        assert set(riesgo) == {"OPA", "OPB"}
        assert riesgo["OPA"][2] == 5 and riesgo["OPA"][3] == sumar_meses(hoy() - timedelta(days=155), 6)

        # Primer envío: todos los juicios; un correo al abogado y uno consolidado al administrador
        app.extensions["correos_enviados"] = []
        enviar_alertas_judiciales()
        enviar_alertas_judiciales()  # el mismo día no se repite
        avisos = [m for m in app.extensions["correos_enviados"] if "abandono" in m["asunto"]]
        assert len(avisos) == 2 and {tuple(m["para"]) for m in avisos} == {("abogado@coop.test",), ("admin@coop.test",)}
        assert all("URGENTE" in m["asunto"] and "PEREZ JUAN" in m["html"] and "LOPEZ ANA" in m["html"] for m in avisos)
        assert "RUIZ LUIS" not in avisos[0]["html"] and "COGEP arts. 245 y 246" in avisos[0]["html"]
        assert "5 meses" in avisos[0]["html"] and "Falta para el abandono" in avisos[0]["html"]

        # Al día siguiente: solo el de 5 meses (diario); el de 1 mes espera a cumplir 2 meses
        app.extensions["correos_enviados"] = []
        enviar_alertas_judiciales(hoy() + timedelta(days=1))
        avisos = [m for m in app.extensions["correos_enviados"] if "abandono" in m["asunto"]]
        assert len(avisos) == 2 and all("PEREZ JUAN" in m["html"] and "LOPEZ ANA" not in m["html"] for m in avisos)
        # Al cumplir 2 meses, LOPEZ ANA vuelve a avisarse (mensual)
        dos_meses = sumar_meses(hoy() - timedelta(days=40), 2)
        db.session.merge(Configuracion(clave="abandono_ultimo_envio", valor=(dos_meses - timedelta(days=1)).isoformat()))
        db.session.commit()
        app.extensions["correos_enviados"] = []
        enviar_alertas_judiciales(dos_meses)
        assert any("LOPEZ ANA" in m["html"] for m in app.extensions["correos_enviados"] if "abandono" in m["asunto"])
    html = c.get("/alertas").get_data(as_text=True)
    assert "Riesgo de abandono: 5 meses" in html and "faltan" in html
    html = c.get("/abandono").get_data(as_text=True)
    assert "PEREZ JUAN" in html and "LOPEZ ANA" in html and "RUIZ LUIS" not in html
    assert c.get("/abandono?exportar=1").status_code == 200
    # Un avance útil reinicia el conteo
    login(c, abogado)
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "judicial", "estado_procesal": "Citado",
                                   "impulso": ["0", "1"], "observacion_procesal": "Escrito de impulso"})
    with app.app_context():
        assert "OPA" not in {r[0].numero for r in juicios_sin_impulso()}


def test_escritos_y_audiencias_avisan_hasta_revisarlos(app):
    from crm.abandono import enviar_alertas_judiciales, juicios_sin_impulso
    from crm.models import Plazo

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OPE", "Matriz", 5000, 400)], tipo="judicial")
    with app.app_context():
        User.query.filter_by(usuario="admin").one().email = "admin@coop.test"
        op = Operacion.query.filter_by(numero="OPE").one()
        op.numero_juicio, op.asignado_a.email = "17230-2026-00009", "abogado@coop.test"
        db.session.add(Gestion(operacion_id=op.id, socio_id=op.socio_id, usuario_id=op.asignado_a_id, categoria="judicial",
                               tipo="Actuación procesal", estado_procesal="Citado", impulso=True,
                               fecha=datetime.combine(hoy() - timedelta(days=100), datetime.min.time())))
        db.session.commit()
        op_id, socio_id, abogado = op.id, op.socio_id, op.asignado_a.usuario
    login(c, abogado)
    r = c.post(f"/operacion/{op_id}/plazo", data={"tipo": "escrito", "descripcion": "", "vence": "2030-01-01T10:00"},
               follow_redirects=True)
    assert "Escriba qué escrito hay que ingresar" in r.get_data(as_text=True)
    c.post(f"/operacion/{op_id}/plazo", data={"tipo": "escrito", "descripcion": "Contestación a excepciones",
                                             "detalle": "Adjuntar certificado de saldos",
                                             "vence": (hoy() + timedelta(days=2)).isoformat() + "T23:59", "dias_aviso": "3"})
    c.post(f"/operacion/{op_id}/plazo", data={"tipo": "audiencia", "descripcion": "Audiencia única (ejecutivo/monitorio/sumario)",
                                             "vence": (hoy() + timedelta(days=10)).isoformat() + "T09:30", "lugar": "Sala 3",
                                             "dias_aviso": "3"})
    c.get("/")  # consume el mensaje flash
    html = c.get("/alertas").get_data(as_text=True)
    assert "Ingresar escrito: Contestación a excepciones" in html and "Audiencia única" not in html  # aún no toca avisar
    with app.app_context():
        escrito, audiencia = Plazo.query.order_by(Plazo.id).all()
        e_id, a_id = escrito.id, audiencia.id
        assert escrito.detalle == "Adjuntar certificado de saldos" and escrito.estado == "pendiente"
        app.extensions["correos_enviados"] = []
        enviar_alertas_judiciales()
        enviar_alertas_judiciales()
        jud = [m for m in app.extensions["correos_enviados"] if m["asunto"].startswith(("Ingresar escrito", "Agenda judicial"))]
        assert len(jud) == 2 and {tuple(m["para"]) for m in jud} == {("abogado@coop.test",), ("admin@coop.test",)}
        assert "Contestación a excepciones" in jud[0]["html"] and "Adjuntar certificado" in jud[0]["html"]
        # La audiencia entra en aviso 3 días antes y se repite cada día
        app.extensions["correos_enviados"] = []
        enviar_alertas_judiciales(hoy() + timedelta(days=7))
        assert any("Audiencia única" in m["html"] and "Sala 3" in m["html"] for m in app.extensions["correos_enviados"])
    # No cumplido exige observación; luego el admin lo revisa y puede reabrirlo
    c.post(f"/plazo/{a_id}/cumplido", data={"resultado": "incumplido"})
    with app.app_context():
        assert not db.session.get(Plazo, a_id).cumplido
    c.post(f"/plazo/{a_id}/cumplido", data={"resultado": "incumplido", "observacion": "Se difirió por el juez"})
    # El escrito cumplido se registra como avance útil y reinicia el conteo de abandono
    c.post(f"/plazo/{e_id}/cumplido", data={"resultado": "cumplido", "avance": "1"})
    with app.app_context():
        a, e = db.session.get(Plazo, a_id), db.session.get(Plazo, e_id)
        assert (a.estado, a.observacion_cierre) == ("incumplido", "Se difirió por el juez")
        assert e.estado == "cumplido" and e.cerrado_por.usuario == abogado
        assert juicios_sin_impulso() == []
        assert Gestion.query.filter(Gestion.observacion.like("Escrito ingresado: Contestación%")).count() == 1
    login(c, "admin")
    html = c.get("/plazos?ver=incumplido").get_data(as_text=True)
    assert "Audiencia única" in html and "Se difirió por el juez" in html and "Contestación a excepciones" not in html
    assert "Contestación a excepciones" in c.get("/plazos?ver=cumplido").get_data(as_text=True)
    c.post(f"/plazo/{a_id}/cumplido", data={"resultado": "reabrir"})
    with app.app_context():
        assert db.session.get(Plazo, a_id).estado == "pendiente"
    assert c.get("/plazos?ver=todos&exportar=1").status_code == 200
    assert "Escritos, audiencias y plazos" in c.get(f"/socio/{socio_id}").get_data(as_text=True)


def test_doble_asignacion_pide_autorizacion(app):
    import re as _re
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1000, 40),
              ("0402222222", "LOPEZ ANA", "OP2", "Matriz", 500, 10),
              ("0403333333", "MORA LUIS", "OP3", "Matriz", 300, 5)])
    with app.app_context():
        ids = {u.usuario: u.id for u in User.query.all()}
        antes = {o.numero: o.asignado_a.usuario for o in Operacion.query.all()}
    otro = {"g1": "g2", "g2": "g1"}

    def carga_de(usuario, filas):
        return c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "parcial",
                                       "usuario_destino": ids[usuario],
                                       "archivo": (excel(filas), "u.xlsx")},
                      content_type="multipart/form-data", follow_redirects=True)

    # Las tres ya tienen responsable: una carga de "otro" usuario se detiene y pregunta.
    destino = otro[antes["OP1"]]
    filas = [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 900, 41),
             ("0402222222", "LOPEZ ANA", "OP2", "Matriz", 400, 11),
             ("0403333333", "MORA LUIS", "OP3", "Matriz", 300, 6),
             ("0404444444", "RUIZ EVA", "OP4", "Matriz", 100, 1)]
    filas = [f for f in filas if f[2] == "OP4" or antes[f[2]] != destino]
    html = carga_de(destino, filas).get_data(as_text=True)
    assert "ya están asignados a otro usuario" in html and "No se ha aplicado ningún cambio" in html
    with app.app_context():
        assert Operacion.query.filter_by(numero="OP4").count() == 0  # nada se aplicó
    token = _re.search(r"/cargas/confirmar/([0-9a-f]{32})", html).group(1)
    cedulas = {f[2]: f[0] for f in filas}
    conflictivas = [n for n in ("OP1", "OP2", "OP3") if n in cedulas]
    # Sin decidir todo o sin la casilla, no se aplica
    r = c.post(f"/cargas/confirmar/{token}", data={f"d_{cedulas[conflictivas[0]]}": "ambos"}, follow_redirects=True)
    assert "Elija qué hacer con cada socio" in r.get_data(as_text=True)
    eleccion = dict(zip(conflictivas, ["reasignar", "ambos", "excluir"]))
    datos = {f"d_{cedulas[n]}": d for n, d in eleccion.items()}
    datos["consciente"] = "1"
    r = c.post(f"/cargas/confirmar/{token}", data=datos, follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)
    with app.app_context():
        from crm.models import Auditoria, Carga
        for n, d in eleccion.items():
            op = Operacion.query.filter_by(numero=n).one()
            if d == "reasignar":
                assert op.asignado_a.usuario == destino and op.corresponsable_id is None
            elif d == "ambos":
                assert op.asignado_a.usuario == antes[n] and op.corresponsable.usuario == destino
            else:
                assert op.asignado_a.usuario == antes[n] and op.corresponsable_id is None
                assert float(op.saldo_total) == {"OP1": 1000, "OP2": 500, "OP3": 300}[n]  # quedó sin cambios
        assert Operacion.query.filter_by(numero="OP4").one().asignado_a.usuario == destino
        carga = Carga.query.order_by(Carga.id.desc()).first()
        assert carga.excluidos == ("excluir" in eleccion.values())
        assert Auditoria.query.filter_by(accion="doble_asignacion").count() == len(eleccion)
    # El corresponsable ve el caso; una nueva carga suya ya no pregunta ni le quita el caso al principal
    ambos = [n for n, d in eleccion.items() if d == "ambos"]
    if ambos:
        login(c, destino)
        with app.app_context():
            op = Operacion.query.filter_by(numero=ambos[0]).one()
            socio_id = op.socio_id
        assert c.get(f"/socio/{socio_id}").status_code == 200
        login(c, "admin")
        fila = [f for f in filas if f[2] == ambos[0]]
        assert "Carga aplicada" in carga_de(destino, fila).get_data(as_text=True)
        with app.app_context():
            op = Operacion.query.filter_by(numero=ambos[0]).one()
            assert op.asignado_a.usuario == antes[ambos[0]] and op.corresponsable.usuario == destino
        assert "Corresponsable" in c.get(f"/socio/{socio_id}").get_data(as_text=True)
        c.post(f"/operacion/{op.id}/corresponsable/quitar")
        with app.app_context():
            assert db.session.get(Operacion, op.id).corresponsable_id is None
    # Cancelar no aplica nada
    html = carga_de(otro[destino], [("0404444444", "RUIZ EVA", "OP4", "Matriz", 1, 1)]).get_data(as_text=True)
    token = _re.search(r"/cargas/confirmar/([0-9a-f]{32})", html).group(1)
    r = c.post(f"/cargas/confirmar/{token}", data={"accion": "cancelar"}, follow_redirects=True)
    assert "Carga cancelada" in r.get_data(as_text=True)
    with app.app_context():
        assert float(Operacion.query.filter_by(numero="OP4").one().saldo_total) == 100
    # Por API, sin autorización, la doble asignación se excluye
    with app.app_context():
        from crm.models import Operacion as Op
        principal = Op.query.filter_by(numero="OP4").one().asignado_a.usuario
    from crm import importer
    with app.app_context():
        u = User.query.filter_by(usuario=otro[principal]).one()
        carga = importer.procesar_carga([{"cedula": "0404444444", "nombre": "RUIZ EVA", "numero_operacion": "OP4",
                                          "saldo_total": 5, "asignar_a": u.usuario}], "extrajudicial", retirar=False)
        assert carga.excluidos == 1
        assert Op.query.filter_by(numero="OP4").one().asignado_a.usuario == principal


def test_asignacion_de_cartera_sin_asignar(app):
    import re as _re
    c = app.test_client()
    login(c, "admin")
    enc = ("Cédula", "Nombre", "Número de operación", "Agencia", "Ciudad", "Saldo total", "Días mora")
    filas = [(f"04{i:08d}", f"SOCIO {i}", f"N{i}", "Matriz" if i % 2 else "Norte", "Quito" if i < 6 else "Ibarra",
              100 * i, i) for i in range(1, 11)]
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "parcial", "usuario_destino": "pendiente",
                                "archivo": (excel(filas, encabezado=enc), "c.xlsx")},
               content_type="multipart/form-data", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "quedaron sin responsable" in html and "Asignar cartera sin responsable" in html
    with app.app_context():
        assert Operacion.query.filter(Operacion.asignado_a_id.isnot(None)).count() == 0
        ids = {u.usuario: u.id for u in User.query.all()}
        from crm.models import Socio
        assert Socio.query.filter_by(ciudad="Ibarra").count() == 5
    # Filtro por ciudad + al azar entre dos usuarios elegidos, por monto, sin respetar agencia
    base = {"tipo": "extrajudicial", "ciudad": "Quito"}
    r = c.post("/asignacion/vista-previa", data={**base, "metodo": "azar", "usuarios": [ids["g1"], ids["ab1"]]},
               follow_redirects=True)
    assert "al menos un criterio" in r.get_data(as_text=True)
    r = c.post("/asignacion/vista-previa", data={**base, "metodo": "azar", "usuarios": [ids["g1"], ids["ab1"]],
                                                 "criterio": ["monto", "socios"]})
    html = r.get_data(as_text=True)
    assert "Todavía no se ha cambiado nada" in html
    with app.app_context():
        assert Operacion.query.filter(Operacion.asignado_a_id.isnot(None)).count() == 0
    token = _re.search(r"/asignacion/aplicar/([0-9a-f]{32})", html).group(1)
    r = c.post(f"/asignacion/aplicar/{token}", follow_redirects=True)
    assert "Se asignaron 5 operación(es) a 2 usuario(s)" in r.get_data(as_text=True)
    with app.app_context():
        quito = Operacion.query.join(Operacion.socio).filter_by(ciudad="Quito").all()
        montos = {}
        for o in quito:
            montos[o.asignado_a.usuario] = montos.get(o.asignado_a.usuario, 0) + float(o.saldo_total)
        assert set(montos) == {"g1", "ab1"} and abs(montos["g1"] - montos["ab1"]) <= 300  # 100..500 = 1500
    # Respetando agencia: g2 es de Norte, solo recibe Norte; los de Matriz quedan sin usuario posible
    r = c.post("/asignacion/vista-previa", data={"tipo": "extrajudicial", "metodo": "azar", "usuarios": [ids["g2"]],
                                                 "criterio": "casos", "respetar_agencia": "1"})
    html = r.get_data(as_text=True)
    assert "no tienen un usuario posible" in html
    # Socio por socio
    with app.app_context():
        s7 = Operacion.query.filter_by(numero="N7").one().socio_id
    r = c.post("/asignacion/vista-previa", data={"tipo": "extrajudicial", "metodo": "manual", f"s_{s7}": ids["g2"]})
    token = _re.search(r"/asignacion/aplicar/([0-9a-f]{32})", r.get_data(as_text=True)).group(1)
    c.post(f"/asignacion/aplicar/{token}")
    with app.app_context():
        assert Operacion.query.filter_by(numero="N7").one().asignado_a.usuario == "g2"
    # Usuario nuevo con todo lo que queda
    r = c.post("/asignacion/vista-previa", data={"tipo": "extrajudicial", "metodo": "nuevo", "nuevo_nombre": "Estudio Uno",
                                                 "nuevo_usuario": "estudio.uno", "nuevo_email": "nuevo@coop.example", "nuevo_rol": "empresa"})
    token = _re.search(r"/asignacion/aplicar/([0-9a-f]{32})", r.get_data(as_text=True)).group(1)
    r = c.post(f"/asignacion/aplicar/{token}", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Usuario nuevo estudio.uno: clave temporal" in html and "Se asignaron 4 operación(es)" in html
    with app.app_context():
        assert Operacion.query.filter(Operacion.asignado_a_id.is_(None)).count() == 0
        assert User.query.filter_by(usuario="estudio.uno").one().recibe_cartera == "extrajudicial"
    # Un caso nuevo de un socio que ya tiene responsable va al mismo, y "todo a un usuario" no se lo quita
    subir(c, [("0400000001", "SOCIO 1", "N1B", "Matriz", 50, 1)], modo="parcial")
    with app.app_context():
        dueno = Operacion.query.filter_by(numero="N1").one().asignado_a_id
        assert Operacion.query.filter_by(numero="N1B").one().asignado_a_id == dueno
    # El líder también puede; un gestor no
    login(c, "g1")
    assert c.get("/asignacion/").status_code == 403
    login(c, "sup")
    assert c.get("/asignacion/").status_code == 200


def test_avisos_preventivos_y_de_mora_temprana(app):
    from datetime import timedelta as _td
    from crm.models import Configuracion, Gestion, Notificacion
    from crm.notificaciones import enviar_automaticas, telefono_e164
    from crm.utils import hoy as _hoy
    c = app.test_client()
    login(c, "admin")
    pago = _hoy() + _td(days=5)
    enc = ("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo total", "Días mora", "Celular", "Email",
           "Fecha próximo pago", "Valor cuota", "Saldo vencido")
    subir(c, [("0401234567", "PEREZ JUAN", "P1", "Matriz", 1000, 0, "0991234567", "juan@correo.com", pago, 120.5, 0),
              ("0402222222", "LOPEZ ANA", "T1", "Matriz", 800, 5, "0987654321", "ana@correo.com", None, 90, 95.4),
              ("0403333333", "MORA LUIS", "X1", "Matriz", 500, 7, "0981111111", "", None, 50, 50)], encabezado=enc)
    with app.app_context():
        op = Operacion.query.filter_by(numero="P1").one()
        assert op.fecha_proximo_pago == pago and float(op.valor_cuota) == 120.5
        assert telefono_e164("0991234567") == "+593991234567"
    # Alerta de pago próximo para el responsable
    assert "Pago próximo" in c.get("/alertas").get_data(as_text=True)
    # Configuración: automático, correo + WhatsApp (Twilio en modo de prueba), SMS por webhook
    r = c.post("/admin/notificaciones", data={
        "accion": "guardar", "notif_preventiva_activa": "1", "notif_preventiva_dias": "5,1",
        "notif_preventiva_canales": ["correo", "whatsapp", "sms"], "notif_temprana_activa": "1",
        "notif_temprana_desde": "1", "notif_temprana_hasta": "30", "notif_temprana_dias": "1,5,10",
        "notif_temprana_canales": ["correo", "sms"], "notif_whatsapp_proveedor": "twilio",
        "notif_twilio_sid": "AC123", "notif_twilio_token": "secreto", "notif_twilio_whatsapp_desde": "+14155238886",
        "notif_sms_proveedor": "webhook", "notif_webhook_sms_url": "https://sms.ejemplo.ec/enviar",
        "notif_preventiva_asunto": "Recordatorio {{fecha_proximo_pago}}",
        "notif_preventiva_texto": "Hola {{nombre}}, su cuota de {{valor_cuota}} vence el {{fecha_proximo_pago}}.",
        "notif_temprana_asunto": "Atraso", "notif_temprana_texto": "{{nombre}}: {{dias_mora}} días de atraso, vencido {{valor_vencido}}.",
    }, follow_redirects=True)
    assert "Configuración de notificaciones guardada" in r.get_data(as_text=True)
    html = c.get("/admin/notificaciones").get_data(as_text=True)
    assert "secreto" not in html and "guardado" in html
    # Guardar de nuevo con el token vacío lo conserva
    c.post("/admin/notificaciones", data={"accion": "guardar", "notif_twilio_token": "", "notif_preventiva_activa": "1",
                                          "notif_preventiva_canales": ["correo", "whatsapp", "sms"],
                                          "notif_temprana_activa": "1", "notif_temprana_canales": ["correo", "sms"]})
    with app.app_context():
        assert db.session.get(Configuracion, "notif_twilio_token").valor == "secreto"
        resumen = enviar_automaticas()
        assert resumen == {"preventiva": 2, "temprana": 2}  # P1: correo + WhatsApp; T1: correo + SMS
        mensajes = app.extensions["mensajes_enviados"]
        wa = [m for m in mensajes if m["canal"] == "whatsapp"][0]
        assert wa["telefono"] == "+593991234567" and "120.50" in wa["mensaje"]
        sms = [m for m in mensajes if m["canal"] == "sms"][0]
        assert "5 días de atraso" in sms["mensaje"] and "95.40" in sms["mensaje"]
        correos = app.extensions["correos_enviados"]
        assert any(m["para"] == ["juan@correo.com"] and "Recordatorio" in m["asunto"] for m in correos)
        # P1: el SMS no sale porque ya salió WhatsApp (mismo medio)
        omitido = Notificacion.query.filter_by(canal="sms", tipo="preventiva").one()
        assert omitido.estado == "omitido"
        # Quedan como gestiones del socio (salen en el informe SEPS)
        assert Gestion.query.filter(Gestion.tipo.like("Recordatorio de pago%")).count() == 2
        assert Gestion.query.filter(Gestion.tipo.like("Aviso de mora%")).count() == 2
        # No se repiten el mismo día
        assert enviar_automaticas() == {"preventiva": 0, "temprana": 0}
        x1 = Operacion.query.filter_by(numero="X1").one()
        assert Notificacion.query.filter_by(operacion_id=x1.id).count() == 0  # 7 días: no está en 1,5,10
    # Aviso manual desde la ficha: la norma impide un segundo correo el mismo día
    with app.app_context():
        t1 = Operacion.query.filter_by(numero="T1").one()
        t1_id, socio_id = t1.id, t1.socio_id
    r = c.post(f"/operacion/{t1_id}/notificar", data={"tipo": "temprana", "canal": "correo"}, follow_redirects=True)
    assert "Norma de contacto" in r.get_data(as_text=True)
    assert c.get("/notificaciones").status_code == 200
    assert c.get("/notificaciones?exportar=1").status_code == 200
    assert "Aviso de pago o mora" in c.get(f"/socio/{socio_id}").get_data(as_text=True)
    # Prueba de canal
    r = c.post("/admin/notificaciones", data={"accion": "prueba", "canal_prueba": "sms", "destino_prueba": "0991112233"},
               follow_redirects=True)
    assert "simulado" in r.get_data(as_text=True)


# --------------------------------------------------------------------------
# Fotos desde el celular, georreferencia, firma electrónica y seguimiento en línea
# --------------------------------------------------------------------------
def foto_jpg(ancho=3000, alto=2000, color="red"):
    from PIL import Image

    b = BytesIO()
    Image.new("RGB", (ancho, alto), color).save(b, "JPEG")
    b.seek(0)
    return b


def test_fotos_de_documentos_y_georreferencia(app):
    from crm.geo import distancia_m, leer_coordenadas
    from crm.models import Documento, Socio

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    with app.app_context():
        op = Operacion.query.one()
        op_id, socio_id = op.id, op.socio_id
    # Varias fotos de un documento se unen en un PDF con la ubicación donde se tomaron
    r = c.post("/documento/nuevo", data={
        "socio_id": socio_id, "tipo": "Pagaré", "unir_pdf": "1", "modo_documento": "1",
        "latitud": "-0.180653", "longitud": "-78.467838",
        "archivo": [(foto_jpg(), "pagina1.jpg"), (foto_jpg(color="blue"), "pagina2.jpg")]},
        content_type="multipart/form-data", follow_redirects=True)
    assert "1 documento(s) cargado(s)" in r.get_data(as_text=True)
    # Una foto suelta se endereza y reduce
    c.post("/documento/nuevo", data={"socio_id": socio_id, "tipo": "Fotografía de visita",
                                     "archivo": (foto_jpg(4000, 3000), "fachada.png")},
           content_type="multipart/form-data")
    # Foto HEIC de iPhone: se convierte a JPG para verse en cualquier equipo
    from PIL import Image
    from pillow_heif import register_heif_opener
    register_heif_opener()
    heic = BytesIO()
    Image.new("RGB", (300, 200), "green").save(heic, "HEIF")
    heic.seek(0)
    c.post("/documento/nuevo", data={"socio_id": socio_id, "tipo": "Cédula", "archivo": (heic, "IMG_0001.HEIC")},
           content_type="multipart/form-data")
    with app.app_context():
        assert Documento.query.filter_by(tipo="Cédula").one().nombre_original == "IMG_0001.jpg"
        pdf = Documento.query.filter_by(tipo="Pagaré").one()
        assert pdf.nombre_original.endswith(".pdf") and "2 páginas" in pdf.descripcion
        assert pdf.latitud == -0.180653 and pdf.firma_estado == "sin_firma"
        foto = Documento.query.filter_by(tipo="Fotografía de visita").one()
        assert foto.nombre_original == "fachada.jpg"
        from PIL import Image
        img = Image.open(f"{app.config['UPLOAD_FOLDER']}/{socio_id}/{foto.archivo}")
        assert max(img.size) <= 2200
    # Gestión de campo con dos fotos y la ubicación guardada como domicilio del socio
    r = c.post("/gestion/nueva", data={
        "operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular", "tipo": "Visita domiciliaria",
        "resultado": "Promesa de pago", "observacion": "Visita", "latitud": "-2.900128", "longitud": "-79.004531",
        "georreferenciar": "domicilio", "foto": [(foto_jpg(), "a.jpg"), (foto_jpg(), "b.jpg")]},
        content_type="multipart/form-data", follow_redirects=True)
    assert "ubicación del domicilio" in r.get_data(as_text=True)
    with app.app_context():
        s = db.session.get(Socio, socio_id)
        assert (s.domicilio_lat, s.domicilio_lng) == (-2.900128, -79.004531) and s.fecha_georreferencia
        fotos = Documento.query.filter(Documento.descripcion.like("Visita domiciliaria%")).all()
        assert len(fotos) == 2 and all(f.latitud == -2.900128 for f in fotos)
    ficha = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Cómo llegar" in ficha and "mapaSocio" in ficha and "a 0 m del domicilio" in ficha and "waze.com" in ficha
    # El trabajo se georreferencia pegando un enlace de Google Maps
    c.post(f"/socio/{socio_id}/ubicacion", data={"lugar": "trabajo",
                                                  "enlace": "https://www.google.com/maps/place/x/@-2.8975,-79.0047,17z"})
    c.post(f"/socio/{socio_id}/ubicacion", data={"lugar": "domicilio", "borrar": "1"})
    r = c.post(f"/socio/{socio_id}/ubicacion", data={"lugar": "trabajo", "enlace": "sin coordenadas"}, follow_redirects=True)
    assert "No se reconoció la ubicación" in r.get_data(as_text=True)
    with app.app_context():
        s = db.session.get(Socio, socio_id)
        assert s.trabajo_lat == -2.8975 and s.domicilio_lat is None
    assert leer_coordenadas("-2.9, -79.0") == (-2.9, -79.0)
    assert leer_coordenadas("https://maps.google.com/?q=-2.123456,-79.654321") == (-2.123456, -79.654321)
    assert leer_coordenadas("95, 10") is None
    assert 1100 < distancia_m(-2.9, -79.0, -2.91, -79.0) < 1120


def test_firma_electronica_de_estados_de_cuenta(app):
    from tests import firmar_pdf
    from cryptography.hazmat.primitives import serialization

    from crm.models import Documento

    ca, key, cert = firmar_pdf.crear_ca_y_firmante("MARIA LOPEZ")
    firmado = firmar_pdf.pdf_firmado(key, cert, ca)
    alterado = bytearray(firmado)
    j = firmado.find(b"stream") + 10
    alterado[j] = (alterado[j] + 1) % 256

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    with app.app_context():
        socio_id = Operacion.query.one().socio_id
    # Al cargar el PDF en la ficha se valida solo: íntegro, pero la entidad emisora aún no es de confianza
    r = c.post("/documento/nuevo", data={"socio_id": socio_id, "tipo": "Estado de cuenta",
                                         "archivo": (BytesIO(firmado), "estado_cuenta.pdf")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "MARIA LOPEZ" in r.get_data(as_text=True)
    with app.app_context():
        doc = Documento.query.filter_by(tipo="Estado de cuenta").one()
        assert doc.firma_estado == "integra" and doc.firmas["firmas"][0]["nombre"] == "MARIA LOPEZ"
        doc_id = doc.id
    # Solo el administrador agrega entidades de certificación de confianza
    login(c, "g1")
    assert c.post("/firma-electronica/confianza", data={}).status_code == 403
    assert "Validar firma electrónica" in c.get("/firma-electronica").get_data(as_text=True)
    login(c, "admin")
    c.post("/firma-electronica/confianza", data={
        "certificado": (BytesIO(ca.public_bytes(serialization.Encoding.DER)), "raiz.cer")},
        content_type="multipart/form-data")
    assert "CA DE PRUEBA" in c.get("/firma-electronica").get_data(as_text=True)
    c.post(f"/documento/{doc_id}/firma")
    with app.app_context():
        assert db.session.get(Documento, doc_id).firma_estado == "valida"
    assert "Firma válida" in c.get(f"/socio/{socio_id}").get_data(as_text=True)
    # Pantalla de validación: documento alterado después de firmar, y guardado en la ficha del socio
    r = c.post("/firma-electronica", data={"archivo": (BytesIO(bytes(alterado)), "alterado.pdf")},
               content_type="multipart/form-data")
    html = r.get_data(as_text=True)
    assert "Firma NO válida" in html and "modificado después de firmar" in html and "Asignar a un socio" in html
    import re as _re
    token = _re.search(r"/firma-electronica/asignar/([0-9a-f]{32})", html).group(1)
    # Otro usuario no puede tomar el documento pendiente
    login(c, "g1")
    assert c.get(f"/firma-electronica/asignar/{token}?q=lopez").status_code == 403
    login(c, "admin")
    # Buscar por nombre, elegir el socio y la operación: queda en la ficha y en el historial de gestión
    html = c.get(f"/firma-electronica/asignar/{token}?q=juan perez").get_data(as_text=True)
    assert "0401234567" in html
    with app.app_context():
        op_id = Operacion.query.filter_by(socio_id=socio_id).first().id
    r = c.post(f"/firma-electronica/asignar/{token}", data={"socio_id": socio_id, "operacion_id": op_id,
                                                           "tipo": "Estado de cuenta firmado", "observacion": "Respaldo"},
               follow_redirects=True)
    assert "registrado en su historial" in r.get_data(as_text=True)
    with app.app_context():
        assert Documento.query.filter_by(tipo="Estado de cuenta firmado").one().firma_estado == "invalida"
        g = Gestion.query.filter_by(tipo="Documento de respaldo").one()
        assert g.socio_id == socio_id and "alterado.pdf" in g.observacion and "NO válida" in g.resultado
    assert c.get(f"/firma-electronica/asignar/{token}", follow_redirects=True).status_code == 200  # ya asignado
    r = c.post("/firma-electronica", data={"archivo": (BytesIO(firmar_pdf.pdf_simple()), "simple.pdf")},
               content_type="multipart/form-data")
    assert "Sin firma electrónica" in r.get_data(as_text=True)
    r = c.post("/firma-electronica", data={"archivo": (BytesIO(b"no es pdf"), "x.pdf")},
               content_type="multipart/form-data")
    assert "No se pudo revisar" in r.get_data(as_text=True)
    # Quitar la entidad de confianza
    with app.app_context():
        from crm.firmas import raices_confianza
        huella = raices_confianza()[0].sha256.hex()[:16]
    c.post("/firma-electronica/confianza", data={"quitar": huella})
    with app.app_context():
        assert raices_confianza() == []


def test_seguimiento_en_linea_de_gestores(app):
    from crm.models import Auditoria, Configuracion, UbicacionUsuario

    with app.app_context():
        for k, v in {"rastreo_dias": "0,1,2,3,4,5,6", "rastreo_desde": "00:00", "rastreo_hasta": "23:59"}.items():
            db.session.merge(Configuracion(clave=k, valor=v))
        db.session.commit()
        g1_id = User.query.filter_by(usuario="g1").one().id
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    # Sin activarlo, el gestor no puede iniciar jornada ni enviar ubicaciones
    login(c, "g1")
    assert c.post("/jornada/iniciar").status_code == 403
    assert c.post("/ubicacion", json={"lat": -2.9, "lng": -79.0}).get_json()["activa"] is False
    # El administrador lo activa solo para quien lo requiere
    login(c, "admin")
    c.post(f"/admin/usuarios/{g1_id}", data={"nombre": "G1", "usuario": "g1", "email": "g1@coop.example", "rol": "gestor", "agencia": "Matriz",
                                       "recibe_cartera": "extrajudicial", "peso_asignacion": "1", "activo": "1",
                                       "seguimiento_en_linea": "1"})
    login(c, "g1")
    assert "Iniciar jornada" in c.get("/").get_data(as_text=True)
    c.post("/jornada/iniciar")
    html = c.get("/").get_data(as_text=True)
    assert "Compartiendo ubicación" in html and "watchPosition" in html
    assert c.post("/ubicacion", json={"lat": -2.900000, "lng": -79.000000, "precision": 12, "bateria": 80}).get_json()["guardado"]
    # Un punto inmediato en el mismo lugar no se guarda; si se movió, sí
    assert not c.post("/ubicacion", json={"lat": -2.900100, "lng": -79.000000}).get_json()["guardado"]
    assert c.post("/ubicacion", json={"lat": -2.910000, "lng": -79.000000}).get_json()["guardado"]
    assert c.post("/ubicacion", json={"lat": "x", "lng": 1}).status_code == 400
    with app.app_context():
        op_id = Operacion.query.one().id
    c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular",
                                   "tipo": "Visita domiciliaria", "resultado": "Promesa de pago", "observacion": "ok",
                                   "latitud": "-2.910000", "longitud": "-79.000000"})
    # Administración: mapa, recorrido con kilómetros y visitas, exportación y bitácora
    login(c, "admin")
    assert "Equipo en línea" in c.get("/equipo/en-linea").get_data(as_text=True)
    d = c.get(f"/equipo/en-linea/datos?usuario={g1_id}&fecha={hoy().isoformat()}&registrar=1").get_json()
    yo = next(p for p in d["equipo"] if p["id"] == g1_id)
    assert yo["estado"] == "en_linea" and yo["bateria"] == 80 and yo["gestiones_hoy"] == 1
    rec = d["recorrido"]
    assert len(rec["puntos"]) == 2 and 1.0 < rec["km"] < 1.2 and len(rec["visitas"]) == 1
    xls = c.get(f"/equipo/en-linea/exportar?usuario={g1_id}&fecha={hoy().isoformat()}")
    assert xls.status_code == 200 and load_workbook(BytesIO(xls.data))["Visitas con GPS"].max_row == 2
    with app.app_context():
        assert Auditoria.query.filter_by(accion="Consulta de recorrido").count() == 1
    # El jefe de agencia solo ve a los de su agencia; un gestor no entra al mapa
    login(c, "jefe")
    assert c.get("/equipo/en-linea/datos").get_json()["equipo"] == []
    assert c.get(f"/equipo/en-linea/datos?usuario={g1_id}").status_code == 403
    login(c, "g2")
    assert c.get("/equipo/en-linea").status_code == 403
    # Fuera del horario no se guarda y la jornada se cierra sola
    with app.app_context():
        db.session.merge(Configuracion(clave="rastreo_dias", valor=""))
        db.session.merge(Configuracion(clave="rastreo_desde", valor="00:00"))
        db.session.merge(Configuracion(clave="rastreo_hasta", valor="00:00"))
        db.session.commit()
    login(c, "g1")
    r = c.post("/ubicacion", json={"lat": -2.92, "lng": -79.0}).get_json()
    assert r["activa"] is False
    with app.app_context():
        assert db.session.get(User, g1_id).jornada_desde is None
        assert UbicacionUsuario.query.filter_by(evento="fin").count() == 1
        # Las ubicaciones antiguas se borran pasado el plazo de conservación
        db.session.add(UbicacionUsuario(usuario_id=g1_id, latitud=0, longitud=0, fecha=datetime(2020, 1, 1)))
        db.session.commit()
        from crm.rastreo import depurar
        assert depurar() == 1
    # Horario configurable por el administrador
    login(c, "admin")
    c.post("/equipo/en-linea/horario", data={"dias": ["0", "1", "2", "3", "4", "5"], "desde": "07:00", "hasta": "19:00",
                                             "conservar": "60"})
    with app.app_context():
        from crm.rastreo import reglas
        assert reglas()["conservar"] == 60 and 5 in reglas()["dias"]


def test_documentos_cargados_por_causal_y_fecha(app):
    from crm.models import Documento

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40),
              ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 10)])
    with app.app_context():
        ops = {o.numero: (o.id, o.socio_id, o.asignado_a.usuario) for o in Operacion.query.all()}
    # Desde el celular (el CRM lo reconoce por el navegador del teléfono)
    movil = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) Mobile"}
    c.post("/documento/nuevo", data={"socio_id": ops["OP1"][1], "operacion_id": ops["OP1"][0], "tipo": "Pagaré",
                                     "archivo": (foto_jpg(), "pagare.jpg")}, content_type="multipart/form-data",
           headers=movil)
    c.post("/documento/nuevo", data={"socio_id": ops["OP1"][1], "tipo": "Cédula",
                                     "archivo": (BytesIO(b"%PDF-1.4"), "cedula.pdf")}, content_type="multipart/form-data")
    c.post("/documento/nuevo", data={"socio_id": ops["OP2"][1], "operacion_id": ops["OP2"][0], "tipo": "Pagaré",
                                     "archivo": (BytesIO(b"%PDF-1.4"), "otro.pdf")}, content_type="multipart/form-data")
    with app.app_context():
        assert Documento.query.filter_by(nombre_original="pagare.jpg").one().origen == "movil"
        assert Documento.query.filter_by(nombre_original="cedula.pdf").one().origen == "web"
    html = c.get("/documentos-cargados").get_data(as_text=True)
    assert "3 en total" in html and "Pagaré" in html and "Cédula" in html
    html = c.get("/documentos-cargados?causal=Pagaré").get_data(as_text=True)
    assert "pagare.jpg" in html and "otro.pdf" in html and "cedula.pdf" not in html
    assert html.index("otro.pdf") < html.index("pagare.jpg")  # el más reciente primero
    assert "pagare.jpg" in c.get("/documentos-cargados?origen=movil").get_data(as_text=True)
    assert "otro.pdf" not in c.get("/documentos-cargados?q=0401234567").get_data(as_text=True)
    xls = c.get("/documentos-cargados/exportar")
    ws = load_workbook(BytesIO(xls.data)).active
    assert ws.max_row >= 4 and "Causal / tipo" in [x.value for x in ws[1] + ws[2]]
    # Cada usuario solo ve los documentos de su cartera
    login(c, ops["OP1"][2])
    html = c.get("/documentos-cargados").get_data(as_text=True)
    assert "pagare.jpg" in html and "cedula.pdf" in html and "otro.pdf" not in html
    # La ficha agrupa por causal
    assert "Pagaré (1)" in c.get(f"/socio/{ops['OP1'][1]}").get_data(as_text=True)


def test_el_crm_funciona_las_24_horas_y_la_norma_solo_limita_el_contacto(app):
    from crm.models import Configuracion

    with app.app_context():
        for k, v in {"cumplimiento_dias": "", "cumplimiento_desde": "07:00", "cumplimiento_hasta": "07:01"}.items():
            db.session.merge(Configuracion(clave=k, valor=v))
        db.session.commit()
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    with app.app_context():
        op_id, socio_id = Operacion.query.one().id, Operacion.query.one().socio_id
    ficha = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "El CRM se usa las 24 horas" in ficha
    # Una llamada fuera de horario se bloquea, con la indicación de registrar la hora real
    r = c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "prejudicial", "interlocutor": "titular",
                                       "tipo": "Llamada telefónica", "resultado": "Promesa de pago", "observacion": "x"},
               follow_redirects=True)
    assert "se puede usar a cualquier hora" in r.get_data(as_text=True)
    # Lo que no es contacto con el socio se registra a cualquier hora: avance procesal y documentos
    with app.app_context():
        etapa = Catalogo_etapa()
    r = c.post("/gestion/nueva", data={"operacion_id": op_id, "categoria": "judicial", "estado_procesal": etapa,
                                       "observacion_procesal": "Escrito presentado"}, follow_redirects=True)
    assert "Registrado: Avance procesal" in r.get_data(as_text=True)
    r = c.post("/documento/nuevo", data={"socio_id": socio_id, "tipo": "Cédula",
                                         "archivo": (BytesIO(b"%PDF-1.4"), "c.pdf")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "1 documento(s) cargado(s)" in r.get_data(as_text=True)


def Catalogo_etapa():
    from crm.models import Catalogo
    return Catalogo.query.filter_by(grupo="estado_procesal", activo=True).first().valor


def imagen_firma(azul=True, marca=None, modelo=None, programa=None, dpi=None, gris=False):
    """Hoja blanca con texto negro y una firma (azul o negra), con los datos internos de una cámara o escáner."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1000, 700), (245, 244, 240))
    d = ImageDraw.Draw(img)
    for y in range(80, 400, 40):
        d.line([(80, y), (900, y)], fill=(30, 30, 30), width=4)  # renglones de texto
    tinta = (20, 50, 170) if azul else (25, 25, 25)
    for i in range(6):
        d.arc([(300 + i * 30, 470), (520 + i * 30, 600)], 200, 340, fill=tinta, width=5)  # firma
    if gris:
        img = img.convert("L")
    exif = img.getexif()
    if marca:
        exif[271] = marca
    if modelo:
        exif[272] = modelo
    if programa:
        exif[305] = programa
    b = BytesIO()
    img.save(b, "JPEG", exif=exif, **({"dpi": (dpi, dpi)} if dpi else {}))
    b.seek(0)
    return b


def test_firma_fisica_foto_o_escaneo_original_o_copia(app):
    from crm.imagenes import analizar, analizar_pdf
    from crm.models import Documento

    # Indicios: foto de celular con tinta azul; escaneo en blanco y negro sin color
    a = analizar(imagen_firma(marca="samsung", modelo="SM-A546E").getvalue(), "original")
    assert a["captura"] == "foto" and "SM-A546E" in a["equipo"] and a["nivel"] == "original" and not a["alerta"]
    a = analizar(imagen_firma(azul=False, programa="EPSON Scan", gris=True).getvalue(), "original")
    assert a["captura"] == "escaneo" and a["nivel"] == "copia" and "ORIGINAL" in a["alerta"]
    a = analizar(imagen_firma(azul=False, dpi=300).getvalue(), "copia")
    assert a["captura"] == "escaneo" and a["nivel"] == "copia" and a["alerta"] is None
    assert analizar_pdf(b"%PDF-1.4 ... /Producer (HP Scan) ...")["captura"] == "escaneo"
    assert analizar_pdf(b"%PDF-1.4 ... /Producer (Microsoft Word) ...")["captura"] == "digital"

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 10000, 40)])
    with app.app_context():
        socio_id = Operacion.query.one().socio_id
    # Hay que decir si es original o copia
    r = c.post("/documento/nuevo", data={"socio_id": socio_id, "tipo": "Acta transaccional", "firma_fisica": "1",
                                         "archivo": (imagen_firma(), "acta.jpg")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "original, copia simple o copia certificada" in r.get_data(as_text=True)
    # Se declara original, pero es un escaneo sin tinta de color: queda la alerta
    r = c.post("/documento/nuevo", data={"socio_id": socio_id, "tipo": "Acta transaccional", "firma_fisica": "1",
                                         "soporte": "original",
                                         "archivo": (imagen_firma(azul=False, programa="Canon ScanGear", gris=True), "acta.jpg")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "verifique que no sea una copia" in r.get_data(as_text=True)
    # Dos fotos del original con tinta azul, unidas en un PDF
    c.post("/documento/nuevo", data={"socio_id": socio_id, "tipo": "Pagaré", "firma_fisica": "1", "soporte": "original",
                                     "unir_pdf": "1", "archivo": [(imagen_firma(marca="Apple", modelo="iPhone 15"), "p1.jpg"),
                                                                  (imagen_firma(marca="Apple", modelo="iPhone 15"), "p2.jpg")]},
           content_type="multipart/form-data")
    with app.app_context():
        escaneo = Documento.query.filter_by(tipo="Acta transaccional").one()
        assert escaneo.firma_fisica and escaneo.soporte == "original" and escaneo.captura == "escaneo"
        assert escaneo.analisis_firma["alerta"]
        pagare = Documento.query.filter_by(tipo="Pagaré").one()
        assert pagare.nombre_original.endswith(".pdf") and pagare.captura == "foto"
        assert pagare.analisis_firma["nivel"] == "original" and pagare.analisis_firma["paginas"] == 2
    ficha = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Firma física · Original · Escaneo" in ficha and "Tinta azul" in ficha and "Revisar" in ficha
    lista = c.get("/documentos-cargados?soporte=revisar").get_data(as_text=True)
    assert "acta.jpg" in lista and "Pagaré_" not in lista
    ws = load_workbook(BytesIO(c.get("/documentos-cargados/exportar?soporte=cualquiera").data)).active
    encabezado = [x.value for x in ws[1] + ws[2]]
    assert "Firma física (soporte declarado)" in encabezado and ws.max_row >= 3


def test_el_historial_nunca_se_borra(app):
    from crm.models import Auditoria, Socio
    with app.app_context():
        s = Socio(cedula="0401234567", nombre="SOCIO HISTORIAL")
        db.session.add(s)
        db.session.flush()
        op = Operacion(socio_id=s.id, numero="H-1", tipo_cartera="extrajudicial")
        db.session.add(op)
        db.session.flush()
        g = Gestion(socio_id=s.id, operacion_id=op.id, usuario_id=User.query.first().id, tipo="Llamada")
        db.session.add(g)
        db.session.commit()
        db.session.delete(g)
        with pytest.raises(Exception, match="no se borra"):
            db.session.commit()
        db.session.rollback()
        assert Gestion.query.count() == 1
        with pytest.raises(Exception, match="no se borra"):
            Gestion.query.delete()
            db.session.commit()
        db.session.rollback()
        assert Gestion.query.count() == 1 and Auditoria.query.count() >= 0


def test_reclamo_con_acuerdo_cumplido_vuelve_a_cobranza_normal(app):
    from crm.models import AcuerdoReclamo, Reclamo
    from crm.reclamos import frena_automaticos

    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1000, 40)])
    with app.app_context():
        op = Operacion.query.one()
        op_id, socio_id = op.id, op.socio_id
    c.post(f"/socio/{socio_id}/reclamo", data={"causa": "Cobro indebido o doble cobro", "regla": "precaucion",
                                               "instrucciones": "Revisar antes de cobrar"})
    with app.app_context():
        rid = Reclamo.query.one().id
    c.post(f"/reclamo/{rid}/acuerdo", data={"tipo": "condiciones_originales", "descripcion": "Retorna a la tabla original",
                                            "monto_acordado": "100", "modo_cuotas": "iguales", "numero_cuotas": "1",
                                            "fecha_primera_cuota": hoy().isoformat()})
    with app.app_context():
        r = db.session.get(Reclamo, rid)
        assert r.estado_efectivo == "con_acuerdo" and r.regla_efectiva == "segun_establecido"
        assert frena_automaticos(db.session.get(Operacion, op_id))
        a = AcuerdoReclamo.query.one()
        aid, cid = a.id, a.cuotas[0].id
    c.post(f"/reclamo/acuerdo/{aid}/pago", data={"cuota_id": cid})
    with app.app_context():
        assert not db.session.get(Reclamo, rid).activo
        assert not frena_automaticos(db.session.get(Operacion, op_id))
