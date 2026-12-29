"""Mi lista de hoy: orden en porcentajes, provisión estimada, escenarios de prueba y visibilidad por usuario."""
import re
from datetime import timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook

from config import TestConfig
from crm import create_app, prelacion, riesgo
from crm.models import Configuracion, Gestion, Operacion, User, db
from crm.seed import cargar_catalogos, cargar_demo
from crm.seed_escenarios import ESCENARIOS, PRIMERA, cargar_escenarios_demo
from crm.servicios import registrar_gestion
from crm.utils import hoy


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    class Cfg(TestConfig):
        UPLOAD_FOLDER = str(tmp_path_factory.mktemp("docs"))
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path_factory.mktemp('bd')}/lista.db"

    app = create_app(Cfg)
    with app.app_context():
        cargar_catalogos()
        u = User(usuario="admin", nombre="Administrador", rol="admin", debe_cambiar_clave=False)
        u.set_password("demo12345")
        db.session.add(u)
        db.session.commit()
        cargar_demo()
        assert cargar_escenarios_demo() == len(ESCENARIOS) == 55
        assert cargar_escenarios_demo() == 0  # no se repite
    return app


def _usuario(login):
    return User.query.filter_by(usuario=login).one()


def _filas(r):
    return r["fija"] + [f for _, fs in r["estados"] for f in fs] + r["hechos"] + r["fuera"]


def _de(r, n):
    op = Operacion.query.filter_by(numero=f"OP-{PRIMERA + n - 1}").one()
    filas = [f for f in _filas(r) if f["socio"].id == op.socio_id]
    assert len(filas) == 1, f"escenario {n}: {len(filas)} filas"
    return filas[0]


# Grado esperado de (incumplimiento, mora, por cumplir, sin gestión) en los escenarios que se ponderan
GRADOS = {1: (0, 0, 60, 0), 2: (0, 60, 0, 0), 3: (0, 60, 0, 0), 4: (0, 100, 0, 0), 5: (0, 0, 0, 60), 6: (0, 60, 0, 0),
          7: (0, 0, 0, 100), 8: (0, 100, 0, 0), 9: (0, 20, 0, 0), 10: (0, 20, 0, 0), 11: (0, 0, 100, 0), 12: (0, 100, 0, 0),
          13: (0, 0, 0, 0), 15: (40, 20, 0, 0), 16: (60, 20, 0, 0), 17: (20, 20, 0, 0), 18: (0, 20, 0, 0), 19: (40, 20, 0, 0),
          20: (80, 0, 0, 0), 21: (100, 0, 0, 0), 22: (100, 0, 0, 0), 23: (100, 0, 0, 0), 24: (0, 0, 100, 0),
          26: (80, 0, 0, 0), 31: (0, 0, 100, 0), 32: (80, 0, 0, 0), 34: (0, 20, 0, 0), 38: (0, 0, 0, 0), 39: (0, 20, 0, 0),
          44: (0, 0, 0, 100), 45: (0, 0, 0, 0), 46: (80, 0, 0, 0), 47: (0, 0, 0, 0), 49: (0, 0, 20, 0), 51: (0, 0, 20, 0),
          53: (0, 0, 0, 0), 54: (0, 0, 0, 0), 55: (0, 0, 0, 0)}


def test_cada_escenario_sale_donde_debe(app):
    with app.app_context():
        r = prelacion.lista(_usuario("admin"))
        fallas = []
        for n, (_g, _nombre, texto, donde, indica, *_r) in enumerate(ESCENARIOS, start=1):
            f = _de(r, n)
            if f["bloque"] != donde:
                fallas.append((n, texto, f["bloque"], donde, f["motivo"]))
            if f["hacer"] != indica:
                fallas.append((n, texto, f["hacer"], indica))
            if n in GRADOS and tuple(f["grado"][k] for k in ("incumplimiento", "mora", "por_cumplir", "sin_gestion")) \
                    != GRADOS[n]:
                fallas.append((n, texto, f["grado"], GRADOS[n], f["motivo"]))
        assert not fallas
        # Textos que evitan un error grave de cobranza
        assert "No llamar" in " ".join(_de(r, 29)["avisos"]) and "no contactar" in _de(r, 29)["hacer"]
        assert "no el saldo del sistema" in _de(r, 32)["hacer"] and "350" in _de(r, 32)["motivo"]
        assert _de(r, 33)["hacer"].startswith("No cobrar lo condonado")
        assert "60" in _de(r, 17)["hacer"]
        assert any("cobranza suspendida" in a for a in _de(r, 39)["avisos"])
        assert "Reasignado" in " ".join(_de(r, 55)["avisos"]) and "cumplir hasta" in _de(r, 35)["motivo"]
        assert "sustento" in _de(r, 50)["hacer"]
        # Garantías: la autoliquidable no provisiona; la hipotecaria, sobre el 60 %
        assert _de(r, 10)["prov_hoy"] == 0 and _de(r, 10)["grado"]["provision"] == 0
        op = _de(r, 9)["op"]
        assert _de(r, 9)["prov_hoy"] == round(float(op.saldo_capital) * 0.6 * 0.2, 2)  # C1: 20 %


def test_orden_y_porcentajes(app):
    with app.app_context():
        r = prelacion.lista(_usuario("admin"))
        for estado, filas in r["estados"]:
            totales = [f["total"] for f in filas]
            assert totales == sorted(totales, reverse=True)
            for f in filas:
                assert 0 <= f["total"] <= 100 and abs(sum(f["partes"].values()) - f["total"]) < 0.11
        ids = [f["socio"].id for f in _filas(r)]
        assert len(ids) == len(set(ids))  # un socio, una fila
        pendientes = prelacion.por_gestionar(r)
        assert not any(f["hecho"] or f["bloque"] in ("fuera", "hechos") for f in pendientes)


def test_cada_usuario_ve_solo_su_asignacion(app):
    with app.app_context():
        todos = {f["socio"].id for f in _filas(prelacion.lista(_usuario("admin")))}
        assert {f["socio"].id for f in _filas(prelacion.lista(_usuario("lider1")))} == todos
        for login in ("abogado1", "abogado2", "empresa1", "gestor1", "oficial.norte", "oficial.sur"):
            u = _usuario(login)
            propios = {f["op"].asignado_a_id for f in _filas(prelacion.lista(u))}
            assert propios == {u.id}, login
        assert {f["op"].agencia for f in _filas(prelacion.lista(_usuario("jefe.norte")))} == {"Norte"}


def test_condonado_no_recibe_avisos_automaticos(app):
    from crm.gestion_automatica import candidatos
    from crm.reclamos import frena_automaticos

    with app.app_context():
        elegidos = candidatos(hoy())
        for n in (27, 33):
            op = Operacion.query.filter_by(numero=f"OP-{PRIMERA + n - 1}").one()
            assert frena_automaticos(op) and op.socio_id not in elegidos


def test_provision_calculada():
    class Op:
        saldo_capital, saldo_total, producto, calificacion, estado_cartera = 1000, 1200, "Consumo", None, None
        tipo_garantia = valor_garantia = None
        dias_mora = 0
    op = Op()
    for dias, esperado in ((0, 10), (15, 20), (30, 30), (45, 60), (60, 100), (75, 200), (90, 400), (120, 600), (121, 1000)):
        op.dias_mora = dias
        assert riesgo.provision(op) == esperado
    op.tipo_garantia, op.valor_garantia = "autoliquidable", 400
    assert riesgo.provision(op) == 600
    op.dias_mora = 118
    assert riesgo.dias_para_cambiar(op) == (3, "E")
    op.dias_mora = 28
    assert riesgo.dias_para_cambiar(op) == (3, "B1 y a En resolución")


def test_pantallas_excel_y_porcentajes(app):
    c = app.test_client()

    def entrar(login):
        c.get("/salir")
        assert c.post("/ingresar", data={"usuario": login, "clave": "demo12345"}).status_code == 302

    entrar("admin")
    html = c.get("/mi-lista").get_data(as_text=True)
    texto = re.sub(r"<[^>]+>", " ", html).lower()
    assert "con fecha fija" in texto and "fuera de la lista" in texto and "provisión estimada" in texto
    assert "puntaje" not in texto and " pesos" not in texto and " caso" not in texto
    ws = load_workbook(BytesIO(c.get("/mi-lista?exportar=1").data)).active
    enc = [x.value for x in ws[1]]
    assert "Prioridad %" in enc and "Provisión estimada hoy" in enc and ws.max_row > 55

    pct = {f"{e}_{k}": v for e, d in prelacion.PORCENTAJES.items() for k, v in d.items()}
    pct.update({f"provision_{k}": v for k, v in riesgo.TABLA_PROVISION.items()})
    r = c.post("/mi-lista/porcentajes", data={**pct, "vencida_provision": "50"})
    assert "debe sumar 100" in r.get_data(as_text=True)
    r = c.post("/mi-lista/porcentajes", data={**pct, "provision_E": "50"})
    assert "no puede bajar" in r.get_data(as_text=True)
    r = c.post("/mi-lista/porcentajes", data={**pct, "vencida_provision": "20", "vencida_incumplimiento": "50"})
    assert r.status_code == 302
    with app.app_context():
        assert prelacion.porcentajes()["vencida"]["incumplimiento"] == 50
        assert _de(prelacion.lista(_usuario("admin")), 21)["partes"]["incumplimiento"] == 50
    c.post("/mi-lista/porcentajes", data={"restablecer": "1"})
    with app.app_context():
        assert prelacion.porcentajes() == prelacion.PORCENTAJES
        assert not db.session.get(Configuracion, prelacion.CLAVE_PORCENTAJES).valor

    entrar("gestor1")
    assert c.get("/mi-lista").status_code == 200 and c.get("/mi-lista/porcentajes").status_code == 403


def test_siguiente_y_gestionado_hoy(app):
    """Se ejecuta al final: registra una gestión de hoy sobre los datos del módulo."""
    with app.app_context():
        u = _usuario("empresa1")
        primero = prelacion.por_gestionar(prelacion.lista(u))[0]
        sid, op_id = primero["socio"].id, primero["op"].id
    c = app.test_client()
    c.post("/ingresar", data={"usuario": "empresa1", "clave": "demo12345"})
    assert f"/socio/{sid}?" in c.get("/mi-lista/siguiente").headers["Location"]
    assert f"/socio/{sid}?" not in c.get(f"/mi-lista/siguiente?saltar={sid}").headers["Location"]
    with app.app_context():
        u, op = _usuario("empresa1"), db.session.get(Operacion, op_id)
        registrar_gestion(op, u, categoria="prejudicial", tipo="Aviso por SMS", origen="automatico",
                          observacion=Gestion.FRASE_AUTOMATICA)
        db.session.commit()
        assert sid in {f["socio"].id for f in prelacion.por_gestionar(prelacion.lista(u))}
        registrar_gestion(op, u, categoria="prejudicial", tipo="Llamada telefónica", resultado="Promesa de pago",
                          monto_promesa=50, fecha_promesa=hoy() + timedelta(days=5))
        db.session.commit()
        r = prelacion.lista(u)
        assert sid not in {f["socio"].id for f in prelacion.por_gestionar(r)}
        assert sid in {f["socio"].id for f in r["hechos"]}
