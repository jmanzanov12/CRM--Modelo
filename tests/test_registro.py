"""Registro de gestión: árbol de gestión, datos del juicio protegidos, pantalla en otra pestaña,
catálogos establecidos y exportaciones para cruzar en Excel."""
from io import BytesIO

from openpyxl import load_workbook

from crm.models import CambioJuicio, Catalogo, Gestion, Operacion, User, db
from tests.test_crm import app, login, subir  # noqa: F401 (fixture)

ENC = ("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo capital", "Interés", "Interés mora", "Otros",
       "Saldo total", "Días mora", "Número juicio", "Procedimiento")


def _cartera_judicial(c):
    r = subir(c, [("0401234567", "PEREZ JUAN", "J1", "Matriz", 1000, 120.5, 30.25, 10, 1160.75, 200, "10333-2026-00001", "Ejecutivo"),
                  ("0402222222", "LOPEZ ANA", "J2", "Norte", 500, 50, 5, 0, 555, 90, "", "")],
              tipo="judicial", encabezado=ENC)
    assert "Carga aplicada" in r.get_data(as_text=True)


def _op(app, numero):
    with app.app_context():
        o = Operacion.query.filter_by(numero=numero).one()
        return o.id, o.socio_id


def test_carga_trae_interes_mora_y_otros(app):
    c = app.test_client()
    login(c, "admin")
    _cartera_judicial(c)
    with app.app_context():
        o = Operacion.query.filter_by(numero="J1").one()
        assert (float(o.saldo_interes), float(o.saldo_mora), float(o.saldo_otros)) == (120.5, 30.25, 10)
        assert o.numero_juicio == "10333-2026-00001" and o.tipo_proceso == "ejecutivo"
    # Una carga posterior con otro N° de juicio no lo cambia: se mantiene y se avisa
    subir(c, [("0401234567", "PEREZ JUAN", "J1", "Matriz", 1000, 120.5, 30.25, 10, 1160.75, 210, "99999-2026-00009", "Ordinario"),
              ("0402222222", "LOPEZ ANA", "J2", "Norte", 500, 50, 5, 0, 555, 95, "", "")], tipo="judicial", encabezado=ENC)
    with app.app_context():
        o = Operacion.query.filter_by(numero="J1").one()
        assert o.numero_juicio == "10333-2026-00001" and o.tipo_proceso == "ejecutivo"


def test_arbol_de_gestion_y_campos_coherentes(app):
    c = app.test_client()
    login(c, "admin")
    _cartera_judicial(c)
    op, socio = _op(app, "J1")
    html = c.get(f"/socio/{socio}").get_data(as_text=True)
    # Un solo selector de tipo con las ramas: contacto, negociación y judicial (avance procesal)
    for texto in ('label="Contacto con el socio"', 'label="Negociación y acuerdos"', 'label="Judicial (avance procesal)"',
                  'data-rama="procesal"', ">Mediación<", ">Conciliación<", ">Acta transaccional<", ">Avance procesal<"):
        assert texto in html, texto
    assert 'data-cat="Mediación"' in html  # resultados propios de cada tipo
    # Con el socio en juicio se registra una llamada (gestión de cobranza), sin etapa procesal
    c.post("/gestion/nueva", data={"operacion_id": op, "tipo": "Llamada telefónica", "interlocutor": "titular",
                                   "resultado": "No contesta", "estado_procesal": "Citado"})
    # y una mediación
    c.post("/gestion/nueva", data={"operacion_id": op, "tipo": "Mediación", "resultado": "Audiencia de mediación señalada",
                                   "observacion": "Centro de mediación de la Función Judicial"})
    # y el avance procesal
    c.post("/gestion/nueva", data={"operacion_id": op, "tipo": "Avance procesal", "estado_procesal": "Citado",
                                   "observacion_procesal": "Razón de citación", "resultado": "No contesta"})
    with app.app_context():
        gs = Gestion.query.filter_by(operacion_id=op).order_by(Gestion.id).all()
        assert [(g.categoria, g.tipo) for g in gs] == [("prejudicial", "Llamada telefónica"), ("prejudicial", "Mediación"),
                                                      ("judicial", "Actuación procesal")]
        assert gs[0].estado_procesal is None and gs[2].resultado is None and gs[2].estado_procesal == "Citado"
        assert db.session.get(Operacion, op).estado_procesal == "Citado"


def test_numero_de_juicio_y_procedimiento_protegidos(app):
    c = app.test_client()
    login(c, "admin")
    _cartera_judicial(c)
    op, socio = _op(app, "J2")
    # La primera vez se guardan sin preguntar
    c.post(f"/operacion/{op}/juicio", data={"numero_juicio": "17230-2026-00500", "tipo_proceso": ""})
    c.post(f"/operacion/{op}/juicio", data={"numero_juicio": "17230-2026-00500", "tipo_proceso": "ejecutivo"})
    with app.app_context():
        o = db.session.get(Operacion, op)
        assert (o.numero_juicio, o.tipo_proceso) == ("17230-2026-00500", "ejecutivo")
        assert CambioJuicio.query.count() == 0
    # Cambiarlo por error: se rechaza y no cambia
    r = c.post(f"/operacion/{op}/juicio", data={"numero_juicio": "17230-2026-00501", "tipo_proceso": "ejecutivo"},
               follow_redirects=True)
    assert "Corregir datos del juicio" in r.get_data(as_text=True)
    # Confirmado pero sin motivo: tampoco
    r = c.post(f"/operacion/{op}/juicio", data={"numero_juicio": "17230-2026-00501", "confirmar_cambio_juicio": "1"},
               follow_redirects=True)
    assert "motivo" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Operacion, op).numero_juicio == "17230-2026-00500"
    # Con confirmación y motivo, cambia y queda en el historial (que no se borra)
    c.post(f"/operacion/{op}/juicio", data={"numero_juicio": "17230-2026-00501", "tipo_proceso": "monitorio",
                                           "confirmar_cambio_juicio": "1", "motivo_cambio_juicio": "Error de digitación"})
    with app.app_context():
        o = db.session.get(Operacion, op)
        assert (o.numero_juicio, o.tipo_proceso) == ("17230-2026-00501", "monitorio")
        cambios = CambioJuicio.query.order_by(CambioJuicio.id).all()
        assert [(x.campo, x.anterior, x.nuevo) for x in cambios] == [
            ("numero_juicio", "17230-2026-00500", "17230-2026-00501"), ("tipo_proceso", "ejecutivo", "monitorio")]
        assert cambios[0].motivo == "Error de digitación" and cambios[0].usuario.usuario == "admin"
        db.session.delete(cambios[0])
        try:
            db.session.flush()
            assert False, "el historial de cambios de juicio no debe borrarse"
        except Exception:
            db.session.rollback()
    html = c.get(f"/socio/{socio}").get_data(as_text=True)
    assert "Cambios de N° de juicio / procedimiento" in html and "Error de digitación" in html


def test_pantalla_de_registro_en_otra_pestana(app):
    c = app.test_client()
    login(c, "admin")
    _cartera_judicial(c)
    op, socio = _op(app, "J1")
    ficha = c.get(f"/socio/{socio}").get_data(as_text=True)
    assert f"/socio/{socio}/registrar" in ficha and "btnExpandir" in ficha
    html = c.get(f"/socio/{socio}/registrar").get_data(as_text=True)
    for texto in ("Nueva gestión", 'id="modalAcuerdo"', 'id="modalPago"', 'id="modalPlazo"', 'id="modalGasto"',
                  'id="modalDocumento"', "Interés", "Últimas gestiones"):
        assert texto in html, texto
    # Al guardar desde esa pestaña se vuelve a la misma pantalla
    r = c.post("/gestion/nueva", data={"operacion_id": op, "tipo": "Visita domiciliaria", "interlocutor": "titular",
                                       "resultado": "Promesa de pago", "volver": f"/socio/{socio}/registrar"})
    assert r.status_code == 302 and r.location.startswith(f"/socio/{socio}/registrar")
    r = c.post("/pago/nuevo", data={"operacion_id": op, "monto": "50", "volver": f"/socio/{socio}/registrar"})
    assert r.location.startswith(f"/socio/{socio}/registrar")
    # «Ampliar» abre el mismo registro dentro de la ficha (sin menú) y al guardar sigue ampliado
    assert f"/socio/{socio}/registrar?embebido=1" in ficha and "Cerrar y volver a la ficha" in ficha
    emb = c.get(f"/socio/{socio}/registrar?embebido=1").get_data(as_text=True)
    assert 'class="embebido"' in emb and "Ver la ficha completa" not in emb and "Nueva gestión" in emb
    r = c.post("/pago/nuevo", data={"operacion_id": op, "monto": "20", "volver": f"/socio/{socio}/registrar?embebido=1"})
    assert r.location.startswith(f"/socio/{socio}/registrar?embebido=1")
    # Un «volver» a otro sitio se ignora
    r = c.post("/pago/nuevo", data={"operacion_id": op, "monto": "5", "volver": "//malo.com/socio/1/registrar"})
    assert "malo.com" not in r.location


def test_establecidas_no_se_cambian_y_admin_agrega(app):
    c = app.test_client()
    login(c, "admin")
    with app.app_context():
        cogep = Catalogo.query.filter_by(grupo="estado_procesal", valor="Demanda presentada").one()
        llamada = Catalogo.query.filter_by(grupo="gestion_prejudicial", valor="Llamada telefónica").one()
        assert cogep.fijo and llamada.fijo
        ids = (cogep.id, llamada.id)
    for i in ids:
        r = c.post("/admin/catalogos", data={"accion": "alternar", "id": i}, follow_redirects=True)
        assert "no se puede cambiar" in r.get_data(as_text=True)
    with app.app_context():
        assert all(db.session.get(Catalogo, i).activo for i in ids)
    # El administrador agrega un tipo en la rama de negociación y un resultado propio
    c.post("/admin/catalogos", data={"accion": "agregar", "grupo": "gestion_prejudicial", "categoria": "negociacion",
                                     "valor": "Novación"})
    c.post("/admin/catalogos", data={"accion": "agregar", "grupo": "resultado", "categoria": "Novación",
                                     "valor": "Novación aprobada"})
    with app.app_context():
        t = Catalogo.query.filter_by(valor="Novación").one()
        r = Catalogo.query.filter_by(valor="Novación aprobada").one()
        assert (t.categoria, t.fijo, r.categoria) == ("negociacion", False, "Novación")
        tid = t.id
    # Lo agregado se puede desactivar (no se borra)
    c.post("/admin/catalogos", data={"accion": "alternar", "id": tid})
    with app.app_context():
        assert db.session.get(Catalogo, tid).activo is False
    html = c.get("/admin/catalogos").get_data(as_text=True)
    assert "Árbol de gestión" in html and "Establecida" in html and "Novación" in html


def test_exportar_juicios_y_base_cruzable(app):
    c = app.test_client()
    login(c, "admin")
    _cartera_judicial(c)
    op, _ = _op(app, "J1")
    c.post("/gestion/nueva", data={"operacion_id": op, "tipo": "Avance procesal", "estado_procesal": "Citado"})
    c.post("/acuerdo/nuevo", data={"operacion_id": op, "tipo": "acta", "monto_total": "900", "cuota_inicial": "100",
                                   "numero_cuotas": "4", "frecuencia_dias": "30"})
    c.post("/pago/nuevo", data={"operacion_id": op, "monto": "100"})
    assert "Exportar a Excel" in c.get("/exportar").get_data(as_text=True)
    r = c.get("/exportar/juicios")
    ws = load_workbook(BytesIO(r.data)).active
    enc = [x.value for x in ws[1]]
    assert enc[:3] == ["Cédula", "Socio", "Operación"]
    for col in ("N° juicio", "Etapa procesal", "Capital", "Interés", "Interés de mora", "Otros", "Saldo total", "Procedimiento"):
        assert col in enc, col
    filas = {f[2]: dict(zip(enc, f)) for f in ws.iter_rows(min_row=2, values_only=True)}
    j1 = filas["J1"]
    assert j1["Cédula"] == "0401234567" and j1["N° juicio"] == "10333-2026-00001" and j1["Etapa procesal"] == "Citado"
    assert (j1["Interés"], j1["Interés de mora"], j1["Otros"], j1["Saldo total"]) == (120.5, 30.25, 10, 1160.75)
    r = c.get("/exportar/base")
    wb = load_workbook(BytesIO(r.data))
    for hoja in ("Socios", "Operaciones", "Juicios", "Gestiones", "Acuerdos", "Pagos", "Cambios de juicio", "Alivios"):
        assert hoja in wb.sheetnames, hoja
    g = wb["Gestiones"]
    assert [x.value for x in g[1]][:2] == ["Cédula", "Operación"] and g.max_row >= 2
    assert wb["Cuotas de acuerdos"].max_row == 6 and wb["Pagos"].max_row == 2 and wb["Acuerdos"].max_row == 2
    # Los usuarios solo exportan lo que ven
    with app.app_context():
        dueno = Operacion.query.filter_by(numero="J1").one().asignado_a.usuario
        otro = next(u.usuario for u in User.query.filter_by(rol="abogado") if u.usuario != dueno)
    login(c, otro)
    ws = load_workbook(BytesIO(c.get("/exportar/juicios").data)).active
    assert "J1" not in [f[2] for f in ws.iter_rows(min_row=2, values_only=True)]


def test_historial_completo_del_socio_para_quien_lo_tiene(app):
    c = app.test_client()
    login(c, "admin")
    r = subir(c, [("0401234567", "PEREZ JUAN", "E1", "Matriz", 0, 0, 0, 0, 900, 40, "", "")], encabezado=ENC)
    assert "Carga aplicada" in r.get_data(as_text=True)
    _cartera_judicial(c)
    e1, socio = _op(app, "E1")
    c.post("/gestion/nueva", data={"operacion_id": e1, "tipo": "Llamada telefónica", "interlocutor": "titular",
                                   "resultado": "No contesta", "observacion": "Gestión extrajudicial previa"})
    with app.app_context():
        abogado = Operacion.query.filter_by(numero="J1").one().asignado_a
        nombre_admin = User.query.filter_by(usuario="admin").one().nombre
    login(c, abogado.usuario)
    html = c.get(f"/socio/{socio}").get_data(as_text=True)
    assert "Gestión extrajudicial previa" in html and nombre_admin in html
