"""Arranque de la aplicación (patrón 'application factory' de Flask)."""
import json
import os
import secrets
from datetime import timedelta

import click
from flask import Flask, abort, redirect, render_template, request, session, url_for
from flask_login import LoginManager, current_user

from config import Config

from .models import CALIFICACIONES_RECLAMO, ORIGENES_RECLAMO, ROLES, TIPOS_CARTERA, User, db
from .utils import dinero, fecha_txt, hoy

login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "Ingrese con su usuario y clave."
login_manager.login_message_category = "warning"


@login_manager.user_loader
def cargar_usuario(user_id):
    return db.session.get(User, int(user_id))


def create_app(config_class=Config):
    app = Flask(__name__, instance_relative_config=False)
    app.config.from_object(config_class)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///"):
        os.makedirs(os.path.dirname(app.config["SQLALCHEMY_DATABASE_URI"][10:]), exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    from .intercambio import registrar_eventos

    registrar_eventos()  # eventos en línea para el core (gestiones, acuerdos, pagos)

    from .alertas import bp as alertas_bp
    from .api import bp as api_bp
    from .auth import bp as auth_bp
    from .views import bp as main_bp
    from .admin import bp as admin_bp
    from .tablero import bp as tablero_bp
    from .seguimiento import bp as seguimiento_bp
    from .modelos import bp as modelos_bp
    from .reclamos import bp as reclamos_bp
    from .movil import bp as movil_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(alertas_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(tablero_bp)
    app.register_blueprint(seguimiento_bp)
    app.register_blueprint(modelos_bp)
    app.register_blueprint(reclamos_bp)
    app.register_blueprint(movil_bp)
    from .normativa import bp as normativa_bp

    app.register_blueprint(normativa_bp)
    from .lideres import bp as lideres_bp

    app.register_blueprint(lideres_bp)
    from .asignacion import bp as asignacion_bp

    app.register_blueprint(asignacion_bp)
    from .notificaciones import bp as notificaciones_bp
    from .contactos import bp as contactos_bp
    from .gestion_automatica import bp as gestion_automatica_bp

    app.register_blueprint(contactos_bp)
    from .avisos_acuerdo import bp as avisos_acuerdo_bp

    app.register_blueprint(avisos_acuerdo_bp)
    app.register_blueprint(gestion_automatica_bp)

    app.register_blueprint(notificaciones_bp)
    from .ayuda import bp as ayuda_bp

    app.register_blueprint(ayuda_bp)
    from .registro import bp as registro_bp

    app.register_blueprint(registro_bp)
    from .rastreo import bp as rastreo_bp

    app.register_blueprint(rastreo_bp)
    from .firma_web import bp as firma_bp
    from .doble_factor import bp as doble_factor_bp

    app.register_blueprint(doble_factor_bp)

    app.register_blueprint(firma_bp)
    from .alivios import bp as alivios_bp

    app.register_blueprint(alivios_bp)
    from .gracia import bp as gracia_bp

    app.register_blueprint(gracia_bp)
    from .exportar_ficha import bp as ficha_exportar_bp

    app.register_blueprint(ficha_exportar_bp)
    from .demandas import bp as demandas_bp

    app.register_blueprint(demandas_bp)
    from .reasignaciones import bp as reasignaciones_bp

    app.register_blueprint(reasignaciones_bp)

    # Filtros para las plantillas HTML
    def estatico(nombre):
        """URL de un archivo propio (estilos, scripts) con su versión: el celular, que guarda copia de estos
        archivos, descarga la nueva en cuanto cambia."""
        try:
            v = int(os.path.getmtime(os.path.join(app.static_folder, nombre)))
        except OSError:
            v = 0
        return url_for("static", filename=nombre, v=v)

    app.jinja_env.globals["estatico"] = estatico
    app.jinja_env.filters["dinero"] = dinero
    app.jinja_env.filters["fecha"] = fecha_txt
    app.jinja_env.globals.update(ROLES=ROLES, TIPOS_CARTERA=TIPOS_CARTERA, hoy=hoy, csrf_token=_csrf_token,
                                url_pagina=_url_pagina, timedelta=timedelta,
                                CALIFICACIONES_RECLAMO=CALIFICACIONES_RECLAMO, ORIGENES_RECLAMO=ORIGENES_RECLAMO)

    @app.context_processor
    def contexto():
        datos = {"institucion": app.config["NOMBRE_INSTITUCION"], "logo_entidad": _logo_entidad(),
                 "marca": app.config.get("MARCA", "ManzCore 360"), "firma": app.config.get("FIRMA", ""),
                 "tema": _tema()}
        if current_user.is_authenticated:
            from .alertas import contar_alertas

            datos["total_alertas"] = contar_alertas(current_user)
            datos["mapa_mosaicos"] = app.config["MAPA_MOSAICOS"]
            datos["mapa_atribucion"] = app.config["MAPA_ATRIBUCION"]
        return datos

    @app.before_request
    def proteger():
        session.permanent = True
        # Protección CSRF para formularios (la API usa llave propia).
        if request.method == "POST" and not request.path.startswith("/api/") and not app.config.get("TESTING"):
            token = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not token or token != session.get("_csrf"):
                abort(400, "La sesión expiró. Vuelva a cargar la página e intente de nuevo.")
        # Clave temporal y doble factor exigido: no se puede usar el CRM hasta cumplirlos.
        libres = ("auth.cambiar_clave", "auth.logout", "static", "doble_factor.configurar", "movil.service_worker",
                  "movil.manifest", "movil.sin_conexion")
        if current_user.is_authenticated and request.endpoint and request.endpoint not in libres \
                and not request.path.startswith("/api/"):
            if current_user.debe_cambiar_clave:
                return redirect(url_for("auth.cambiar_clave"))
            from .doble_factor import exigido

            if not current_user.doble_factor and exigido(current_user):
                return redirect(url_for("doble_factor.configurar"))

    @app.after_request
    def cabeceras(resp):
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if request.is_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    @app.errorhandler(403)
    def prohibido(_):
        return render_template("error.html", titulo="Sin permiso",
                               mensaje="No tiene permiso para ver esta información."), 403

    @app.errorhandler(404)
    def no_encontrado(_):
        return render_template("error.html", titulo="No encontrado",
                               mensaje="La página o el registro no existe."), 404

    @app.errorhandler(400)
    def solicitud_invalida(e):
        return render_template("error.html", titulo="Solicitud no válida", mensaje=getattr(e, "description", "")), 400

    @app.errorhandler(413)
    def muy_grande(_):
        return render_template("error.html", titulo="Archivo muy grande",
                               mensaje="El archivo supera el tamaño máximo permitido."), 413

    @app.errorhandler(405)
    def metodo_no_permitido(_):
        return render_template("error.html", titulo="Acción no permitida",
                               mensaje="Esta acción no se puede realizar desde aquí."), 405

    @app.errorhandler(500)
    def error_interno(_):
        db.session.rollback()
        return render_template("error.html", titulo="Ocurrió un error",
                               mensaje="Algo salió mal. Intente de nuevo; si persiste, avise al administrador."), 500

    registrar_comandos(app)
    with app.app_context():
        db.create_all()
    return app


def _url_pagina(numero):
    """URL de la página actual conservando los filtros, cambiando solo el número de página."""
    args = request.args.to_dict()
    args["page"] = numero
    return url_for(request.endpoint, **(request.view_args or {}), **args)


TEMA_INSTITUCIONAL = {"color_menu": "#1b2a41", "color_acento": "#2f5d8a"}


def _hex_valido(valor):
    import re

    return bool(valor) and re.fullmatch(r"#[0-9a-fA-F]{6}", valor) is not None


def es_rojo(color):
    """True si el color es rojo, granate, carmesí o rojo anaranjado. El rojo queda reservado para
    alertas, mora y vencimientos: una entidad no puede usarlo como color de su marca en el CRM."""
    import colorsys

    if not _hex_valido(color):
        return False
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    tono = h * 360
    return (tono >= 335 or tono <= 20) and s >= 0.3 and 0.12 <= l <= 0.9


def _luminancia(color):
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contraste_con_blanco(color):
    return 1.05 / (_luminancia(color) + 0.05)


def texto_sobre(color):
    """Blanco o casi negro, el que contraste más con el fondo (WCAG 2.1, contraste 4.5:1)."""
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    return "#ffffff" if (1.05 / (lum + 0.05)) >= ((lum + 0.05) / 0.05) else "#111827"


def _tema():
    """Colores del cliente (Datos de la institución) o el tema institucional de ManzCore 360."""
    from .models import Configuracion

    tema = dict(TEMA_INSTITUCIONAL)
    try:
        for clave in tema:
            reg = db.session.get(Configuracion, clave)
            if reg and _hex_valido(reg.valor) and not es_rojo(reg.valor):
                tema[clave] = reg.valor
    except Exception:  # base aún sin la tabla
        db.session.rollback()
    tema["texto_menu"] = texto_sobre(tema["color_menu"])
    tema["texto_acento"] = texto_sobre(tema["color_acento"])
    # Enlaces y cifras sobre fondo blanco: el color de la entidad solo si se lee (contraste 4.5:1);
    # si no, el otro color de la entidad o el institucional.
    tema["color_texto"] = next((c for c in (tema["color_acento"], tema["color_menu"]) if contraste_con_blanco(c) >= 4.5),
                               TEMA_INSTITUCIONAL["color_acento"])
    return tema


def _logo_entidad():
    """URL del logo de la entidad (si el administrador lo subió) o None."""
    from .models import Configuracion

    try:
        reg = db.session.get(Configuracion, "logo_archivo")
    except Exception:  # base aún sin la tabla (antes de actualizar-db)
        db.session.rollback()
        return None
    return url_for("admin.logo_entidad", v=reg.valor[:8]) if reg and reg.valor else None


def _csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def registrar_comandos(app):
    from .seed import cargar_catalogos, cargar_demo

    @app.cli.command("crear-admin")
    @click.option("--usuario", default="admin")
    @click.option("--clave", default=None, help="Si no se indica, se genera una al azar.")
    def crear_admin(usuario, clave):
        """Crea (o restablece) el usuario administrador."""
        cargar_catalogos()
        clave = clave or secrets.token_urlsafe(9)
        u = User.query.filter_by(usuario=usuario).first() or User(usuario=usuario, nombre="Administrador")
        u.rol, u.activo, u.debe_cambiar_clave = "admin", True, True
        u.set_password(clave)
        db.session.add(u)
        db.session.commit()
        click.echo(f"Administrador listo. Usuario: {usuario}  Clave: {clave}")

    @app.cli.command("clave-creador")
    def clave_creador():
        """Genera el hash de la clave de la consola del creador (la clave no se guarda en ningún lado)."""
        from werkzeug.security import generate_password_hash

        clave = click.prompt("Clave del creador (mínimo 12 caracteres)", hide_input=True, confirmation_prompt=True)
        if len(clave) < 12:
            raise click.ClickException("La clave debe tener al menos 12 caracteres.")
        click.echo("Agregue esta línea al archivo .env del servidor (o como variable de entorno):")
        click.echo(f"CRM_CREADOR_CLAVE_HASH={generate_password_hash(clave)}")

    @app.cli.command("respaldar")
    def respaldar_cmd():
        """Respalda ahora la base de datos y los documentos (también se hace solo cada día)."""
        from .respaldos import respaldar

        click.echo(f"Respaldo guardado en {respaldar(app)}")

    @app.cli.command("enviar-notificaciones")
    def enviar_notificaciones():
        """Envía hoy los recordatorios de pago y avisos de mora temprana a los socios."""
        from .notificaciones import enviar_automaticas

        click.echo(enviar_automaticas())

    @app.cli.command("gestion-automatica")
    def gestion_automatica_cmd():
        """Planifica (a la hora límite) y envía las gestiones automáticas que ya tocan. El servidor lo hace
        solo cada minuto; sirve para el Programador de tareas de Windows si el CRM corre sin su programador."""
        from .gestion_automatica import ciclo

        click.echo(dict(ciclo()))

    @app.cli.command("avisos-alivios")
    def avisos_alivios():
        """Envía hoy los avisos de alivios financieros (también salen solos con la agenda diaria)."""
        from .alivios import enviar_avisos

        click.echo(enviar_avisos())

    @app.cli.command("demo")
    def demo():
        """Carga usuarios y cartera de ejemplo para probar el sistema."""
        from .seed_escenarios import cargar_escenarios_demo

        cargar_catalogos()
        click.echo(cargar_demo())
        click.echo(f"Socios con los escenarios de Mi lista de hoy: {cargar_escenarios_demo()}")

    @app.cli.command("preparar-nube")
    def preparar_nube():
        """Versión de prueba en la nube: crea el administrador y los datos ficticios la primera vez.

        Lee las claves de variables de entorno (nunca del código): CRM_ADMIN_CLAVE para el usuario
        admin y CRM_DEMO_CLAVE para los usuarios de ejemplo. Si ya existen, no los toca."""
        cargar_catalogos()
        if not User.query.filter_by(usuario="admin").first():
            clave = os.environ.get("CRM_ADMIN_CLAVE")
            if not clave:
                raise click.ClickException("Defina CRM_ADMIN_CLAVE con la clave temporal del administrador.")
            u = User(usuario="admin", nombre="Administrador", rol="admin", activo=True, debe_cambiar_clave=True)
            u.set_password(clave)
            db.session.add(u)
            db.session.commit()
            click.echo("Administrador creado (usuario admin, clave temporal de CRM_ADMIN_CLAVE).")
        if not User.query.filter_by(usuario="lider1").first():
            click.echo(cargar_demo())
            clave_demo = os.environ.get("CRM_DEMO_CLAVE")
            if clave_demo:  # en internet, los usuarios de ejemplo no quedan con la clave conocida demo12345
                for u in User.query.filter(User.usuario != "admin").all():
                    u.set_password(clave_demo)
                db.session.commit()
        if User.query.filter_by(usuario="lider1").first():  # datos ficticios: gastos judiciales de ejemplo
            from .seed import cargar_gastos_demo, cargar_gracia_demo

            n = cargar_gastos_demo()
            if n:
                click.echo(f"Gastos judiciales de ejemplo: {n}")
            n = cargar_gracia_demo()
            if n:
                click.echo(f"Créditos en meses de gracia de ejemplo: {n}")
            from .seed_escenarios import cargar_escenarios_demo

            n = cargar_escenarios_demo()
            if n:
                click.echo(f"Socios con los escenarios de Mi lista de hoy: {n}")
        from .models import Configuracion

        if not db.session.get(Configuracion, "notif_simulacion"):
            # En la prueba con datos ficticios nada sale a teléfonos o correos reales: todo se simula.
            db.session.add(Configuracion(clave="notif_simulacion", valor="1"))
            db.session.commit()
        # Datos ficticios: la entidad de prueba solo tiene consumo y microcrédito (pedido de José, 24-12-2026).
        from .models import Operacion
        n = Operacion.query.filter(Operacion.producto == "Vivienda", Operacion.numero.like("OP-%")) \
            .update({Operacion.producto: "Consumo"}, synchronize_session=False)
        db.session.commit()
        if n:
            click.echo(f"Datos ficticios: {n} créditos de vivienda pasan a consumo.")
        click.echo("Versión de prueba lista.")

    @app.cli.command("enviar-alertas")
    @click.option("--forzar", is_flag=True, help="Reenvía aunque ya se haya enviado hoy.")
    def enviar_alertas(forzar):
        """Envía por correo la agenda de cobranza del día (útil para programarlo en el servidor)."""
        from .correo import enviar_agenda_diaria

        click.echo(enviar_agenda_diaria(forzar=forzar))

    @app.cli.command("integracion")
    def integracion_cmd():
        """Procesa ya la carpeta de intercambio con el core y envía los eventos pendientes por webhook.
        Sirve para programarlo en el Programador de tareas de Windows o en cron."""
        from .intercambio import ciclo_integracion

        click.echo(json.dumps(ciclo_integracion(forzar=True), ensure_ascii=False, indent=2, default=str))

    @app.cli.command("leer-documentos")
    @click.option("--todos", is_flag=True, help="Vuelve a leer también los que ya tienen texto.")
    def leer_documentos_cmd(todos):
        """Saca el texto de los documentos ya cargados (Word, PDF y, con Tesseract, fotos y escaneos)."""
        from .lector import extraer_texto, ocr_disponible
        from .models import Documento
        from .utils import ahora

        q = Documento.query if todos else Documento.query.filter(Documento.texto_leido.is_(None))
        n = con_texto = 0
        for doc in q.yield_per(50):
            ruta = os.path.join(app.config["UPLOAD_FOLDER"], str(doc.socio_id), doc.archivo or "")
            if not os.path.exists(ruta):
                continue
            doc.texto, doc.texto_metodo = extraer_texto(ruta, doc.extension)
            doc.texto_leido = ahora()
            n += 1
            con_texto += bool(doc.texto)
            if n % 50 == 0:
                db.session.commit()
        db.session.commit()
        click.echo(f"Documentos leídos: {n} · con texto: {con_texto} · OCR {'activo' if ocr_disponible() else 'no instalado'}")

    @app.cli.command("actualizar-db")
    def actualizar_db():
        """Agrega a la base las tablas y columnas nuevas definidas en models.py (no borra datos)."""
        from sqlalchemy import inspect, text

        db.create_all()
        insp = inspect(db.engine)
        agregadas = []
        for tabla in db.metadata.sorted_tables:
            existentes = {c["name"]: c["type"] for c in insp.get_columns(tabla.name)}
            for col in tabla.columns:
                largo, antes = getattr(col.type, "length", None), getattr(existentes.get(col.name), "length", None)
                if db.engine.dialect.name == "postgresql" and largo and antes and largo > antes:
                    with db.engine.begin() as con:  # textos que ahora admiten más letras (PostgreSQL sí limita el largo)
                        con.execute(text(f'ALTER TABLE {tabla.name} ALTER COLUMN "{col.name}" TYPE VARCHAR({largo})'))
                    agregadas.append(f"{tabla.name}.{col.name} (más larga)")
                if col.name not in existentes:
                    tipo = col.type.compile(db.engine.dialect)
                    with db.engine.begin() as con:
                        con.execute(text(f'ALTER TABLE {tabla.name} ADD COLUMN "{col.name}" {tipo}'))
                    agregadas.append(f"{tabla.name}.{col.name}")
        with db.engine.begin() as con:  # valores por defecto para registros antiguos
            con.execute(text("UPDATE cargas SET modo = 'completa' WHERE modo IS NULL"))
            con.execute(text("UPDATE usuarios SET rol = 'lider' WHERE rol = 'supervisor'"))  # rol renombrado
            con.execute(text("UPDATE plazos SET resultado = 'cumplido' WHERE cumplido = :si AND resultado IS NULL"),
                        {"si": True})
            # Reclamos de la versión anterior: su regla y su estado según la calificación que tenían
            con.execute(text("UPDATE reclamos SET regla = 'suspendida' WHERE regla IS NULL AND solo_administracion = :si "
                             "AND calificacion <> 'infundado'"), {"si": True})
            con.execute(text("UPDATE reclamos SET regla = 'segun_establecido' WHERE regla IS NULL AND calificacion = 'fundado'"))
            con.execute(text("UPDATE reclamos SET regla = 'precaucion' WHERE regla IS NULL"))
            con.execute(text("UPDATE reclamos SET estado = 'improcedente' WHERE (estado IS NULL OR estado = 'cerrado') AND cerrado = :si"), {"si": True})
            con.execute(text("UPDATE reclamos SET estado = 'en_tramite' WHERE estado IS NULL"))
        from .models import GastoJudicial, clasificar_gasto

        for g in GastoJudicial.query.filter(GastoJudicial.tipo.is_(None)):  # tipo de los gastos antiguos
            g.tipo = clasificar_gasto(g.concepto)
        db.session.commit()
        cargar_catalogos()
        click.echo("Columnas agregadas: " + (", ".join(agregadas) if agregadas else "ninguna"))
