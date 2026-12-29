"""Registro privado del creador: qué funciones y normas lleva cada entidad, y sus paquetes.

Se guarda en instance/consola/registro.json, solo en el equipo del creador. No contiene cartera ni datos de
socios. Nada se borra: las entidades se archivan, las normas se cierran y todo cambio queda en el historial.

Cada paquete es un .zip con el programa base, las funciones de esa entidad y paquete.json. No incluye la
consola, el soporte de varias entidades, las funciones ajenas ni el nombre de otros clientes: antes de
entregarlo se revisa todo su texto y, si aparece alguno, no se genera.
"""
import hashlib
import io
import json
import os
import re
import secrets
import threading
import unicodedata
import zipfile

from config import BASE_DIR, INSTANCE_DIR

from . import normas, paquete
from .entidades import TIPOS_ENTIDAD
from .utils import ahora

PRIORIDAD = {"todas": 1, "tipo": 2, "entidades": 3}
# Lo único que sale del programa base. Lo que no está aquí (pruebas, guías internas, consola) no se entrega.
ARCHIVOS = ("config.py", "requirements.txt", "VERSION", "Dockerfile", "docker-compose.yml", "crm.env.ejemplo",
            "iniciar.sh", "iniciar.bat", ".dockerignore", "docs/GUIA_DE_USO.md", "docs/GUIA_DE_FUNCIONAMIENTO.md",
            "docs/GUIA_SISTEMAS.md", "docs/INSTALACION.md", "docs/API.md", "docs/INTEGRACION_CORES.md")
INTERNOS = {"creador.py", "consola_cambios.py", "consola_web.py", "entidades.py", "exposicion.py", "app_entidad.py"}
TEXTO = (".py", ".html", ".md", ".txt", ".json", ".js", ".css", ".yml", ".sh", ".bat", ".ejemplo", ".svg", "VERSION",
         "Dockerfile", ".dockerignore")


def _simple(texto):
    t = unicodedata.normalize("NFD", (texto or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in t if unicodedata.category(c) != "Mn")).strip()


class Registro:
    def __init__(self, alojadas=(), carpeta=None):
        self.carpeta = carpeta or os.path.join(INSTANCE_DIR, "consola")
        self.ruta = os.path.join(self.carpeta, "registro.json")
        self.candado = threading.RLock()
        self.alojadas = {e["clave"]: e.get("archivo_paquete") or os.path.join(INSTANCE_DIR, e["clave"], "paquete.json")
                         for e in alojadas}
        os.makedirs(self.carpeta, exist_ok=True)
        self.datos = {"entidades": [], "normas": [], "historial": []}
        if os.path.exists(self.ruta):
            with open(self.ruta, encoding="utf-8") as fh:
                self.datos.update(json.load(fh))
        for e in alojadas:  # las de entidades.json aparecen solas
            if not self.entidad(e["clave"]):
                self.datos["entidades"].append(self._nueva(e["clave"], e["nombre"], e.get("tipo", "cooperativa")))
            self.entidad(e["clave"])["nombre"] = e["nombre"]

    # ---------------------------------------------------------------- datos
    @staticmethod
    def _nueva(clave, nombre, tipo):
        return {"clave": clave, "nombre": nombre, "tipo": tipo, "funciones": [], "paquetes": [], "otros_nombres": [],
                "archivada": False}

    def _guardar(self):
        temporal = self.ruta + ".tmp"
        with open(temporal, "w", encoding="utf-8") as fh:
            json.dump(self.datos, fh, ensure_ascii=False, indent=1)
        os.replace(temporal, self.ruta)

    def _anotar(self, accion, entidades, detalle, motivo=""):
        self.datos["historial"].append({"fecha": ahora().strftime("%d/%m/%Y %H:%M"), "accion": accion,
                                        "entidades": entidades, "detalle": detalle, "motivo": motivo})
        self._guardar()

    def entidad(self, clave):
        return next((e for e in self.datos["entidades"] if e["clave"] == clave), None)

    def _existente(self, clave):
        e = self.entidad(clave)
        if not e:
            raise ValueError("Esa entidad no existe.")
        return e

    def activas(self):
        return [e for e in self.datos["entidades"] if not e["archivada"]]

    @staticmethod
    def _motivo(texto):
        texto = (texto or "").strip()
        if len(texto) < 5:
            raise ValueError("Escriba el motivo del cambio.")
        return texto[:300]

    def crear_entidad(self, nombre, tipo, otros_nombres=""):
        nombre = (nombre or "").strip()[:120]
        if len(nombre) < 3:
            raise ValueError("Escriba el nombre de la entidad.")
        if tipo not in TIPOS_ENTIDAD:
            raise ValueError("Elija el tipo de entidad.")
        with self.candado:
            if any(_simple(e["nombre"]) == _simple(nombre) for e in self.datos["entidades"]):
                raise ValueError("Ya existe una entidad con ese nombre.")
            e = self._nueva("e" + secrets.token_hex(4), nombre, tipo)
            e["otros_nombres"] = [n.strip() for n in (otros_nombres or "").split(",") if len(n.strip()) >= 3]
            self.datos["entidades"].append(e)
            self._anotar("Entidad registrada", [nombre], TIPOS_ENTIDAD[tipo])
        return e

    def archivar(self, clave, motivo):
        motivo = self._motivo(motivo)
        with self.candado:
            e = self._existente(clave)
            e["archivada"] = not e["archivada"]
            self._anotar("Entidad archivada" if e["archivada"] else "Entidad reactivada", [e["nombre"]], "", motivo)

    # ---------------------------------------------------------------- funciones
    def cambiar_funcion(self, funcion, clave, incluir, motivo):
        """Incluye o retira una función en una entidad, o en todas las activas (clave «todas»)."""
        motivo, info = self._motivo(motivo), paquete.disponibles().get(funcion)
        if not info:
            raise ValueError("Esa función no existe.")
        with self.candado:
            destino = self.activas() if clave == "todas" else [self._existente(clave)]
            cambiadas = [e for e in destino if (funcion in e["funciones"]) != incluir]
            for e in cambiadas:
                e["funciones"] = sorted({*e["funciones"], funcion}) if incluir else \
                    [f for f in e["funciones"] if f != funcion]
            if cambiadas:
                self._anotar("Función incluida" if incluir else "Función retirada", [e["nombre"] for e in cambiadas],
                             info["nombre"], motivo)
        return [e["nombre"] for e in cambiadas]

    # ---------------------------------------------------------------- normas
    def publicar_norma(self, parametro, valor, desde, hasta, alcance, tipo, claves, fuente, motivo):
        motivo, fuente = self._motivo(motivo), (fuente or "").strip()[:200]
        if parametro not in normas.PARAMETROS:
            raise ValueError("Elija qué cambia con la norma.")
        if hasta and hasta < desde:
            raise ValueError("La fecha final no puede ser anterior a la de inicio.")
        with self.candado:
            if alcance == "tipo" and tipo not in TIPOS_ENTIDAD:
                raise ValueError("Elija el tipo de entidad.")
            if alcance == "entidades":
                claves = [c for c in claves if self.entidad(c)]
                if not claves:
                    raise ValueError("Marque al menos una entidad.")
            if alcance not in PRIORIDAD:
                raise ValueError("Elija a quién se aplica la norma.")
            n = {"id": max((x["id"] for x in self.datos["normas"]), default=0) + 1, "parametro": parametro,
                 "valor": valor, "desde": desde, "hasta": hasta, "alcance": alcance,
                 "tipo": tipo if alcance == "tipo" else None, "claves": claves if alcance == "entidades" else [],
                 "fuente": fuente}
            for e in self.activas():
                if self.aplica(n, e):  # la fuente viaja en el paquete: no puede nombrar a otro cliente
                    ajeno = self._ajeno(fuente, e)
                    if ajeno:
                        raise ValueError(f"La fuente menciona a «{ajeno}» y la vería otra entidad. Escríbala sin nombres.")
            self.datos["normas"].append(n)
            self._anotar("Norma publicada", [self.alcance_txt(n)],
                         f"{normas.PARAMETROS[parametro]}, desde {normas.dia(desde)}: {normas.resumen(parametro, valor)}",
                         motivo)
        return n

    def cerrar_norma(self, norma_id, hasta, motivo):
        motivo = self._motivo(motivo)
        with self.candado:
            n = next((x for x in self.datos["normas"] if x["id"] == norma_id), None)
            if not n:
                raise ValueError("Esa norma no existe.")
            if hasta < n["desde"]:
                raise ValueError("La fecha final no puede ser anterior a la de inicio.")
            n["hasta"] = hasta
            self._anotar("Norma con fecha final", [self.alcance_txt(n)],
                         f"{normas.PARAMETROS[n['parametro']]}: rige hasta {normas.dia(hasta)}", motivo)

    @staticmethod
    def aplica(n, e):
        return n["alcance"] == "todas" or (n["alcance"] == "tipo" and n["tipo"] == e["tipo"]) or e["clave"] in n["claves"]

    def alcance_txt(self, n):
        if n["alcance"] == "todas":
            return "Todas las entidades"
        if n["alcance"] == "tipo":
            return f"Tipo: {TIPOS_ENTIDAD[n['tipo']]}"
        return ", ".join(self.entidad(c)["nombre"] for c in n["claves"])

    def normas_de(self, e):
        """Las normas de la entidad como viajan en su paquete: sin alcance ni nombres."""
        return [{"parametro": n["parametro"], "valor": n["valor"], "desde": n["desde"], "hasta": n["hasta"],
                 "fuente": n["fuente"], "prioridad": PRIORIDAD[n["alcance"]], "orden": i}
                for i, n in enumerate(x for x in self.datos["normas"] if self.aplica(x, e))]

    # ---------------------------------------------------------------- paquetes
    def _contenido(self, e):
        return {"programa": paquete.version_programa(), "funciones": list(e["funciones"]), "normas": self.normas_de(e)}

    @staticmethod
    def instalado(e):
        return next((p for p in reversed(e["paquetes"]) if p["instalado"]), None)

    def al_dia(self, e):
        p = self.instalado(e)
        return bool(p) and p["contenido"] == self._contenido(e)

    def por_generar(self, e):
        return not e["paquetes"] or e["paquetes"][-1]["contenido"] != self._contenido(e)

    def estado(self, e, incluido, esta_en):
        """Cómo va un cambio en una entidad. `esta_en(contenido)` dice si un paquete ya lo trae."""
        p = self.instalado(e)
        instalado = bool(p) and esta_en(p["contenido"])
        listo = bool(e["paquetes"]) and esta_en(e["paquetes"][-1]["contenido"])
        if incluido:
            return "Instalado" if instalado else ("Paquete por instalar" if listo else "En el próximo paquete")
        return "Se retira al actualizar" if instalado else "No incluido"

    def _ajeno(self, texto, e):
        """Nombre de otro cliente que aparece en el texto, o None."""
        plano, propio = _simple(texto), _simple(" ".join([e["nombre"], *e.get("otros_nombres", [])]))
        for otra in self.datos["entidades"]:
            if otra["clave"] == e["clave"]:
                continue
            for nombre in map(_simple, [otra["nombre"], *otra.get("otros_nombres", [])]):
                if nombre not in propio and re.search(rf"(?<!\w){re.escape(nombre)}(?!\w)", plano):
                    return otra["nombre"]
        return None

    def generar(self, clave, motivo):
        """Arma el paquete de la entidad. En las alojadas en este servidor el cambio rige en el acto."""
        motivo = self._motivo(motivo)
        with self.candado:
            e = self._existente(clave)
            if e["archivada"]:
                raise ValueError("La entidad está archivada.")
            faltan = [f for f in e["funciones"] if f not in paquete.disponibles()]
            if faltan:
                raise ValueError(f"Falta el programa de estas funciones: {', '.join(faltan)}.")
            contenido = self._contenido(e)
            version = f"{contenido['programa']}.{len(e['paquetes']) + 1}"
            manifiesto = {"entidad": e["nombre"], "version": version, "generado": ahora().strftime("%Y-%m-%d"),
                          "funciones": contenido["funciones"], "normas": contenido["normas"]}
            p = {"version": version, "fecha": ahora().strftime("%d/%m/%Y %H:%M"), "motivo": motivo,
                 "contenido": contenido, "instalado": None, "archivo": None, "sha256": None}
            if clave in self.alojadas:
                self._aplicar(clave, manifiesto)
                p["instalado"], accion = p["fecha"], "Cambios aplicados"
            else:
                datos = self.armar_zip(e, manifiesto)
                p["archivo"], p["sha256"] = f"ManzCore360_{version}.zip", hashlib.sha256(datos).hexdigest()
                carpeta = os.path.join(self.carpeta, "paquetes", clave)
                os.makedirs(carpeta, exist_ok=True)
                with open(os.path.join(carpeta, p["archivo"]), "wb") as fh:
                    fh.write(datos)
                accion = "Paquete generado"
            e["paquetes"].append(p)
            self._anotar(accion, [e["nombre"]], f"Versión {version}", motivo)
        return p

    def _aplicar(self, clave, manifiesto):
        ruta = self.alojadas[clave]
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(manifiesto, fh, ensure_ascii=False, indent=1)
        os.replace(ruta + ".tmp", ruta)

    def ruta_paquete(self, clave, version):
        e = self._existente(clave)
        p = next((x for x in e["paquetes"] if x["version"] == version and x["archivo"]), None)
        if not p:
            raise ValueError("Ese paquete no existe.")
        return os.path.join(self.carpeta, "paquetes", e["clave"], p["archivo"]), p["archivo"]

    def marcar_instalado(self, clave, version, fecha):
        with self.candado:
            e = self._existente(clave)
            p = next((x for x in e["paquetes"] if x["version"] == version), None)
            if not p:
                raise ValueError("Ese paquete no existe.")
            p["instalado"] = normas.dia(fecha)
            # Si la entidad volvió a una versión anterior, esa pasa a ser la última instalada.
            for otro in e["paquetes"][e["paquetes"].index(p) + 1:]:
                otro["instalado"] = None
            self._anotar("Instalación registrada", [e["nombre"]], f"Versión {version}, el {p['instalado']}")

    def armar_zip(self, e, manifiesto):
        archivos = {}
        for ruta in ARCHIVOS:
            with open(os.path.join(BASE_DIR, *ruta.split("/")), "rb") as fh:
                archivos[ruta] = fh.read()
        base = os.path.join(BASE_DIR, "crm")
        for carpeta, subcarpetas, nombres in os.walk(base):
            rel = os.path.relpath(carpeta, base).replace(os.sep, "/")
            subcarpetas[:] = [s for s in subcarpetas if s != "__pycache__" and not (rel == "." and s == "templates_consola")
                              and not (rel == "opcionales" and s not in manifiesto["funciones"])]
            for n in nombres:
                if not (rel == "." and n in INTERNOS):
                    with open(os.path.join(carpeta, n), "rb") as fh:
                        archivos["crm/" + ("" if rel == "." else rel + "/") + n] = fh.read()
        with open(os.path.join(base, "app_entidad.py"), "rb") as fh:
            archivos["app.py"] = fh.read()
        archivos["paquete.json"] = json.dumps(manifiesto, ensure_ascii=False, indent=1).encode()
        archivos["LEAME.txt"] = LEAME.format(version=manifiesto["version"]).replace("\n", "\r\n").encode("utf-8-sig")
        for ruta, datos in archivos.items():
            if ruta.endswith(TEXTO):
                ajeno = self._ajeno(datos.decode("utf-8", "replace"), e)
                if ajeno:
                    raise ValueError(f"No se generó: el archivo {ruta} menciona a «{ajeno}», que es otro cliente.")
        salida = io.BytesIO()
        with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
            for ruta in sorted(archivos):
                info = zipfile.ZipInfo("ManzCore360/" + ruta, ahora().timetuple()[:6])
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (0o755 if ruta.endswith(".sh") else 0o644) << 16
                z.writestr(info, archivos[ruta])
        return salida.getvalue()


LEAME = """ManzCore 360, versión {version}

INSTALAR POR PRIMERA VEZ
Siga docs/INSTALACION.md.

ACTUALIZAR UNA INSTALACIÓN EXISTENTE
1. Respalde la base de datos y la carpeta instance.
2. Detenga el servicio.
3. Guarde una copia de la carpeta actual del programa.
4. Copie estos archivos sobre los del programa. No borre instance, .env ni crm.env.
5. Instale los requisitos:  pip install -r requirements.txt
6. Actualice la base:       flask --app app actualizar-db
7. Inicie el servicio. La versión aparece al pie del menú.

VOLVER A LA VERSIÓN ANTERIOR
Detenga el servicio, ponga de nuevo la copia del paso 3 e inícielo. La información se conserva.
Con Docker, vea la sección de actualización en docs/INSTALACION.md.
"""
