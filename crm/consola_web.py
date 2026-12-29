"""Pantallas «Cambios por entidad» de la consola privada del creador."""
import os

from flask import abort, redirect, render_template, request, send_file, session, url_for

from . import normas, paquete, riesgo
from .consola_cambios import Registro
from .cumplimiento import POR_DEFECTO
from .demandas import SBU_POR_DEFECTO
from .entidades import TIPOS_ENTIDAD
from .utils import hoy

CARPETA_PLANTILLAS = os.path.join(os.path.dirname(__file__), "templates_consola")


def agregar_cambios(consola, entidades, csrf, exposicion=False):
    consola.jinja_env.filters["dia"] = normas.dia
    registro = consola.registro = Registro(entidades)

    def avisar(tipo, texto):
        session["aviso"] = [tipo, texto]

    @consola.route("/cambios")
    def cambios():
        funciones, activas = paquete.disponibles(), registro.activas()

        def celda(e, incluido, esta_en):
            return {"clave": e["clave"], "nombre": e["nombre"], "incluido": incluido,
                    "estado": registro.estado(e, incluido, esta_en)}

        grupos = {"especial": [], "mejora": []}
        for clave, f in funciones.items():
            grupos["mejora" if f.get("tipo") == "mejora" else "especial"].append({
                "clave": clave, **f,
                "celdas": [celda(e, clave in e["funciones"], lambda c, k=clave: k in c["funciones"]) for e in activas]})
        lista_normas = []
        for n in reversed(registro.datos["normas"]):
            def esta_en(c, n=n):
                return any(all(x[k] == n[k] for k in ("parametro", "valor", "desde", "hasta", "fuente"))
                           for x in c["normas"])

            lista_normas.append({**n, "nombre": normas.PARAMETROS[n["parametro"]], "alcance_txt": registro.alcance_txt(n),
                                 "resumen": normas.resumen(n["parametro"], n["valor"]),
                                 "celdas": [celda(e, registro.aplica(n, e), esta_en) for e in activas]})
        fichas = [{**e, "tipo_txt": TIPOS_ENTIDAD.get(e["tipo"], ""), "alojada": e["clave"] in registro.alojadas,
                   "instalado": registro.instalado(e), "al_dia": registro.al_dia(e), "generar": registro.por_generar(e)}
                  for e in registro.datos["entidades"]]
        iniciales = {"provision": riesgo.TABLA_PROVISION, "calificacion": riesgo.TABLA_SEPS, "sbu": SBU_POR_DEFECTO,
                     "abandono": 6, "contacto": {"dias": [int(d) for d in POR_DEFECTO["cumplimiento_dias"].split(",")],
                                                 "desde": POR_DEFECTO["cumplimiento_desde"],
                                                 "hasta": POR_DEFECTO["cumplimiento_hasta"], "maximo": 1}}
        return render_template("cambios.html", csrf=csrf(), aviso=session.pop("aviso", None), grupos=grupos,
                               normas=lista_normas, entidades=activas, fichas=fichas, TIPOS=TIPOS_ENTIDAD,
                               PARAMETROS=normas.PARAMETROS, CALIFICACIONES=normas.CALIFICACIONES,
                               SEGMENTOS=normas.SEGMENTOS, DIAS=normas.DIAS, iniciales=iniciales, hoy=hoy().isoformat(),
                               historial=list(reversed(registro.datos["historial"])), exposicion=exposicion,
                               version=paquete.version_programa(), formulario=session.pop("formulario", None) or {})

    def accion(ruta):
        """Ruta POST que muestra el resultado o el motivo del rechazo y vuelve a la pantalla."""
        def decorador(fn):
            def vista(**kw):
                try:
                    avisar("success", fn(request.form, **kw))
                except ValueError as ex:
                    avisar("danger", str(ex))
                return redirect(url_for("cambios"))
            consola.add_url_rule(ruta, fn.__name__, vista, methods=["POST"])
            return fn
        return decorador

    @accion("/cambios/funcion")
    def cambiar_funcion(f):
        incluir = f.get("incluir") == "1"
        nombres = registro.cambiar_funcion(f.get("funcion"), f.get("clave"), incluir, f.get("motivo"))
        if not nombres:
            return "No hubo cambios: ya estaba así."
        return (f"{'Incluida en' if incluir else 'Retirada de'}: {', '.join(nombres)}. Las demás entidades no cambian. "
                "Falta generar el paquete.")

    @accion("/cambios/norma")
    def publicar_norma(f):
        n = registro.publicar_norma(
            f.get("parametro"), normas.leer_valor(f.get("parametro"), f), normas.leer_fecha(f.get("desde"), "rige desde"),
            normas.leer_fecha(f.get("hasta"), "rige hasta", False), f.get("alcance"), f.get("tipo"),
            f.getlist("claves"), f.get("fuente"), f.get("motivo"))
        return f"Norma publicada para: {registro.alcance_txt(n)}. Falta generar los paquetes."

    @accion("/cambios/norma/<int:norma_id>/cerrar")
    def cerrar_norma(f, norma_id):
        registro.cerrar_norma(norma_id, normas.leer_fecha(f.get("hasta"), "rige hasta"), f.get("motivo"))
        return "Fecha final guardada. Falta generar los paquetes."

    @accion("/cambios/entidad")
    def crear_entidad(f):
        e = registro.crear_entidad(f.get("nombre"), f.get("tipo"), f.get("otros_nombres"))
        return f"{e['nombre']} registrada. Elija sus cambios y genere su paquete."

    @accion("/cambios/entidad/<clave>/archivar")
    def archivar_entidad(f, clave):
        registro.archivar(clave, f.get("motivo"))
        return "Guardado. Su historial se conserva."

    @accion("/cambios/entidad/<clave>/paquete")
    def generar_paquete(f, clave):
        p = registro.generar(clave, f.get("motivo"))
        nombre = registro.entidad(clave)["nombre"]
        if p["archivo"]:
            return f"Paquete {p['version']} de {nombre} generado. Descárguelo y entréguelo a su área de sistemas."
        return f"Cambios aplicados en {nombre}: versión {p['version']}. Las demás entidades no cambian."

    @accion("/cambios/entidad/<clave>/instalado")
    def marcar_instalado(f, clave):
        registro.marcar_instalado(clave, f.get("version"), normas.leer_fecha(f.get("fecha"), "instalación"))
        return "Instalación registrada."

    @consola.route("/cambios/entidad/<clave>/paquete/<version>")
    def descargar_paquete(clave, version):
        if exposicion:  # el programa no se descarga desde la versión de muestra en internet
            abort(404)
        try:
            ruta, nombre = registro.ruta_paquete(clave, version)
        except ValueError:
            abort(404)
        return send_file(ruta, as_attachment=True, download_name=nombre)
