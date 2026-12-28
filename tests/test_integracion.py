"""Integración con cores antiguos y modernos, eventos en línea y exportaciones."""
import hashlib
import hmac
import json
import os
import struct
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO

from openpyxl import load_workbook

from crm.models import ApiKey, Configuracion, EventoIntegracion, Operacion, Pago, db
from tests.test_crm import app, login, subir  # noqa: F401 (fixture)


def _post_carga(c, contenido, nombre, perfil=""):
    return c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "completa", "perfil": perfil,
                                   "archivo": (BytesIO(contenido), nombre)},
                  content_type="multipart/form-data", follow_redirects=True)


def _dbf(campos, registros):
    """Arma un .dbf de dBase III (FoxPro) mínimo: campos = [(nombre, tipo, largo)]."""
    largo_reg = 1 + sum(c[2] for c in campos)
    largo_cab = 32 + 32 * len(campos) + 1
    cab = struct.pack("<BBBBIHH", 3, 126, 12, 15, len(registros), largo_cab, largo_reg) + b"\x00" * 17 + b"\x03" \
        + b"\x00" * 2
    for nombre, tipo, largo in campos:
        cab += nombre.encode().ljust(11, b"\x00") + tipo.encode() + b"\x00" * 4 + bytes([largo, 0]) + b"\x00" * 14
    cab += b"\x0D"
    cuerpo = b"".join(b" " + b"".join(str(v).encode("cp1252").ljust(c[2])[:c[2]] for v, c in zip(r, campos))
                      for r in registros)
    return cab + cuerpo + b"\x1A"


def test_formatos_de_cores_antiguos_y_modernos(app):
    c = app.test_client()
    login(c, "admin")
    # 1) CSV de Windows (ANSI) con punto y coma, montos con coma decimal y una línea de título
    csv_ansi = ("REPORTE DE CARTERA AL 15/12/2026\nIdentificación;Nombres;Operación;Agencia;Saldo total;Días mora\n"
                "0401234567;PEÑA MUÑOZ JOSÉ;OP-CSV;Matriz;1.234,56;40\n").encode("cp1252")
    assert "Carga aplicada" in _post_carga(c, csv_ansi, "cartera.csv").get_data(as_text=True)
    with app.app_context():
        op = Operacion.query.filter_by(numero="OP-CSV").one()
        assert op.socio.nombre == "PEÑA MUÑOZ JOSÉ" and float(op.saldo_total) == 1234.56
    # 2) Texto separado por barras
    txt = "cedula|nombre|numero_operacion|saldo_total\n0401234567|PEÑA MUÑOZ JOSÉ|OP-TXT|10.5\n".encode()
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "parcial",
                                "archivo": (BytesIO(txt), "core.txt")}, content_type="multipart/form-data",
               follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)
    # 3) FoxPro .dbf
    dbf = _dbf([("CEDULA", "C", 10), ("NOMBRE", "C", 30), ("OPERACION", "C", 10), ("SALDO", "N", 10)],
               [("0401234567", "PEÑA MUÑOZ JOSÉ", "OP-DBF", "99.90")])
    r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "parcial",
                                "archivo": (BytesIO(dbf), "CARTERA.DBF")}, content_type="multipart/form-data",
               follow_redirects=True)
    assert "Carga aplicada" in r.get_data(as_text=True)
    # 4) XML y 5) JSON
    xml = (b'<?xml version="1.0"?><cartera><credito><cedula>0401234567</cedula><nombre>PENA JOSE</nombre>'
           b'<numero_operacion>OP-XML</numero_operacion><saldo_total>5</saldo_total></credito></cartera>')
    js = json.dumps({"datos": [{"cedula": "0401234567", "nombre": "PENA JOSE", "numero_operacion": "OP-JSON"}]})
    for contenido, nombre in ((xml, "cartera.xml"), (js.encode(), "cartera.json")):
        r = c.post("/cargas", data={"tipo_cartera": "extrajudicial", "modo": "parcial",
                                    "archivo": (BytesIO(contenido), nombre)}, content_type="multipart/form-data",
                   follow_redirects=True)
        assert "Carga aplicada" in r.get_data(as_text=True), nombre
    with app.app_context():
        assert {o.numero for o in Operacion.query.filter_by(estado="activa")} >= {"OP-TXT", "OP-DBF", "OP-XML",
                                                                                 "OP-JSON"}
        assert float(Operacion.query.filter_by(numero="OP-DBF").one().saldo_total) == 99.90
    # Formato no aceptado: mensaje claro
    assert "Formato no aceptado" in _post_carga(c, b"x", "cartera.pdf").get_data(as_text=True)


def test_perfil_del_core_ancho_fijo_y_columnas_propias(app):
    c = app.test_client()
    login(c, "admin")
    # Reporte con nombres de columna propios del core: el asistente los muestra y se mapean una vez
    muestra = "NUM_IDEN;NOM_CLI;NRO_PREST;SAL_TOT;FEC_VEN\n0401234567;PEREZ JUAN;P-1;000012345;20271231\n".encode()
    r = c.post("/admin/integracion/perfiles", data={"accion": "analizar", "formato": "", "formato_fecha": "%Y%m%d",
                                                     "decimales_implicitos": "2",
                                                     "muestra": (BytesIO(muestra), "m.csv")},
               content_type="multipart/form-data")
    html = r.get_data(as_text=True)
    assert "NRO_PREST" in html and "000012345" in html
    datos = {"accion": "guardar", "nombre": "Core antiguo", "formato": "", "formato_fecha": "%Y%m%d",
             "decimales_implicitos": "2", "total_columnas": "5"}
    for i, (col, campo) in enumerate([("NUM_IDEN", "cedula"), ("NOM_CLI", "nombre"), ("NRO_PREST", "numero_operacion"),
                                      ("SAL_TOT", "saldo_total"), ("FEC_VEN", "fecha_vencimiento")]):
        datos[f"col_{i}"], datos[f"campo_{i}"] = col, campo
    assert "guardado" in c.post("/admin/integracion/perfiles", data=datos, follow_redirects=True).get_data(as_text=True)
    assert "Core antiguo" in c.get("/cargas").get_data(as_text=True)
    assert "Carga aplicada" in _post_carga(c, muestra, "cartera.csv", "Core antiguo").get_data(as_text=True)
    with app.app_context():
        op = Operacion.query.filter_by(numero="P-1").one()
        assert float(op.saldo_total) == 123.45 and op.fecha_vencimiento.isoformat() == "2027-12-31"

    # Ancho fijo (AS/400, COBOL): sin separadores, fecha CAAMMDD
    r = c.post("/admin/integracion/perfiles", data={
        "accion": "guardar", "nombre": "AS400", "formato": "ancho_fijo", "formato_fecha": "CYYMMDD",
        "decimales_implicitos": "2", "posiciones": "cedula,1,10\nnombre,11,20\nnumero_operacion,31,8\n"
                                                    "saldo_total,39,9\nfecha_vencimiento,48,7"}, follow_redirects=True)
    assert "guardado" in r.get_data(as_text=True)
    linea = "0401234567" + "GOMEZ ANA".ljust(20) + "AS-00001" + "000050000" + "1270115"
    assert "Carga aplicada" in _post_carga(c, (linea + "\n").encode(), "CARTERA.TXT", "AS400").get_data(as_text=True)
    with app.app_context():
        op = Operacion.query.filter_by(numero="AS-00001").one()
        assert op.socio.nombre == "GOMEZ ANA" and float(op.saldo_total) == 500
        assert op.fecha_vencimiento.isoformat() == "2027-01-15"
    # Eliminar un perfil
    c.post("/admin/integracion/perfiles", data={"accion": "eliminar", "perfil": "AS400"})
    assert "AS400" not in c.get("/cargas").get_data(as_text=True)


def test_carpeta_de_intercambio(app):
    from crm.intercambio import carpeta_base, ciclo_integracion

    c = app.test_client()
    login(c, "admin")
    with app.app_context():
        base = carpeta_base()
    entrada = os.path.join(base, "entrada")
    with open(os.path.join(entrada, "cartera_extrajudicial_20261215.csv"), "w", encoding="cp1252") as fh:
        fh.write("Cédula;Nombre;Operación;Agencia;Saldo total\n0401234567;PEÑA JOSÉ;OP-1;Matriz;800\n")
    with open(os.path.join(entrada, "otro_reporte.csv"), "w") as fh:
        fh.write("x;y\n1;2\n")
    with app.app_context():
        r = ciclo_integracion(forzar=True)
    assert {x["destino"] for x in r["entrada"]} == {"procesados", "errores"}
    assert os.listdir(entrada) == []
    procesados = os.listdir(os.path.join(base, "procesados"))
    assert any(n.endswith("cartera_extrajudicial_20261215.csv.log") for n in procesados)
    # Pagos del core por archivo y gestiones para el core en la salida
    with app.app_context():
        from crm.servicios import crear_acuerdo
        from crm.models import User

        op = Operacion.query.filter_by(numero="OP-1").one()
        crear_acuerdo(op, User.query.filter_by(usuario="g1").one(), "acuerdo", 200, 0, 2, 30, None, None)
        db.session.commit()
    with app.app_context():
        key, token = ApiKey.generar("core")
        db.session.add(key)
        db.session.commit()
    c.post("/api/v1/gestiones", headers={"X-API-Key": token},
           json={"numero_operacion": "OP-1", "tipo": "Llamada telefónica", "resultado": "Promesa de pago",
                 "monto_promesa": 50, "fecha_promesa": "2026-12-20", "interlocutor": "titular"})
    with open(os.path.join(entrada, "pagos_20261215.txt"), "w") as fh:
        fh.write("operacion|valor|fecha_pago|comprobante\nOP-1|100.00|15/12/2026|TX-1\n")
    with app.app_context():
        ciclo_integracion(forzar=True)
        assert Pago.query.filter_by(referencia="TX-1").count() == 1
    salida = os.listdir(os.path.join(base, "salida"))
    assert "acuerdos_vigentes.csv" in salida
    gestiones = [n for n in salida if n.startswith("gestiones_")]
    assert gestiones
    with open(os.path.join(base, "salida", gestiones[0]), encoding="utf-8-sig") as fh:
        assert "Promesa de pago" in fh.read()
    # La segunda vuelta no repite gestiones ya entregadas
    with app.app_context():
        ciclo_integracion(forzar=True)
    assert len([n for n in os.listdir(os.path.join(base, "salida")) if n.startswith("gestiones_")]) == len(gestiones)
    # Pantalla de configuración
    r = c.post("/admin/integracion", data={"accion": "intercambio", "activo": "on", "minutos": "10",
                                           "codificacion": "cp1252", "separador": "|"}, follow_redirects=True)
    assert "Configuración de integración guardada" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Configuracion, "intercambio_codificacion").valor == "cp1252"


class _Receptor(BaseHTTPRequestHandler):
    recibidos = []

    def do_POST(self):
        cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
        _Receptor.recibidos.append((self.headers, cuerpo))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def test_eventos_en_linea_api_y_webhook_firmado(app):
    from crm.intercambio import enviar_webhooks, guardar_conf

    with app.app_context():
        key, token = ApiKey.generar("core")
        db.session.add(key)
        db.session.commit()
    c = app.test_client()
    h = {"X-API-Key": token}
    c.post("/api/v1/cartera", headers=h, json={"tipo_cartera": "extrajudicial", "operaciones": [
        {"cedula": "0401234567", "nombre": "PEREZ JUAN", "numero_operacion": "OP1", "saldo_total": 500,
         "agencia": "Matriz"}]})
    c.post("/api/v1/gestiones", headers=h, json={"numero_operacion": "OP1", "tipo": "Visita",
                                                 "resultado": "Promesa de pago", "interlocutor": "titular"})
    # Los pagos que informa el propio core no vuelven como evento
    c.post("/api/v1/pagos", headers=h, json={"pagos": [{"numero_operacion": "OP1", "monto": 10, "referencia": "Z"}]})
    ev = c.get("/api/v1/eventos?desde=0", headers=h).json
    assert [e["tipo"] for e in ev["eventos"]] == ["gestion.creada"]
    assert ev["eventos"][0]["datos"]["resultado"] == "Promesa de pago"
    assert c.get(f"/api/v1/eventos?desde={ev['ultimo_id']}", headers=h).json["eventos"] == []

    servidor = HTTPServer(("127.0.0.1", 0), _Receptor)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        with app.app_context():
            guardar_conf("webhook_url", f"http://127.0.0.1:{servidor.server_port}/eventos")
            guardar_conf("webhook_secreto", "secreto")
            db.session.commit()
            r = enviar_webhooks()
            assert r["enviados"] == 1 and r["pendientes"] == 0
            assert EventoIntegracion.query.filter(EventoIntegracion.enviado.is_(None)).count() == 0
    finally:
        servidor.shutdown()
    cab, cuerpo = _Receptor.recibidos[-1]
    firma = "sha256=" + hmac.new(b"secreto", cuerpo, hashlib.sha256).hexdigest()
    assert cab["X-CRM-Firma"] == firma and cab["X-CRM-Evento"] == "gestion.creada"
    # Core apagado: el evento queda pendiente y se reintenta
    with app.app_context():
        guardar_conf("webhook_url", "http://127.0.0.1:9/nada")
        db.session.commit()
    c.post("/api/v1/gestiones", headers=h, json={"numero_operacion": "OP1", "tipo": "Visita", "resultado": "Sin contacto"})
    with app.app_context():
        r = enviar_webhooks()
        assert r["enviados"] == 0 and r["pendientes"] == 1 and r["error"]


def test_api_openapi_operaciones_y_csv(app):
    with app.app_context():
        key, token = ApiKey.generar("core")
        db.session.add(key)
        db.session.commit()
    c = app.test_client()
    h = {"X-API-Key": token}
    c.post("/api/v1/cartera", headers=h, json={"tipo_cartera": "extrajudicial", "operaciones": [
        {"cedula": "0401234567", "nombre": "PEÑA JOSÉ", "numero_operacion": f"OP{i}", "agencia": "Matriz"}
        for i in range(5)]})
    spec = c.get("/api/v1/openapi.json").json
    assert spec["openapi"].startswith("3.") and "/eventos" in spec["paths"]
    r = c.get("/api/v1/operaciones?por_pagina=2&pagina=3", headers=h).json
    assert r["total"] == 5 and r["paginas"] == 3 and len(r["operaciones"]) == 1
    r = c.get("/api/v1/operaciones?formato=csv", headers=h)
    texto = r.data.decode("utf-8-sig")
    assert r.mimetype == "text/csv" and "PEÑA JOSÉ" in texto and texto.count("\n") == 6
    assert c.get("/api/v1/gestiones?formato=csv", headers=h).status_code == 200


def test_todo_se_puede_exportar(app):
    c = app.test_client()
    login(c, "admin")
    subir(c, [("0401234567", "PEREZ JUAN", "OP1", "Matriz", 1200, 40)])
    for url in ("/mi-lista?exportar=1", "/plazos?exportar=1&ver=todos", "/alertas?exportar=1",
                "/buscar?q=PEREZ&exportar=1", "/admin/correos?exportar=1"):
        r = c.get(url)
        assert r.status_code == 200 and r.mimetype.endswith("spreadsheetml.sheet"), url
        assert load_workbook(BytesIO(r.data)).active.max_row >= 1
    ws = load_workbook(BytesIO(c.get("/mi-lista?exportar=1").data)).active
    assert ws["B2"].value == "PEREZ JUAN"
    for url in ("/admin/integracion", "/admin/integracion/perfiles"):
        assert c.get(url).status_code == 200


def test_doble_factor_y_clave_temporal_obligatoria(app):
    import time as _t

    from crm.doble_factor import PASO, codigo, generar_secreto, verificar
    from crm.models import User

    # RFC 6238, vector de prueba SHA1 (T = 59 s -> 94287082, se usan los últimos 6 dígitos)
    secreto_rfc = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert codigo(secreto_rfc, 59 // 30) == "287082"
    c = app.test_client()
    login(c, "g1")
    r = c.get("/mi-doble-factor")
    assert "<svg" in r.get_data(as_text=True)
    with c.session_transaction() as s:
        secreto = s["totp_nuevo"]
    assert "Doble factor activado" in c.post("/mi-doble-factor", data={
        "accion": "activar", "codigo": codigo(secreto, int(_t.time() // PASO))}, follow_redirects=True).get_data(as_text=True)
    c.get("/salir")
    r = c.post("/ingresar", data={"usuario": "g1", "clave": "clave12345"})
    assert r.headers["Location"].endswith("/ingresar/codigo")
    assert c.get("/cartera").status_code == 302  # aún no ingresó
    assert "incorrecto" in c.post("/ingresar/codigo", data={"codigo": "000000"}).get_data(as_text=True)
    with app.app_context():
        u = User.query.filter_by(usuario="g1").one()
        ultimo = u.totp_ultimo_paso
        bueno = codigo(u.totp_secreto, ultimo + 1)  # el código de la activación no se puede reutilizar
    r = c.post("/ingresar/codigo", data={"codigo": bueno})
    assert r.status_code == 302 and c.get("/cartera").status_code == 200
    with app.app_context():
        assert verificar(User.query.filter_by(usuario="g1").one().totp_secreto, bueno, ultimo + 1) is None  # no se reusa
    # El administrador lo quita si el usuario pierde el celular
    login(c, "admin")
    with app.app_context():
        uid = User.query.filter_by(usuario="g1").one().id
    c.post(f"/admin/usuarios/{uid}", data={"usuario": "g1", "nombre": "G1", "email": "g1@coop.example", "rol": "gestor", "activo": "1",
                                            "recibe_cartera": "extrajudicial", "peso_asignacion": "1",
                                            "quitar_doble_factor": "1"})
    with app.app_context():
        assert not User.query.filter_by(usuario="g1").one().doble_factor
    # Exigido a administradores y líderes
    with app.app_context():
        db.session.merge(Configuracion(clave="doble_factor_obligatorio", valor="1"))
        db.session.commit()
    r = c.get("/cartera")
    assert r.status_code == 302 and r.headers["Location"].endswith("/mi-doble-factor")
    login(c, "g1")
    assert c.get("/cartera").status_code == 200  # a un gestor no se le exige
    # Clave temporal: no puede usar el CRM sin cambiarla
    with app.app_context():
        u = User.query.filter_by(usuario="g2").one()
        u.debe_cambiar_clave = True
        db.session.commit()
    login(c, "g2")
    r = c.get("/cartera")
    assert r.status_code == 302 and r.headers["Location"].endswith("/mi-clave")
    assert generar_secreto() != generar_secreto()


def test_marca_manzcore_y_colores_del_cliente(app):
    from crm import contraste_con_blanco

    c = app.test_client()
    html = c.get("/ingresar").get_data(as_text=True)
    assert "ManzCore 360" in html and "Ab. José Alberto Manzano Villena" in html
    login(c, "admin")
    assert "--crm-primario: #1b2a41" in c.get("/").get_data(as_text=True)  # tema institucional
    c.post("/admin/institucion", data={"color_menu": "#123b6d", "color_acento": "#3a6ea5"})
    html = c.get("/").get_data(as_text=True)
    assert "--crm-primario: #123b6d" in html and "--crm-acento: #3a6ea5" in html
    assert "--crm-texto-acento: #ffffff" in html  # botón azul: texto blanco que se lee
    assert "--crm-texto-marca: #3a6ea5" in html and contraste_con_blanco("#3a6ea5") >= 4.5  # enlaces legibles
    assert "ManzCore 360" in html and "Ab. José Alberto Manzano Villena" in html  # la marca se conserva
    # El rojo está reservado para alertas: no se acepta como color del cliente
    r = c.post("/admin/institucion", data={"color_menu": "#7a0019", "color_acento": "#d62828"}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "es rojo y no se guardó" in html
    assert "--crm-primario: #123b6d" in html and "--crm-acento: #3a6ea5" in html  # se conservan los anteriores
    c.post("/admin/institucion", data={"color_menu": "#123b6d", "tema_institucional": "1"})
    assert "--crm-primario: #1b2a41" in c.get("/").get_data(as_text=True)
    c.post("/admin/institucion", data={"color_menu": "rojo</style><script>"})  # solo colores válidos
    assert "<script>alert" not in c.get("/").get_data(as_text=True)
    assert "--crm-primario: #1b2a41" in c.get("/").get_data(as_text=True)


def test_corte_del_core_en_camelcase_con_totales(app):
    """Export del core tal como sale: encabezados camelCase, dos columnas de vencido y fila de totales."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Oficial", "Identificación", "nombreCompleto", "Operación", "Agencia", "saldoCapital",
               "diasMoraCapital", "#CuotasCapAtrasado", "saldoVencido", "TotalAtrasado", "TotalaCancelar",
               "calificacionRequerida", "ciudadDomicilio"])
    ws.append(["OF1", "1710034065", "PEREZ ANA", "OP-1", "Matriz", 900.5, 15, 1, 0, 120.75, 1021.25, "A2", "QUITO"])
    ws.append([None, None, None, None, None, 900.5, 15, 1, 0, 120.75, 1021.25, None, None])  # totales
    bio = BytesIO()
    wb.save(bio)
    c = app.test_client()
    login(c, "admin")
    r = _post_carga(c, bio.getvalue(), "Cartera 17 diciembre.xlsx")
    assert r.status_code == 200
    with app.app_context():
        op = Operacion.query.filter_by(numero="OP-1").one()
        assert float(op.saldo_vencido) == 120.75  # TotalAtrasado, no el saldo vencido contable
        assert float(op.saldo_total) == 1021.25 and op.dias_mora == 15 and op.cuotas_vencidas == 1
        assert op.calificacion == "A2" and op.socio.nombre == "PEREZ ANA"
        from crm.models import Carga
        assert Carga.query.order_by(Carga.id.desc()).first().errores == 0


def test_corte_diario_desde_carpeta_compartida(app, tmp_path):
    import json as _json
    import os as _os
    import time as _time

    from openpyxl import Workbook

    from crm.corte_diario import revisar_corte
    from crm.intercambio import guardar_conf
    from crm.models import Carga, Configuracion, Operacion, db

    carpeta = tmp_path / "Cartera Alianza" / "12 DICIEMBRE"
    carpeta.mkdir(parents=True)

    def corte(nombre, filas, hace):
        wb = Workbook()
        ws = wb.active
        ws.append(["nombreCompleto", "Identificación", "Operación", "Agencia", "saldoCapital", "diasMoraCapital"])
        for f in filas:
            ws.append(list(f))
        ruta = carpeta / nombre
        wb.save(ruta)
        _os.utime(ruta, (_time.time() - hace, _time.time() - hace))
        return ruta

    with app.app_context():
        guardar_conf("corte_activo", "1")
        guardar_conf("corte_carpeta", str(tmp_path / "Cartera Alianza"))
        db.session.commit()
        corte("Cartera 18 diciembre 2026 8 am.xlsx", [("PEREZ JUAN", "0401234567", "A1", "Matriz", 1000, 10),
                                                      ("LOPEZ ANA", "1710034065", "A2", "Matriz", 2000, 0)], 7200)
        assert "2 nuevos" in revisar_corte()
        assert revisar_corte() is None  # el mismo corte no se vuelve a cargar
        corte("Cartera 19 diciembre 2026 8 am.xlsx", [("PEREZ JUAN", "0401234567", "A1", "Matriz", 900, 11)], 3600)
        r = revisar_corte()
        assert "1 continúan" in r and "1 retirados" in r
        assert Carga.query.count() == 2 and Operacion.query.filter_by(estado="activa").count() == 1
        assert sorted(_os.listdir(carpeta)) == ["Cartera 18 diciembre 2026 8 am.xlsx",
                                                "Cartera 19 diciembre 2026 8 am.xlsx"]  # no se mueve nada
        assert _json.loads(db.session.get(Configuracion, "corte_ultimo").valor)["ok"]
        corte("Cartera 20 diciembre 2026 8 am.xlsx", [("X", "0401234567", "A1", "Matriz", 1, 1)], 0)
        assert revisar_corte() is None  # recién copiado: espera a que termine de copiarse
