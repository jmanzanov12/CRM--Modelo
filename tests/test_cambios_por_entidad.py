"""Cambios por entidad: funciones y normas propias, consola del creador y paquetes separados."""
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import time, timedelta

import pytest
from werkzeug.datastructures import MultiDict
from werkzeug.security import generate_password_hash
from werkzeug.test import Client

from config import TestConfig
from crm import create_app, normas, paquete, prelacion, riesgo
from crm.abandono import diario_desde, meses_abandono
from crm.consola_cambios import Registro
from crm.cumplimiento import reglas
from crm.demandas import tope_monitorio
from crm.models import Configuracion, Socio, User, db
from crm.utils import hoy

AYER, MANANA = [(hoy() + timedelta(days=d)).isoformat() for d in (-1, 1)]
TABLA = {"A1": 1, "A2": 2, "A3": 3, "B1": 6, "B2": 15, "C1": 25, "C2": 50, "D": 70, "E": 100}


def _norma(parametro, valor, desde=AYER, hasta=None, prioridad=1, orden=0):
    return {"parametro": parametro, "valor": valor, "desde": desde, "hasta": hasta, "prioridad": prioridad,
            "orden": orden, "fuente": ""}


@pytest.fixture()
def app(tmp_path):
    ruta = tmp_path / "paquete.json"

    class Cfg(TestConfig):
        UPLOAD_FOLDER = str(tmp_path / "docs")
        ARCHIVO_PAQUETE = str(ruta)

    app = create_app(Cfg)

    def poner(funciones=(), lista=(), version="1.0.1"):
        ruta.write_text(json.dumps({"entidad": "X", "version": version, "funciones": list(funciones),
                                    "normas": list(lista)}), encoding="utf-8")
        paquete._leidos.clear()
    app.poner = poner
    with app.app_context():
        u = User(usuario="admin", nombre="ADMIN", rol="admin", debe_cambiar_clave=False)
        u.set_password("clave12345")
        db.session.add_all([u, Socio(cedula="0401234567", nombre="SOCIO UNO")])
        db.session.commit()
        yield app


@pytest.fixture()
def cliente(app):
    c = app.test_client()
    c.post("/ingresar", data={"usuario": "admin", "clave": "clave12345"})
    return c


# ---------------------------------------------------------------- funciones
def test_funciones_nacen_apagadas_y_apagar_no_borra(app, cliente):
    assert cliente.get("/reporte-semanal/").status_code == 404
    assert cliente.post("/convenio/1", data={"numero": "C-1"}).status_code == 404
    pagina = cliente.get("/socio/1").get_data(as_text=True)
    assert "Número de convenio" not in pagina and "Reporte semanal" not in pagina
    app.poner(["reporte_semanal", "numero_convenio"])
    assert "Reporte semanal" in cliente.get("/").get_data(as_text=True)
    assert cliente.get("/reporte-semanal/").status_code == 200
    assert cliente.get("/reporte-semanal/?exportar=1").mimetype.endswith("sheet")
    cliente.post("/convenio/1", data={"numero": "C-778"})
    assert "C-778" in cliente.get("/socio/1").get_data(as_text=True)
    app.poner([])
    assert "C-778" not in cliente.get("/socio/1").get_data(as_text=True)
    app.poner(["numero_convenio"])
    assert "C-778" in cliente.get("/socio/1").get_data(as_text=True)
    assert "Versión 1.0.1" in cliente.get("/").get_data(as_text=True)


def test_reporte_semanal_solo_para_administracion(app):
    app.poner(["reporte_semanal"])
    g = User(usuario="gestor", nombre="G", rol="gestor", debe_cambiar_clave=False)
    g.set_password("clave12345")
    db.session.add(g)
    db.session.commit()
    c = app.test_client()
    c.post("/ingresar", data={"usuario": "gestor", "clave": "clave12345"})
    assert "Reporte semanal" not in c.get("/").get_data(as_text=True)
    assert c.get("/reporte-semanal/").status_code == 403


# ---------------------------------------------------------------- normas
def test_norma_con_fecha_y_prioridad():
    lista = [_norma("sbu", 500), _norma("sbu", 520, desde=MANANA), _norma("sbu", 480, prioridad=3, hasta=hoy().isoformat())]
    assert normas.elegir(lista, "sbu", hoy())["valor"] == 480  # manda la propia
    assert normas.elegir(lista, "sbu", hoy() + timedelta(days=1))["valor"] == 520  # terminó la propia
    assert normas.elegir(lista, "sbu", hoy() - timedelta(days=30)) is None


def test_cada_parametro_usa_la_norma(app):
    assert (meses_abandono(), diario_desde(), tope_monitorio(), riesgo.calcular(20, "Consumo")) == (6, 5, 24100, "A3")
    corta = {**riesgo.TABLA_SEPS, "consumo": [0, 5, 10, 15, 25, 30, 35, 40]}
    app.poner(lista=[_norma("abandono", 4), _norma("sbu", 500), _norma("calificacion", corta)])
    assert (meses_abandono(), diario_desde(), tope_monitorio(), riesgo.calcular(20, "Consumo")) == (4, 3, 25000, "B2")
    app.poner(lista=[_norma("abandono", 4, desde=MANANA)])
    assert meses_abandono() == 6  # aún no rige


def test_provision_nueva_llega_aunque_ya_se_guardaron_porcentajes(app):
    # Lo que guardaban las versiones anteriores: la tabla completa
    db.session.add(Configuracion(clave="tabla_provision", valor=json.dumps({**riesgo.TABLA_PROVISION, "D": 80})))
    db.session.commit()
    app.poner(lista=[_norma("provision", TABLA)])
    assert prelacion.tabla_provision() == {**TABLA, "D": 80}  # la norma, y lo que la entidad provisiona de más
    form = {f"{e}_{k}": v for e, f in prelacion.PORCENTAJES.items() for k, v in f.items()}
    with pytest.raises(ValueError, match="C1"):
        prelacion.guardar({**form, **{f"provision_{c}": v for c, v in {**TABLA, "C1": 20}.items()}})
    prelacion.guardar({**form, **{f"provision_{c}": v for c, v in {**TABLA, "A1": 2}.items()}})
    db.session.commit()
    assert prelacion.tabla_provision() == {**TABLA, "A1": 2}
    app.poner()
    assert prelacion.tabla_provision() == {**riesgo.TABLA_PROVISION, "A1": 2}


def test_contacto_mas_estricto_pero_no_mas_amplio(app, cliente):
    app.poner(lista=[_norma("contacto", {"dias": [0, 1, 2, 3, 4], "desde": "08:00", "hasta": "18:00", "maximo": 1})])
    assert (reglas()["desde"], reglas()["hasta"]) == (time(8), time(18))
    datos = {"dias": ["0", "1"], "desde": "09:00", "hasta": "19:00", "maximo": "1", "modo": "bloquear"}
    assert "no más amplias" in cliente.post("/admin/cumplimiento", data=datos, follow_redirects=True).get_data(as_text=True)
    cliente.post("/admin/cumplimiento", data={**datos, "hasta": "17:00"})
    r = reglas()
    assert (r["dias"], r["desde"], r["hasta"]) == ({0, 1}, time(9), time(17))


def test_paquete_danado_no_pasa_en_silencio(tmp_path):
    ruta = tmp_path / "p.json"
    ruta.write_text("{roto", encoding="utf-8")
    with pytest.raises(ValueError):
        paquete.leer(str(ruta))


def test_revision_de_valores():
    with pytest.raises(ValueError, match="empeora"):
        normas.leer_valor("provision", MultiDict({f"provision_{c}": 100 - i for i, c in enumerate(normas.CALIFICACIONES)}))
    with pytest.raises(ValueError, match="inicio"):
        normas.leer_valor("contacto", MultiDict({"dias": "1", "hora_desde": "20:00", "hora_hasta": "07:00", "maximo": 1}))
    with pytest.raises(ValueError):
        normas.leer_valor("sbu", MultiDict({"sbu": "nan"}))


# ---------------------------------------------------------------- consola y paquetes
@pytest.fixture()
def registro(tmp_path):
    r = Registro(carpeta=str(tmp_path / "consola"))
    r.a = r.crear_entidad("Cooperativa Primavera", "cooperativa", "Primavera, COACPRIM")["clave"]
    r.b = r.crear_entidad("Banco Horizonte", "banco")["clave"]
    return r


def _zip(r, clave, version):
    return zipfile.ZipFile(r.ruta_paquete(clave, version)[0])


def test_paquete_lleva_solo_lo_suyo(registro):
    r = registro
    assert r.cambiar_funcion("reporte_semanal", r.a, True, "Oficio 12") == ["Cooperativa Primavera"]
    r.publicar_norma("sbu", 500, AYER, None, "todas", None, [], "Acuerdo ministerial", "Cambio anual")
    r.publicar_norma("abandono", 5, AYER, None, "entidades", None, [r.a], "Reglamento interno", "Pedido de gerencia")
    r.publicar_norma("sbu", 505, AYER, None, "tipo", "banco", [], "", "Norma de bancos")
    pa, pb = r.generar(r.a, "Primera entrega"), r.generar(r.b, "Primera entrega")
    za, zb = _zip(r, r.a, pa["version"]), _zip(r, r.b, pb["version"])
    na, nb = za.namelist(), zb.namelist()
    assert any("reporte_semanal" in n for n in na) and not any("reporte_semanal" in n for n in nb)
    assert not any("numero_convenio" in n for n in na + nb)
    for n in na + nb:
        assert not re.search(r"creador|consola|entidades\.py|exposicion|tests/|SERVIDOR_WINDOWS|DOMINIO_PROPIO|render", n), n
    ma, mb = [json.loads(z.read("ManzCore360/paquete.json")) for z in (za, zb)]
    assert [(n["parametro"], n["valor"]) for n in ma["normas"]] == [("sbu", 500), ("abandono", 5)]
    assert normas.elegir(mb["normas"], "sbu", hoy())["valor"] == 505
    texto_b = "\n".join(zb.read(n).decode("utf-8", "replace") for n in nb if not n.endswith((".png", ".woff2", ".woff")))
    assert "Primavera" not in texto_b and "COACPRIM" not in texto_b
    assert "Oficio 12" not in "".join(za.read(n).decode("utf-8", "replace") for n in na if n.endswith(".json"))
    for resto in ("consola del creador", "crm_creador", "varias entidades", "otra entidad", "otras entidades"):
        assert resto not in texto_b.lower(), resto


def test_no_se_genera_si_nombra_a_otro_cliente(registro, monkeypatch):
    r = registro
    with pytest.raises(ValueError, match="sin nombres"):
        r.publicar_norma("sbu", 500, AYER, None, "todas", None, [], "Pedido por COACPRIM", "Cambio anual")
    from crm import consola_cambios

    monkeypatch.setattr(consola_cambios, "LEAME", "{version} hecho para la cooperativa PRIMAVERA")
    with pytest.raises(ValueError, match="otro cliente"):
        r.generar(r.b, "Entrega")
    assert not r.entidad(r.b)["paquetes"]
    r.generar(r.a, "Entrega")


def test_estados_versiones_e_historial(registro, tmp_path):
    r = registro
    e = r.entidad(r.a)
    en = lambda c: "reporte_semanal" in c["funciones"]  # noqa: E731
    r.cambiar_funcion("reporte_semanal", r.a, True, "Oficio 12")
    assert r.estado(e, True, en) == "En el próximo paquete"
    p1 = r.generar(r.a, "Entrega")
    assert r.estado(e, True, en) == "Paquete por instalar" and not r.al_dia(e)
    r.marcar_instalado(r.a, p1["version"], "2026-12-29")
    assert r.estado(e, True, en) == "Instalado" and r.al_dia(e)
    r.cambiar_funcion("reporte_semanal", r.a, False, "Ya no la usan")
    assert r.estado(e, False, en) == "Se retira al actualizar"
    p2 = r.generar(r.a, "Segunda entrega")
    r.marcar_instalado(r.a, p2["version"], "2026-12-30")
    r.marcar_instalado(r.a, p1["version"], "2026-12-31")  # volvió a la anterior
    assert r.instalado(e)["version"] == p1["version"] == "1.0.1"
    assert Registro(carpeta=r.carpeta).datos == r.datos  # todo queda guardado
    assert len(r.datos["historial"]) == 9
    with pytest.raises(ValueError, match="motivo"):
        r.cambiar_funcion("reporte_semanal", r.a, True, " ")


CODIGO = """
import os, json
from app import app
from crm.models import db, User
from crm.seed import cargar_catalogos
from crm import normas
with app.app_context():
    cargar_catalogos()
    u = User(usuario='admin', nombre='A', rol='admin', debe_cambiar_clave=False); u.set_password('clave12345')
    db.session.add(u); db.session.commit()
    n = normas.valor('abandono', 6)
c = app.test_client()
import re
t = re.search(r'name="_csrf" value="([^"]+)"', c.get('/ingresar').get_data(as_text=True)).group(1)
c.post('/ingresar', data={'usuario': 'admin', 'clave': 'clave12345', '_csrf': t})
inicio = c.get('/')
print(json.dumps([inicio.status_code, c.get('/reporte-semanal/').status_code, c.get('/ayuda/sistemas').status_code, n,
                  'Reporte semanal' in inicio.get_data(as_text=True)]))
"""


def test_dos_instalaciones_separadas_funcionan_solas(registro, tmp_path):
    """Descomprime los dos paquetes y arranca cada uno por su cuenta, como en el servidor de cada entidad."""
    r = registro
    r.cambiar_funcion("reporte_semanal", r.a, True, "Oficio 12")
    r.publicar_norma("abandono", 5, AYER, None, "entidades", None, [r.a], "", "Pedido de gerencia")
    entorno = {k: v for k, v in os.environ.items() if not k.startswith("CRM_") and k not in ("DATABASE_URL", "PYTHONPATH")}
    procesos = []
    for clave in (r.a, r.b):
        _zip(r, clave, r.generar(clave, "Entrega")["version"]).extractall(tmp_path / clave)
        procesos.append(subprocess.Popen([sys.executable, "-c", CODIGO], cwd=tmp_path / clave / "ManzCore360", env=entorno,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    salidas = [p.communicate(timeout=100) for p in procesos]
    assert [json.loads(s.splitlines()[-1]) if s else e for s, e in salidas] == [[200, 200, 200, 5, True],
                                                                                [200, 404, 200, 6, False]]


def test_consola_en_pantalla(tmp_path, monkeypatch):
    from crm import consola_cambios
    from crm.entidades import crear_aplicaciones

    monkeypatch.setattr(consola_cambios, "INSTANCE_DIR", str(tmp_path))
    monkeypatch.setenv("CRM_CREADOR_CLAVE_HASH", generate_password_hash("clave-del-creador"))
    monkeypatch.delenv("CRM_CREADOR_DOMINIO", raising=False)
    entidades = [{"clave": c, "nombre": n, "tipo": "cooperativa", "dominios": [],
                  "archivo_paquete": str(tmp_path / c / "paquete.json"),
                  "config": {"DATABASE_URL": "sqlite://", "UPLOAD_FOLDER": str(tmp_path / c / "docs"),
                             "ARCHIVO_PAQUETE": str(tmp_path / c / "paquete.json")}}
                 for c, n in (("uno", "Coop Uno"), ("dos", "Coop Dos"))]
    wsgi, apps = crear_aplicaciones(entidades, TestConfig)
    c = Client(wsgi)
    assert c.get("/creador/cambios").status_code == 302  # sin clave no se ve
    c.post("/creador/ingresar", data={"clave": "clave-del-creador"})
    html = c.get("/creador/cambios").get_data(as_text=True)
    csrf = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
    datos = {"funcion": "reporte_semanal", "clave": "uno", "incluir": "1", "motivo": "Oficio 12"}
    assert c.post("/creador/cambios/funcion", data=datos).status_code == 400  # sin el sello de la sesión

    def enviar(ruta, **d):
        return c.post("/creador/cambios" + ruta, data={"_csrf": csrf, **d}, follow_redirects=True).get_data(as_text=True)

    assert "Incluida en: Coop Uno" in enviar("/funcion", **datos)
    for a in apps.values():
        with a.app_context():
            assert not paquete.activa("reporte_semanal")  # aún no se aplica
    assert "Cambios aplicados en Coop Uno" in enviar("/entidad/uno/paquete", motivo="Oficio 12")
    estados = []
    for a in apps.values():
        with a.app_context():
            estados.append(paquete.activa("reporte_semanal"))
    assert estados == [True, False]
    assert "Norma publicada para: Coop Dos" in enviar("/norma", parametro="abandono", abandono="4", desde=AYER,
                                                      alcance="entidades", claves="dos", motivo="Reglamento")
    enviar("/entidad/dos/paquete", motivo="Reglamento")
    with apps["dos"].app_context():
        assert meses_abandono() == 4
    with apps["uno"].app_context():
        assert meses_abandono() == 6
    assert "registrada" in enviar("/entidad", nombre="Banco Tres", tipo="banco")
    clave = next(e["clave"] for e in json.loads((tmp_path / "consola" / "registro.json").read_text())["entidades"]
                 if e["nombre"] == "Banco Tres")
    assert "Descárguelo" in enviar(f"/entidad/{clave}/paquete", motivo="Primera entrega")
    r = c.get(f"/creador/cambios/entidad/{clave}/paquete/1.0.1")
    assert zipfile.ZipFile(io.BytesIO(r.data)).testzip() is None
    assert "Escriba el motivo" in enviar("/funcion", **{**datos, "motivo": ""})
    assert Client(wsgi).get(f"/creador/cambios/entidad/{clave}/paquete/1.0.1").status_code == 302
