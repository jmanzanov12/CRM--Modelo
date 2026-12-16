"""Calificación de riesgo, resumen de la deuda en la ficha y reportes de casos."""
from io import BytesIO

from openpyxl import load_workbook

from crm import es_rojo
from crm.models import Acuerdo, Operacion, Pago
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
    assert not any(es_rojo(c) for c in ("#1b2a41", "#2f5d8a", "#0f5e4f", "#f2b705", "#6c757d", "#000000", "#ffffff"))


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
    assert "Casos con acuerdo vigente" in html and "Acuerdos vigentes verbales" in html
    assert "Casos con número de juicio" in html and "Calificación de riesgo" in html
    r = c.get("/tablero/exportar")
    wb = load_workbook(BytesIO(r.data))
    casos = {f[0]: f[1] for f in wb["Casos"].iter_rows(min_row=2, values_only=True)}
    assert casos["Casos activos"] == 4 and casos["Casos con acuerdo vigente"] == 2
    assert casos["Casos sin acuerdo"] == 2 and casos["Acuerdos vigentes verbales"] == 1
    assert casos["Acuerdos vigentes formales (escritos y firmados)"] == 1 and casos["Actas transaccionales vigentes"] == 1
    assert casos["Casos con número de juicio"] == 1 and casos["Casos con juicio y acuerdo"] == 1
    assert casos["Casos con cuotas atrasadas"] == 3 and casos["Casos al día (0 días de mora)"] == 1
    calif = {f[0]: f[1] for f in wb["Calificación de riesgo"].iter_rows(min_row=2, values_only=True)}
    assert calif == {"A1": 1, "B1": 2, "E": 1}
    pagos = list(wb["Pagos por calificación"].iter_rows(min_row=2, values_only=True))
    assert pagos[0][0] == "E" and pagos[0][2] == 1 and float(pagos[0][4]) == 1000
    formas = {f[0]: f[1] for f in wb["Acuerdos por forma"].iter_rows(min_row=2, values_only=True)}
    assert formas == {"Formal": 1, "Verbal": 1}
    for hoja in ("Agencia", "Producto", "Responsable", "Situación (juicio y acuerdo)", "Tipo de proceso"):
        assert hoja[:31] in wb.sheetnames
