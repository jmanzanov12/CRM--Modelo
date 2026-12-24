"""Varios contactos por socio, llamadas con bot y gestión automática diaria."""
import random
from datetime import datetime, time

from crm.models import Configuracion, ContactoSocio, Gestion, GestionProgramada, Notificacion, Operacion, Socio, db
from crm.utils import hoy

from .test_crm import app, login, subir  # noqa: F401  (fixture y ayudas)

ENC = ("Cédula", "Nombre", "Número de operación", "Agencia", "Saldo total", "Días mora", "Celular", "Email",
       "Saldo vencido")


def _cargar(c):
    subir(c, [("0401234567", "PEREZ JUAN", "A1", "Matriz", 1000, 20, "0991234567", "juan@correo.com", 120),
              ("0402222222", "LOPEZ ANA", "B1", "Matriz", 800, 15, "0987654321", "ana@correo.com", 90),
              ("0403333333", "MORA LUIS", "C1", "Matriz", 500, 9, "0981111111", "luis@correo.com", 50),
              ("0404444444", "SIN DATOS", "D1", "Matriz", 300, 30, "", "", 40)], encabezado=ENC)


def test_varios_contactos_con_causa(app):
    c = app.test_client()
    login(c, "admin")
    _cargar(c)
    login(c, "g1")
    with app.app_context():
        socio_id = Socio.query.filter_by(cedula="0401234567").one().id
    # Sin causa no se agrega
    r = c.post(f"/socio/{socio_id}/contacto", data={"tipo": "celular", "valor": "0998887777", "causa": ""},
               follow_redirects=True)
    assert "causa" in r.get_data(as_text=True)
    # Celular nuevo como principal: el anterior se conserva en la lista
    r = c.post(f"/socio/{socio_id}/contacto", data={"tipo": "celular", "valor": "099 888 7777", "principal": "1",
                                                    "autorizado_avisos": "1",
                                                    "causa": "El socio entregó un número nuevo en la visita"},
               follow_redirects=True)
    assert "Dato agregado" in r.get_data(as_text=True)
    # Otro teléfono fijo y una dirección, no principales
    c.post(f"/socio/{socio_id}/contacto", data={"tipo": "telefono", "valor": "022345678", "autorizado_avisos": "1",
                                               "causa": "Teléfono de la casa"})
    c.post(f"/socio/{socio_id}/contacto", data={"tipo": "direccion", "valor": "Av. Siempre Viva 123 y Quito",
                                               "causa": "El socio cambió de domicilio", "principal": "1"})
    # Repetido: no se duplica
    r = c.post(f"/socio/{socio_id}/contacto", data={"tipo": "celular", "valor": "0998887777", "causa": "otra vez"},
               follow_redirects=True)
    assert "ya" in r.get_data(as_text=True)
    with app.app_context():
        from crm import contactos
        s = db.session.get(Socio, socio_id)
        assert s.celular == "0998887777" and s.direccion == "Av. Siempre Viva 123 y Quito"
        cel = ContactoSocio.query.filter_by(socio_id=socio_id, tipo="celular").all()
        assert {x.valor for x in cel} == {"0991234567", "0998887777"}
        assert ContactoSocio.query.filter_by(valor="0998887777").one().causa.startswith("El socio entregó")
        assert Gestion.query.filter(Gestion.socio_id == socio_id, Gestion.tipo == "Actualización de datos").count() == 3
        assert [v for _, v in contactos.para_avisos(s, ["celular"])] == ["0998887777", "0991234567"]
        nuevo_id = ContactoSocio.query.filter_by(valor="0998887777").one().id
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Teléfonos, correos y direcciones" in html and "El socio cambió de domicilio" in html
    # Dar de baja exige causa; no se borra y el principal pasa al otro activo
    r = c.post(f"/socio/{socio_id}/contacto/baja", data={"contacto_id": nuevo_id, "causa": ""}, follow_redirects=True)
    assert "causa" in r.get_data(as_text=True)
    c.post(f"/socio/{socio_id}/contacto/baja", data={"contacto_id": nuevo_id, "causa": "Número equivocado"})
    with app.app_context():
        s = db.session.get(Socio, socio_id)
        baja = db.session.get(ContactoSocio, nuevo_id)
        assert not baja.activo and baja.causa_baja == "Número equivocado"
        assert s.celular == "0991234567"
        from crm import contactos
        assert "0998887777" not in [v for _, v in contactos.para_avisos(s, ["celular"])]
    # Datos de terceros no se aceptan
    r = c.post(f"/socio/{socio_id}/contacto", data={"tipo": "celular", "valor": "0995554444", "pertenece": "tercero",
                                                    "causa": "Número de la vecina"}, follow_redirects=True)
    assert "terceros" in r.get_data(as_text=True)
    # La pantalla anterior de «Datos nuevos» sigue funcionando y exige causa
    r = c.post(f"/socio/{socio_id}/datos", data={"email": "nuevo@correo.com"}, follow_redirects=True)
    assert "causa" in r.get_data(as_text=True)


def test_bot_de_llamada_twilio(app, monkeypatch):
    from crm import notificaciones
    capturado = {}

    def falso_http(url, datos, encabezados, formato="json", usuario_clave=None, timeout=20):
        capturado.update(url=url, datos=datos)
        return 201, '{"sid": "CA1"}'

    monkeypatch.setattr(notificaciones, "_http", falso_http)
    with app.app_context():
        c = {**notificaciones.config(), "notif_twilio_sid": "AC1", "notif_twilio_token": "t",
             "notif_twilio_voz_desde": "+15005550006", "notif_llamada_repetir": "2"}
        notificaciones._twilio_llamada(c, "+593991234567", "Hola Juan & familia: su crédito tiene 20 días de atraso.")
    assert capturado["url"].endswith("/Calls.json") and capturado["datos"]["To"] == "+593991234567"
    twiml = capturado["datos"]["Twiml"]
    assert twiml.count("<Say") == 2 and "Juan &amp; familia" in twiml and 'language="es-MX"' in twiml


def test_gestion_automatica_diaria(app):
    c = app.test_client()
    login(c, "admin")
    _cargar(c)
    r = c.post("/gestion-automatica", data={
        "accion": "guardar", "gauto_activa": "1", "gauto_hora_limite": "08:00", "gauto_hora_fin": "12:00",
        "gauto_cantidad": "3", "gauto_canales": ["correo", "llamada", "sms", "whatsapp"],
        "gauto_cartera": "extrajudicial", "gauto_mora_desde": "1", "gauto_maximo_socios": "100",
        "notif_gestion_asunto": "Atraso {{operacion}}", "notif_gestion_texto": "{{nombre}}: {{dias_mora}} días.",
        "notif_gestion_guion": "Hola {{nombre}}, su crédito tiene {{dias_mora}} días de atraso."},
        follow_redirects=True)
    assert "Gestión automática guardada" in r.get_data(as_text=True)
    c.post("/admin/notificaciones", data={"accion": "guardar", "notif_simulacion": "1"})
    with app.app_context():
        b1 = Operacion.query.filter_by(numero="B1").one()
        b1_id = b1.id
        c1_id = Operacion.query.filter_by(numero="C1").one().id
    # El asesor gestionó a LOPEZ ANA antes de la hora límite: no entra en la automática
    c.post("/gestion/nueva", data={"operacion_id": b1_id, "categoria": "prejudicial", "interlocutor": "titular",
                                   "tipo": "Llamada telefónica", "resultado": "No contesta", "observacion": "x"})
    from crm import gestion_automatica as ga
    fecha = hoy()
    with app.app_context():
        n = ga.planificar(fecha, datetime.combine(fecha, time(8, 0)), aleatorio=random.Random(1))
        assert n == 3  # PEREZ, MORA y SIN DATOS
        prog = GestionProgramada.query.all()
        assert len(prog) == 9
        for socio_id in {p.socio_id for p in prog}:
            canales = [p.canal for p in prog if p.socio_id == socio_id]
            medios = {ga.MEDIO_DEL_CANAL[x] for x in canales}
            assert len(canales) == 3 and len(medios) == 3  # correo, llamada y mensaje (WhatsApp o SMS)
            assert all(datetime.combine(fecha, time(8, 0)) < p.programada <= datetime.combine(fecha, time(12, 0))
                       for p in prog if p.socio_id == socio_id)
        assert ga.planificar(fecha, datetime.combine(fecha, time(8, 0))) == 0  # no se duplica
    # El asesor gestiona a MORA LUIS después de programado: sus automáticas se cancelan
    c.post("/gestion/nueva", data={"operacion_id": c1_id, "categoria": "prejudicial", "interlocutor": "titular",
                                   "tipo": "Visita", "resultado": "No ubicado", "observacion": "x"})
    with app.app_context():
        r = ga.ejecutar_pendientes(datetime.combine(fecha, time(12, 0)), aleatorio=random.Random(2))
        assert r["hecha"] == 3 and r["cancelada"] == 3 and r["omitida"] == 3
        perez = Socio.query.filter_by(cedula="0401234567").one()
        auto = Gestion.query.filter_by(socio_id=perez.id, origen="automatico").all()
        assert len(auto) == 3 and len({g.medio for g in auto}) == 3
        assert any("Guion leído" in g.observacion and "20 días de atraso" in g.observacion for g in auto
                   if g.medio == "llamada")
        assert all("el asesor no registró gestión" in g.observacion for g in auto)
        sin = GestionProgramada.query.join(Socio).filter(Socio.cedula == "0404444444").all()
        assert all(p.estado == "omitida" and "no tiene" in p.detalle for p in sin)
        assert Notificacion.query.filter_by(tipo="gestion", estado="simulado").count() == 3
        assert ga.ejecutar_pendientes(datetime.combine(fecha, time(12, 0))) == {}
    html = c.get("/gestion-automatica").get_data(as_text=True)
    assert "Gestión automática diaria" in html and "PEREZ JUAN" in html
    assert c.get("/gestion-automatica?exportar=1").status_code == 200
    assert c.get("/notificaciones?tipo=gestion").status_code == 200
    login(c, "sup")
    assert c.get("/gestion-automatica").status_code == 200
    login(c, "g1")
    assert c.get("/gestion-automatica").status_code in (302, 403)


def test_gestion_automatica_respeta_dia_habil(app):
    from crm import gestion_automatica as ga
    with app.app_context():
        db.session.merge(Configuracion(clave="cumplimiento_dias", valor="0,1,2,3,4"))
        db.session.commit()
        sabado = datetime(2026, 12, 19, 9, 0)
        assert ga.planificar(sabado.date(), sabado) == 0


def test_elegir_destinos_de_notificaciones(app):
    from crm import contactos
    c = app.test_client()
    login(c, "admin")
    _cargar(c)
    with app.app_context():
        socio_id = Socio.query.filter_by(cedula="0401234567").one().id
    c.post(f"/socio/{socio_id}/contacto", data={"tipo": "celular", "valor": "0998887777", "autorizado_avisos": "1",
                                               "causa": "Celular del trabajo"})
    c.post(f"/socio/{socio_id}/contacto", data={"tipo": "correo", "valor": "juan.trabajo@correo.com",
                                               "autorizado_avisos": "1", "causa": "Correo del trabajo"})
    html = c.get(f"/socio/{socio_id}").get_data(as_text=True)
    assert "Las notificaciones automáticas al socio se envían a" in html and "Automático: el principal" in html
    with app.app_context():
        s = db.session.get(Socio, socio_id)
        assert contactos.destino_aviso(s, "whatsapp") == ("0991234567", False)
    # Elige el celular del trabajo para WhatsApp/SMS y el correo del trabajo
    r = c.post(f"/socio/{socio_id}/notificaciones", data={"aviso_celular": "0998887777",
                                                          "aviso_correo": "juan.trabajo@correo.com", "aviso_llamada": ""},
               follow_redirects=True)
    assert "actualizados" in r.get_data(as_text=True)
    # Un dato que no es del socio no se acepta
    r = c.post(f"/socio/{socio_id}/notificaciones", data={"aviso_celular": "0990000000"}, follow_redirects=True)
    assert "elija uno de los datos" in r.get_data(as_text=True)
    from crm.notificaciones import destino_para
    with app.app_context():
        s = db.session.get(Socio, socio_id)
        assert destino_para(s, "sms") == "+593998887777" and destino_para(s, "correo") == "juan.trabajo@correo.com"
        assert destino_para(s, "llamada") == "+593991234567"  # automático: el principal
        cid = ContactoSocio.query.filter_by(valor="0998887777").one().id
    # Si el elegido se da de baja, vuelve a automático
    c.post(f"/socio/{socio_id}/contacto/baja", data={"contacto_id": cid, "causa": "Ya no es su número"})
    with app.app_context():
        s = db.session.get(Socio, socio_id)
        assert s.aviso_celular is None and destino_para(s, "whatsapp") == "+593991234567"


def test_avisos_de_acuerdo_al_socio(app):
    from datetime import timedelta
    from crm import avisos_acuerdo
    from crm.models import Acuerdo
    c = app.test_client()
    login(c, "admin")
    _cargar(c)
    c.post("/admin/notificaciones", data={"accion": "guardar", "notif_simulacion": "1"})
    with app.app_context():
        op_id = Operacion.query.filter_by(numero="A1").one().id
    primera = hoy() + timedelta(days=3)
    r = c.post("/acuerdo/nuevo", data={"operacion_id": op_id, "tipo": "acuerdo", "monto_total": "300",
                                       "cuota_inicial": "0", "numero_cuotas": "3", "frecuencia_dias": "30",
                                       "fecha_primera_cuota": primera.isoformat(), "formalidad": "verbal"},
               follow_redirects=True)
    assert r.status_code == 200
    with app.app_context():
        reg = Notificacion.query.filter_by(tipo="acuerdo_registro", estado="simulado").all()
        assert {n.canal for n in reg} == {"correo", "whatsapp"}  # el SMS no sale: ya salió WhatsApp
        assert "compromiso de pago" in reg[0].mensaje and "100.00" in reg[0].mensaje
        assert Gestion.query.filter(Gestion.tipo.like("Aviso de acuerdo registrado%")).count() == 2
        a = Acuerdo.query.one()
        # Mismo día: el registro no se repite y aún no toca recordatorio
        assert avisos_acuerdo.enviar_automaticas(hoy())["acuerdo_registro"] == 0
        # 3 días antes del pago
        assert avisos_acuerdo.enviar_automaticas(primera - timedelta(days=3))["acuerdo_preventiva"] == 0  # ya hoy: norma
        r = avisos_acuerdo.enviar_automaticas(primera - timedelta(days=1))
        assert r["acuerdo_preventiva"] == 2
        r = avisos_acuerdo.enviar_automaticas(primera)
        assert r["acuerdo_dia"] == 2
        assert any("hoy" in n.mensaje.lower() for n in Notificacion.query.filter_by(tipo="acuerdo_dia"))
        r = avisos_acuerdo.enviar_automaticas(primera + timedelta(days=1))
        assert r["acuerdo_incumplido"] == 2
        inc = Notificacion.query.filter_by(tipo="acuerdo_incumplido", canal="correo").one()
        assert "incumplido" in inc.mensaje and "100.00" in inc.mensaje and "1,000.00" in inc.mensaje.replace(
            "1.000,00", "1,000.00")
        assert avisos_acuerdo.enviar_automaticas(primera + timedelta(days=1))["acuerdo_incumplido"] == 0
        assert a.id
    assert c.get("/admin/avisos-acuerdos").status_code == 200
    r = c.post("/admin/avisos-acuerdos", data={"notif_acuerdo_dia_activa": "1",
                                               "notif_acuerdo_dia_canales": ["correo", "llamada"]},
               follow_redirects=True)
    assert "guardadas" in r.get_data(as_text=True)
