"""Calificación de riesgo, resumen de la deuda en la ficha y reportes de casos."""
from io import BytesIO

from openpyxl import load_workbook

from crm import es_rojo
from crm.models import Acuerdo, Operacion, Pago, db
from crm.riesgo import calcular, calificacion, segmento
from tests.test_crm import app, excel, login  # noqa: F401 (fixture)


def test_tabla_de_calificacion_seps():
    # Consumo y microcrédito
    assert [calcular(d, "Consumo") for d in (0, 1, 15, 16, 30, 31, 45, 46, 60, 61, 75, 76, 90, 91, 120, 121)] == \
        ["A1", "A2", "A2", "A3", "A3", "B1", "B1", "B2", "B2", "C1", "C1", "C2", "C2", "D", "D", "E"]
    assert calcular(50, "MICROCREDITO MINORISTA") == "B2"
    # Productivo y educativo
    assert [calcular(d, "Productivo pymes") for d in (0, 15, 30, 60, 90, 120, 180, 360, 361)] == \
        ["A1", "A2", "A3", "B1", "B2", "C1", "C2", "D", "E"]
    # Vivienda / inmobiliario
    assert [calcular(d, "Vivienda de interés público") for d in (0, 30, 60, 120, 180, 210, 270, 450, 451)] == \
        ["A1", "A2", "A3", "B1", "B2", "C1", "C2", "D", "E"]
    assert segmento("Crédito educativo") == "educativo" and segmento(None) == "consumo"
    # La del core manda
    assert calificacion(200, "Consumo", "b-1") == "B1" and calificacion(5, "Consumo", "XX") == "A2"


def test_rojo_reservado_para_alertas():
    assert all(es_rojo(c) for c in ("#7a0019", "#d62828", "#ff0000", "#b22222", "#e63946"))
    assert not any(es_rojo(c) for c in ("#1b2a41", "#2f5d8a", "#123b6d", "#f2b705", "#6c757d", "#000000", "#ffffff"))


def _cargar(c):
    archivo = excel([
        ("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1500, 1200, 40, 3, "Consumo", "", "", ""),
        ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 100, 10, 1, "Microcrédito", "", "", "B1"),
        ("0403333333", "RUIZ LUIS", "OP3", "Norte", 5000, 5000, 200, 8, "Consumo", "17230-2026-00123", "Ejecutivo",
         ""),
        ("0404444444", "MORA EVA", "OP4", "Matriz", 300, 0, 0, 0, "Consumo", "", "", ""),
    ], encabezado=("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo total", "Saldo vencido", "Días mora",
                   "Cuotas vencidas", "Producto", "Número de juicio", "Tipo de proceso", "Calificación"))
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "completa",
                                "archivo": (archivo, "cartera.xlsx")}, content_type="multipart/form-data",
               follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)


def test_ficha_resumen_calificacion_y_pago(app):
    c = app.test_client()
    login(c, "admin")
    _cargar(c)
    with app.app_context():
        op1 = Operacion.query.filter_by(numero="OP1").one()
        op2 = Operacion.query.filter_by(numero="OP2").one()
        assert op1.calificacion_riesgo == "B1"  # 40 días, consumo
        assert op2.calificacion == "B1" and op2.calificacion_riesgo == "B1"  # viene del core
        op1_id, socio1 = op1.id, op1.socio_id
    c.post("/acuerdo/nuevo", data={"operacion_id": op1_id, "tipo": "acuerdo", "formalidad": "verbal",
                                   "monto_total": "1000", "cuota_inicial": "200", "numero_cuotas": "4",
                                   "frecuencia_dias": "30"})
    c.post("/pago/nuevo", data={"operacion_id": op1_id, "monto": "200"})
    with app.app_context():
        assert Acuerdo.query.one().formalidad == "verbal"
        p = Pago.query.one()
        assert p.calificacion == "B1" and p.dias_mora == 40  # en qué calificación pagó
    html = c.get(f"/socio/{socio1}").get_data(as_text=True)
    for texto in ("Saldo total de la obligación", "$ 1,500.00", "Saldo vencido", "$ 1,200.00", "Cuotas atrasadas",
                  "Calificación de riesgo", "B1", "Riesgo potencial", "Acuerdo de pago · Verbal", "pagó en B1",
                  "Juicio", "No tiene"):
        assert texto in html, texto


def test_tablero_casos_y_riesgo(app):
    c = app.test_client()
    login(c, "admin")
    _cargar(c)
    with app.app_context():
        ids = {o.numero: o.id for o in Operacion.query}
    c.post("/acuerdo/nuevo", data={"operacion_id": ids["OP1"], "tipo": "acuerdo", "formalidad": "verbal",
                                   "monto_total": "500", "cuota_inicial": "500", "numero_cuotas": "0"})
    c.post("/acuerdo/nuevo", data={"operacion_id": ids["OP3"], "tipo": "acta", "monto_total": "4000",
                                   "cuota_inicial": "4000", "numero_cuotas": "0"})
    c.post("/pago/nuevo", data={"operacion_id": ids["OP3"], "monto": "1000"})
    html = c.get("/tablero?seccion=casos").get_data(as_text=True)
    assert "Socios/clientes con acuerdo vigente" in html and "Acuerdos vigentes verbales" in html
    assert "Socios/clientes con número de juicio" in html and "Calificación de riesgo" in html
    r = c.get("/tablero/exportar")
    wb = load_workbook(BytesIO(r.data))
    casos = {f[0]: f[1] for f in wb["Socios y clientes"].iter_rows(min_row=2, values_only=True)}
    assert casos["Socios/clientes activos"] == 4 and casos["Socios/clientes con acuerdo vigente"] == 2
    assert casos["Socios/clientes sin acuerdo"] == 2 and casos["Acuerdos vigentes verbales"] == 1
    assert casos["Acuerdos vigentes formales (escritos y firmados)"] == 1 and casos["Actas transaccionales vigentes"] == 1
    assert casos["Socios/clientes con número de juicio"] == 1 and casos["Socios/clientes con juicio y acuerdo"] == 1
    assert casos["Socios/clientes con cuotas atrasadas"] == 3 and casos["Socios/clientes al día (0 días de mora)"] == 1
    calif = {f[0]: f[1] for f in wb["Calificación de riesgo"].iter_rows(min_row=2, values_only=True)}
    assert calif == {"A1": 1, "B1": 2, "E": 1}
    pagos = list(wb["Pagos por calificación"].iter_rows(min_row=2, values_only=True))
    assert pagos[0][0] == "E" and pagos[0][2] == 1 and float(pagos[0][4]) == 1000
    formas = {f[0]: f[1] for f in wb["Acuerdos por forma"].iter_rows(min_row=2, values_only=True)}
    assert formas == {"Formal": 1, "Verbal": 1}
    for hoja in ("Agencia", "Producto", "Responsable", "Situación (juicio y acuerdo)", "Tipo de proceso"):
        assert hoja[:31] in wb.sheetnames


def _carga(c, filas):
    archivo = excel(filas, encabezado=("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo total",
                                       "Saldo vencido", "Días mora", "Cuotas vencidas", "Producto", "Calificación"))
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "completa",
                                "archivo": (archivo, "cartera.xlsx")}, content_type="multipart/form-data",
               follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)


def test_evolucion_y_transicion_de_calificacion(app):
    """Transición entre cortes, cuánto se recuperó de cada calificación y evolutivo del socio con días de mora."""
    from datetime import timedelta

    from crm.models import Carga, CargaDetalle, Socio, db
    from crm.utils import ahora
    c = app.test_client()
    login(c, "admin")
    # Corte 1 (hace 45 días, antes del periodo del tablero)
    _carga(c, [
        ("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1500, 300, 40, 2, "Consumo", ""),      # B1
        ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 100, 10, 1, "Consumo", ""),         # A2
        ("0403333333", "RUIZ LUIS", "OP3", "Norte", 600, 600, 100, 4, "Consumo", ""),        # D
    ])
    with app.app_context():
        primera = Carga.query.one()
        primera.fecha = ahora() - timedelta(days=45)
        d = CargaDetalle.query.filter_by(numero_operacion="OP1").one()
        assert d.calificacion == "B1" and d.calificacion_anterior is None
        db.session.commit()
    # Corte 2: OP1 paga y mejora a A2, OP2 empeora a B2, OP3 sale (canceló), OP4 ingresa.
    _carga(c, [
        ("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1000, 0, 10, 0, "Consumo", ""),
        ("0402222222", "LOPEZ ANA", "OP2", "Norte", 800, 300, 50, 2, "Consumo", ""),
        ("0404444444", "MORA EVA", "OP4", "Matriz", 300, 0, 0, 0, "Consumo", "A1"),
    ])
    with app.app_context():
        d = CargaDetalle.query.join(Carga).filter(CargaDetalle.numero_operacion == "OP1").order_by(Carga.fecha.desc()).first()
        assert (d.calificacion_anterior, d.calificacion) == ("B1", "A2")
        socio1 = Socio.query.filter_by(cedula="0401234567").one().id

    html = c.get("/tablero?seccion=riesgo").get_data(as_text=True)
    for texto in ("Matriz de transición", "¿Cuánto de la cartera de cada calificación se recuperó?",
                  "¿Con cuántos días de mora pagan?", "Evolución de la cartera por calificación", "mt-mejor", "mt-peor"):
        assert texto in html, texto

    wb = load_workbook(BytesIO(c.get("/tablero/exportar").data))
    matriz = {f[0]: f[1:] for f in wb["Matriz de transición"].iter_rows(values_only=True)}
    cols = list(matriz.pop("Al inicio / al final"))
    celda = lambda fila, col: matriz[fila][cols.index(col)]  # noqa: E731
    assert celda("B1", "A2") == 1 and celda("A2", "B2") == 1 and celda("D", "Salió") == 1 and celda("Ingresó", "A1") == 1
    mov = {f[0]: f[1] for f in wb["Movimiento de calificación"].iter_rows(min_row=2, values_only=True)}
    assert mov == {"Mejoraron": 1, "Empeoraron": 1, "Salieron": 1, "Ingresaron": 1}
    coh = {f[0]: f for f in wb["Migración por calificación"].iter_rows(min_row=2, values_only=True)}
    assert float(coh["B1"][2]) == 1500 and float(coh["B1"][3]) == 500 and coh["B1"][4] == 33.3  # 500 de 1.500
    assert float(coh["D"][3]) == 600 and coh["D"][4] == 100.0 and coh["D"][7] == 1
    rec = {f[0]: f for f in wb["Recuperación por calificación"].iter_rows(min_row=2, values_only=True)}
    assert float(rec["B1"][5]) == 500 and rec["B1"][7] == 40 and float(rec["D"][5]) == 600 and rec["D"][7] == 100
    tramos = {f[0]: float(f[2]) for f in wb["Días de mora al pagar"].iter_rows(min_row=2, values_only=True)}
    assert tramos == {"31 a 60": 500, "91 a 180": 600}
    evol = list(wb["Evolución por calificación"].iter_rows(min_row=2, values_only=True))
    assert len(evol) == 2

    ficha = c.get(f"/socio/{socio1}").get_data(as_text=True)
    for texto in ("Evolución de la calificación de riesgo", "Pagó en:", "Bajó el saldo entre cargas", "Peor:"):
        assert texto in ficha, texto
    hist = load_workbook(BytesIO(c.get(f"/socio/{socio1}/exportar").data))
    filas = list(hist["Saldos y calificación por carga"].iter_rows(min_row=2, values_only=True))
    assert [f[10:13] for f in filas] == [(None, "B1", None), ("B1", "A2", "mejoró")]


def test_estado_de_cartera_por_dias_y_castigo():
    from crm.riesgo import estado_cartera, normalizar_estado_cartera
    assert [estado_cartera(d) for d in (0, 1, 30, 31, 180, 181, 900)] == \
        ["preventiva", "vigente", "vigente", "resolucion", "resolucion", "vencida", "vencida"]
    # Lo que marca el core manda sobre los días de mora (columna «estado» del corte de Alianza).
    assert estado_cartera(400, "CASTIGADO") == "castigada" and estado_cartera(400, "SI") == "castigada"
    assert estado_cartera(250, "RESOLUCION") == "resolucion" and estado_cartera(120, "VENCIDA") == "vencida"
    assert estado_cartera(0, "VIGENTE") == "preventiva" and estado_cartera(12, "VIGENTE") == "vigente"
    assert normalizar_estado_cartera("NO") is None and normalizar_estado_cartera(0) is None


def test_tablero_por_estado_de_cartera_con_juicio_paralelo(app):
    c = app.test_client()
    login(c, "admin")
    archivo = excel([
        ("0401234567", "PEREZ JUAN", "OP1", 1000, 0, "", ""),
        ("0402222222", "LOPEZ ANA", "OP2", 800, 12, "", ""),
        ("0403333333", "RUIZ LUIS", "OP3", 5000, 200, "17230-2026-00123", ""),
        ("0404444444", "MORA EVA", "OP4", 3000, 700, "17230-2025-00999", "CASTIGADO"),
        ("0405555555", "SOLIS PIA", "OP5", 2000, 90, "", ""),
    ], encabezado=("Identificación", "nombreCompleto", "Operación", "TotalaCancelar", "diasMoraCapital",
                   "Número de juicio", "Castigado"))
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "completa",
                                "archivo": (archivo, "cartera.xlsx")}, content_type="multipart/form-data",
               follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)
    html = c.get("/tablero?seccion=riesgo").get_data(as_text=True)
    assert "Cartera total cargada" in html and "Cartera vigente cargada" not in html
    assert "¿Cómo está la cartera hoy?" in html and "¿Cómo se movió la cartera" in html
    from crm.tablero import indicadores, _filtros
    with app.test_request_context("/tablero"):
        from flask_login import login_user
        from crm.models import User
        login_user(User.query.filter_by(usuario="admin").one())
        est = {x["estado"]: x for x in indicadores(_filtros())["estados_cartera"]}
    assert [est[e]["casos"] for e in ("preventiva", "vigente", "resolucion", "vencida", "castigada")] == [1, 1, 1, 1, 1]
    # El juicio va en paralelo: la vencida y la castigada tienen juicio, las demás no.
    assert est["vencida"]["con_juicio"] == 1 and est["castigada"]["con_juicio"] == 1 and est["resolucion"]["con_juicio"] == 0
    wb = load_workbook(BytesIO(c.get("/tablero/exportar").data))
    assert "Estado de la cartera" in wb.sheetnames and "Movimiento entre estados" in wb.sheetnames


def test_reporte_de_castigados_y_corte_diario_no_se_retiran_entre_si(app):
    from crm.importer import procesar_carga
    from crm.models import User
    with app.app_context():
        admin = User.query.filter_by(usuario="admin").one()
        normal = [{"cedula": "0401234567", "nombre": "A", "numero_operacion": "N1", "saldo_total": 100, "dias_mora": 0,
                   "estado_cartera": "VIGENTE"}]
        castigo = [{"cedula": "0402222222", "nombre": "B", "numero_operacion": "C1", "saldo_total": 900, "dias_mora": 800,
                    "estado_cartera": "CASTIGADA"}]
        procesar_carga(normal, "extrajudicial", admin)
        procesar_carga(castigo, "extrajudicial", admin)   # reporte de castigados: no retira N1
        procesar_carga(normal, "extrajudicial", admin)    # corte diario: no retira C1
        estados = {o.numero: (o.estado, o.estado_cartera) for o in Operacion.query.all()}
        assert estados["N1"][0] == "activa" and estados["C1"] == ("activa", "castigada")
        procesar_carga(normal + castigo[:0] + [dict(castigo[0], numero_operacion="C2")], "extrajudicial", admin)
        assert Operacion.query.filter_by(numero="C1").one().estado == "retirada"  # el nuevo reporte ya no la trae


def test_fecha_del_corte_desde_el_nombre_del_archivo():
    from datetime import date
    from crm.historico import fecha_de_nombre
    assert fecha_de_nombre("Cartera 17 diciembre 2026 8 am.xlsx") == date(2026, 12, 17)
    assert fecha_de_nombre("Cartera noviembre 2023.xlsx") == date(2023, 11, 30)
    assert fecha_de_nombre("Cartera al 10 de agosto de 2023.xlsx") == date(2023, 8, 10)
    assert fecha_de_nombre("corte_2026-03-05.csv") == date(2026, 3, 5)
    assert fecha_de_nombre("cartera.xlsx") is None


def test_carga_historica_y_tablero_por_fechas_y_comparativo(app):
    from datetime import date, timedelta
    from crm.historico import procesar_historica
    from crm.importer import procesar_carga
    from crm.models import Carga, User
    from crm.utils import hoy
    c = app.test_client()
    login(c, "admin")
    with app.app_context():
        admin = User.query.filter_by(usuario="admin").one()
        actual = [{"cedula": "0401234567", "nombre": "A", "numero_operacion": "N1", "saldo_total": 100, "dias_mora": 0}]
        procesar_carga(actual, "extrajudicial", admin)
        anterior = hoy().replace(day=1) - timedelta(days=3)
        viejo = [{"cedula": "0401234567", "nombre": "A", "numero_operacion": "N1", "saldo_total": 500, "dias_mora": 45,
                  "estado_cartera": "RESOLUCION"},
                 {"cedula": "0402222222", "nombre": "B", "numero_operacion": "V9", "saldo_total": 900, "dias_mora": 300,
                  "estado_cartera": "VENCIDA"}]
        carga = procesar_historica(viejo, "extrajudicial", admin, anterior, "Cartera vieja.xlsx")
        assert carga.modo == "historica" and carga.fecha.date() == anterior
        # La cartera actual no cambió: N1 sigue activa con su saldo de hoy; V9 quedó como retirada (historia).
        n1, v9 = Operacion.query.filter_by(numero="N1").one(), Operacion.query.filter_by(numero="V9").one()
        assert n1.estado == "activa" and float(n1.saldo_total) == 100 and v9.estado == "retirada"
        assert Carga.query.count() == 2
    html = c.get(f"/tablero?vista=dia&fecha={anterior.isoformat()}").get_data(as_text=True)
    assert "¿Cómo estaba la cartera" in html and "1,400.00" in html
    mes_ant, mes_act = f"{anterior:%Y-%m}", f"{hoy():%Y-%m}"
    html = c.get(f"/tablero?vista=comparar&periodo={mes_act}&periodo_b={mes_ant}").get_data(as_text=True)
    assert "Comparativo:" in html and "Saldo en resolución" in html
    html = c.get("/tablero?vista=anio&seccion=riesgo").get_data(as_text=True)
    assert "Tendencia: saldo por estado" in html
    wb = load_workbook(BytesIO(c.get(f"/tablero/exportar?vista=comparar&periodo={mes_act}&periodo_b={mes_ant}").data))
    assert wb.sheetnames[0] == "Comparativo" and "Tendencia 12 meses" in wb.sheetnames
    filas = {r[0]: r for r in wb["Comparativo"].iter_rows(values_only=True)}
    assert filas["Cartera total"][1] == 1400 and filas["Cartera total"][2] == 100


def test_explicacion_de_la_calificacion():
    from types import SimpleNamespace as Op

    from crm.riesgo import explicacion
    assert explicacion(Op(calificacion=None, producto="Consumo", dias_mora=360)).startswith("E: calculada")
    t = explicacion(Op(calificacion=None, producto="Vivienda", dias_mora=360))
    assert t.startswith("D:") and "271 a 450 días" in t and "E desde 451" in t
    assert "envía el core" in explicacion(Op(calificacion="D", producto="Consumo", dias_mora=360))


def test_tablero_cuenta_socios_no_operaciones(app):
    """Un socio/cliente con dos operaciones cuenta una sola vez; las operaciones van aparte."""
    c = app.test_client()
    login(c, "admin")
    _cargar(c)
    with app.app_context():
        op1, op2 = Operacion.query.filter_by(numero="OP1").one(), Operacion.query.filter_by(numero="OP2").one()
        op2.socio_id = op1.socio_id
        db.session.commit()
        id1 = op1.id
    c.post("/acuerdo/nuevo", data={"operacion_id": id1, "tipo": "acuerdo", "formalidad": "verbal",
                                   "monto_total": "500", "cuota_inicial": "500", "numero_cuotas": "0"})
    wb = load_workbook(BytesIO(c.get("/tablero/exportar").data))
    n = {f[0]: f[1] for f in wb["Socios y clientes"].iter_rows(min_row=2, values_only=True)}
    assert n["Socios/clientes activos"] == 3
    assert n["Socios/clientes con acuerdo vigente"] == 1 and n["Socios/clientes sin acuerdo"] == 2
    html = c.get("/tablero?seccion=casos").get_data(as_text=True)
    assert "4 operaciones" in html
    for url in ("/tablero", "/tablero?seccion=casos", "/tablero?seccion=riesgo", "/seguimiento"):
        assert " casos " not in c.get(url).get_data(as_text=True).lower()
