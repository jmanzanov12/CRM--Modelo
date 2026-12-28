"""Meses de gracia (novación, refinanciamiento, reestructuración), correo institucional y correo como medio mínimo."""
import smtplib
from datetime import timedelta

import pytest

from crm import gracia
from crm.models import Configuracion, EnvioCorreo, Gestion, Notificacion, Operacion, Socio, User, db
from crm.utils import hoy
from tests.test_crm import app, login, subir  # noqa: F401

ENC = ("identificacion", "nombreCompleto", "Operación", "Agencia", "saldoCapital", "diasMoraCapital", "OrigenOperación",
       "graciaCapital", "fechaProximoPagoCapital", "fechaProximoPago", "fechaLiquidación", "Novación", "email", "celular")


def fila(n, origen="RENOVADA", meses=6, pasados=2, capital=False, novacion="", mora=0, dias=0, email="s@socios.example",
         celular="0991234567"):
    concesion = gracia.sumar_meses(hoy(), -pasados) - timedelta(days=dias)
    primera = gracia.sumar_meses(concesion, meses + 1) if meses else hoy() + timedelta(days=10)
    proximo = hoy() + timedelta(days=12) if capital else primera
    return (f"04010000{n:02d}", f"SOCIO {n}", f"G-{n}", "Matriz", 1000, mora, origen, meses, primera, proximo, concesion,
            novacion, email, celular)


def preparar(app, *filas):  # noqa: F811
    c = app.test_client()
    login(c, "admin")
    subir(c, filas, encabezado=ENC)
    for u in User.query:
        u.email = f"{u.usuario}@coop.example"
    db.session.commit()
    return c


def activar(**kw):
    for k, v in {"notif_gracia_activa": "1", **kw}.items():
        db.session.merge(Configuracion(clave=k, valor=v))
    db.session.commit()


def op(n):
    return Operacion.query.filter_by(numero=f"G-{n}").one()


def test_normalizar_origen_y_novacion():
    casos = {"NUEVA": "nueva", "RENOVADA": "renovada", "RESTRUCTURACION": "reestructuracion", "Reestructurada": "reestructuracion",
             "REFINANCIAMIENTO": "refinanciamiento", "Novación": "novacion", "": None, None: None, "otra": None}
    assert {k: gracia.normalizar_origen(k) for k in casos} == casos
    assert [gracia.leer_novacion(x) for x in ("SÍ", 1, "x", "NO", 0, 0.0, "", None)] == [True] * 3 + [False] * 3 + [None] * 2


def test_carga_identifica_y_cuenta_lo_que_falta(app):  # noqa: F811
    with app.app_context():
        c = preparar(app, fila(1), fila(2, "RESTRUCTURACION", capital=True), fila(3, "REFINANCIAMIENTO"),
                     fila(4, novacion="SI"), fila(5, "NUEVA"), fila(6, novacion="NO"), fila(7, meses=0), fila(8, pasados=9))
        assert [gracia.tipo(op(n)) for n in range(1, 8)] == ["probable", "reestructuracion", "refinanciamiento", "novacion",
                                                             "nueva", "renovada", None]
        i = gracia.info(op(1))
        assert (i.mes, i.total, i.falta, i.falta_cuota, i.solo_capital) == (3, 6, "4 meses", "5 meses", False)
        assert gracia.info(op(2)).solo_capital and not gracia.info(op(1)).revisar
        assert gracia.info(op(7)) is None and gracia.info(op(8)) is None  # sin gracia / ya concluida
        r = c.get(f"/socio/{op(1).socio_id}").get_data(as_text=True)
        assert "Novación probable" in r and "4 meses" in r and "Confirmar si es una novación" in r
        r = c.get("/meses-de-gracia").get_data(as_text=True)
        assert "SOCIO 1" in r and "SOCIO 7" not in r and "SOCIO 8" not in r
        assert c.get("/meses-de-gracia?exportar=1").status_code == 200
        r = c.get("/meses-de-gracia?tipo=refinanciamiento").get_data(as_text=True)
        assert "SOCIO 3" in r and "SOCIO 1<" not in r
        assert "Créditos en meses de gracia" in c.get("/tablero").get_data(as_text=True)
        assert c.get("/admin/avisos-gracia").status_code == 200


def test_primera_cuota_queda_fija_aunque_el_core_avance(app):  # noqa: F811
    with app.app_context():
        preparar(app, fila(1, pasados=0, meses=2))
        o = op(1)
        primera = o.gracia_primera_cuota
        o.fecha_proximo_pago_capital = gracia.sumar_meses(primera, 1)  # el core pasa a la segunda cuota
        gracia.actualizar(o, primera)
        assert o.gracia_primera_cuota == primera and gracia.info(o, primera) is None
        o.gracia_meses = 0
        gracia.actualizar(o)
        assert o.gracia_primera_cuota is None


def test_confirmar_novacion_solo_admin(app):  # noqa: F811
    with app.app_context():
        c = preparar(app, fila(1))
        oid = op(1).id
        login(c, "g1")
        assert c.post(f"/meses-de-gracia/{oid}/novacion", data={"novacion": "1"}).status_code == 403
        assert c.get("/admin/avisos-gracia").status_code == 403
        login(c, "admin")
        c.post(f"/meses-de-gracia/{oid}/novacion", data={"novacion": "1"})
        assert gracia.tipo(op(1)) == "novacion"
        subir(c, [fila(1)], encabezado=ENC)  # la carga sin dato no borra lo confirmado
        assert op(1).novacion is True


def test_avisos_apagados_por_defecto_y_automaticos_al_activar(app):  # noqa: F811
    with app.app_context():
        preparar(app, fila(1), fila(2, "NUEVA"), fila(3, mora=5), fila(4, novacion="NO"), fila(5, email="", celular=""))
        assert gracia.enviar_automaticas()["socios"] == 0 and not Notificacion.query.count()
        activar()
        r = gracia.enviar_automaticas()
        assert (r["socios"], r["sin_contacto"], r["responsables"]) == (1, 1, 1)
        enviados = app.extensions["correos_enviados"]
        socio, interno = enviados
        # Sin proveedor de WhatsApp, SMS ni llamadas: sale el correo, en nombre del responsable
        assert socio["para"] == ["s@socios.example"] and socio["Reply-To"] == op(1).asignado_a.email
        for texto in ("mes 3 de 6", "faltan 4 meses", "abonos anticipados", op(1).asignado_a.email, "Nunca le pediremos claves"):
            assert texto in socio["html"], texto
        assert "{{" not in socio["html"] + socio["asunto"]
        assert interno["para"] == [op(1).asignado_a.email]
        assert "SOCIO 1" in interno["html"] and "SOCIO 5" in interno["html"] and "No se pudo avisar" in interno["html"]
        assert Gestion.query.filter_by(operacion_id=op(1).id).count() == 1
        # No se repite el mismo día ni al siguiente
        n = len(enviados)
        gracia.enviar_automaticas()
        gracia.enviar_automaticas(hoy() + timedelta(days=1))
        assert len(enviados) == n


def test_aviso_solo_capital_y_primera_cuota_cercana(app):  # noqa: F811
    with app.app_context():
        preparar(app, fila(1, capital=True), fila(2, meses=6, pasados=6))
        activar()
        gracia.enviar_automaticas()
        assert Notificacion.query.filter_by(operacion_id=op(1).id, estado="enviado").one().tipo == "gracia_capital"
        dia = op(2).gracia_primera_cuota - timedelta(days=15)
        eventos = {e[0]: e[1] for e in gracia.eventos(gracia.info(op(2)), gracia.config())}
        assert eventos["fin15"] == dia and "mes1" in eventos
        assert ("fin15", "gracia_fin") in {(e, t) for i, e, _, t, _ in gracia.avisos_del_dia(dia) if i.op.id == op(2).id}


def test_todos_los_medios_y_corresponsable(app):  # noqa: F811
    with app.app_context():
        preparar(app, fila(1))
        op(1).corresponsable = User.query.filter_by(usuario="ab1").one()
        activar(notif_whatsapp_proveedor="simulacion", notif_llamada_proveedor="simulacion")
        assert gracia.enviar_automaticas()["responsables"] == 2
        assert {n.canal for n in Notificacion.query if n.estado in ("enviado", "simulado")} == {"correo", "whatsapp", "llamada"}


def test_correo_es_el_medio_minimo_de_todo_aviso(app):  # noqa: F811
    from crm.notificaciones import notificar
    with app.app_context():
        preparar(app, fila(1), fila(2))
        creadas = notificar(op(1), "preventiva", ["whatsapp", "sms"], clave="x")
        assert [(n.canal, n.estado) for n in creadas][-1] == ("correo", "enviado")
        activar(notif_sms_proveedor="simulacion")
        assert [n.canal for n in notificar(op(2), "preventiva", ["sms"], clave="y")] == ["sms"]


def test_correo_institucional_obligatorio(app):  # noqa: F811
    c = app.test_client()
    login(c, "admin")
    base = {"usuario": "of1", "nombre": "Oficial", "rol": "oficial"}
    assert "correo institucional" in c.post("/admin/usuarios/nuevo", data=base).get_data(as_text=True)
    assert "no es válido" in c.post("/admin/usuarios/nuevo", data={**base, "email": "malo"}).get_data(as_text=True)
    c.post("/admin/usuarios/nuevo", data={**base, "email": "Of1@Coop.example"})
    with app.app_context():
        assert User.query.filter_by(usuario="of1").one().email == "of1@coop.example"


@pytest.mark.parametrize("rechaza", [False, True])
def test_remitente_institucional(app, monkeypatch, rechaza):  # noqa: F811
    from crm import correo
    mandados = []

    class Servidor:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, *a): pass

        def send_message(self, m):
            mandados.append(m)
            if rechaza and m["Sender"]:
                raise smtplib.SMTPDataError(550, b"SendAsDenied")
    monkeypatch.setattr(correo.smtplib, "SMTP", Servidor)
    app.config.update(MAIL_SUPPRESS_SEND=False, MAIL_SERVER="x", MAIL_FROM="CRM <crm@coop.example>")
    try:
        with app.app_context():
            u = User.query.filter_by(usuario="g1").one()
            u.nombre, u.email = "Ana\nPérez", "ana@coop.example"
            reg = correo.enviar("s@socios.example", "Hola", "<p>x</p>", "socio", remitente=u)
            assert reg.estado == "enviado" and reg.remitente == "ana@coop.example"
            assert mandados[0]["Sender"] == "crm@coop.example" and "<ana@coop.example>" in mandados[0]["From"]
            assert all(m["Reply-To"] == "ana@coop.example" for m in mandados)
            assert len(mandados) == (2 if rechaza else 1)
            if rechaza:
                assert "<crm@coop.example>" in mandados[1]["From"] and "no autoriza" in reg.detalle
                correo.enviar("s@socios.example", "Hola", "<p>x</p>", "socio", remitente=u)
                assert len(mandados) == 3  # ya no insiste con la dirección rechazada
            u.email = "ana@estudio.example"  # otro dominio: cuenta general y responder a la persona
            correo.enviar("s@socios.example", "Hola", "<p>x</p>", "socio", remitente=u)
            assert "<crm@coop.example>" in mandados[-1]["From"] and mandados[-1]["Reply-To"] == "ana@estudio.example"
            db.session.rollback()
    finally:
        app.config.update(MAIL_SUPPRESS_SEND=True, MAIL_SERVER=None, MAIL_FROM=None)


def test_demo_de_gracia(app):  # noqa: F811
    from crm.seed import cargar_gracia_demo
    with app.app_context():
        assert cargar_gracia_demo() == 7 and cargar_gracia_demo() == 0
        assert gracia.en_curso().count() == 7
        assert Socio.query.count() == 7
        assert EnvioCorreo.query.count() == 0
