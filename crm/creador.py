"""Consola privada del creador del CRM.

Solo el creador ve cuántas entidades usan el CRM en este servidor, sus direcciones y sus
administradores, y crea el administrador de cada entidad. Los administradores de las entidades no
tienen esta opción: administran únicamente su propia entidad y no saben que existen otras.

Se activa solo si se define la variable CRM_CREADOR_CLAVE_HASH (el hash de la clave del creador, nunca
la clave). Para obtenerlo:   flask --app app clave-creador
Sin esa variable la consola no existe (responde «no encontrado»).

Opcional:
    CRM_CREADOR_RUTA     ruta de la consola (por defecto /creador; conviene una difícil de adivinar)
    CRM_CREADOR_DOMINIO  si se define, la consola solo responde en ese dominio

La consola no muestra la cartera ni los datos de los socios de ninguna entidad: solo los datos que
necesita para administrarlas (nombre, dirección, usuarios y administradores).
"""
import hashlib
import hmac
import os
import secrets
import time

from flask import Flask, abort, redirect, render_template_string, request, session, url_for
from werkzeug.security import check_password_hash

INTENTOS_MAXIMOS = 5
BLOQUEO_SEGUNDOS = 15 * 60


def registrar_comando(app):
    import click

    @app.cli.command("clave-creador")
    def clave_creador():
        """Genera el hash de la clave de la consola del creador (la clave no se guarda en ningún lado)."""
        from werkzeug.security import generate_password_hash

        clave = click.prompt("Clave del creador (mínimo 12 caracteres)", hide_input=True, confirmation_prompt=True)
        if len(clave) < 12:
            raise click.ClickException("La clave debe tener al menos 12 caracteres.")
        click.echo("Agregue esta línea al archivo .env del servidor (o como variable de entorno):")
        click.echo(f"CRM_CREADOR_CLAVE_HASH={generate_password_hash(clave)}")


def crear_consola(entidades, apps, base, hash_clave=None, exposicion=False):
    hash_clave = hash_clave or os.environ.get("CRM_CREADOR_CLAVE_HASH") or getattr(base, "CREADOR_CLAVE_HASH", None)
    if not hash_clave:
        return None
    from .consola_web import CARPETA_PLANTILLAS, agregar_cambios

    consola = Flask("creador", static_folder=None, template_folder=CARPETA_PLANTILLAS)
    ruta = "/" + (os.environ.get("CRM_CREADOR_RUTA") or "creador").strip("/")
    consola.config.update(
        SECRET_KEY=hashlib.sha256(f"{base.SECRET_KEY}:consola-del-creador".encode()).hexdigest(),
        SESSION_COOKIE_NAME="crm_creador", SESSION_COOKIE_PATH=ruta + "/", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=30 * 60,
        SESSION_COOKIE_SECURE=getattr(base, "SESSION_COOKIE_SECURE", False),
        TESTING=getattr(base, "TESTING", False),
    )
    fallos = {}  # ip -> (intentos, desde)
    por_clave = {e["clave"]: e for e in entidades}

    def ip():
        # Detrás de proxy, ProxyFix (CRM_DETRAS_DE_PROXY=1) ya pone aquí la IP real; no se lee la
        # cabecera directamente para que nadie la falsifique y evite el bloqueo.
        return request.remote_addr or ""

    def bloqueado():
        n, desde = fallos.get(ip(), (0, 0))
        if n >= INTENTOS_MAXIMOS and time.time() - desde < BLOQUEO_SEGUNDOS:
            return True
        if time.time() - desde >= BLOQUEO_SEGUNDOS:
            fallos.pop(ip(), None)
        return False

    @consola.before_request
    def proteger():
        session.permanent = True
        if request.method == "POST" and request.endpoint != "ingresar":
            if not hmac.compare_digest(request.form.get("_csrf", ""), session.get("_csrf", "-")):
                abort(400)
        if request.endpoint not in ("ingresar",) and not session.get("creador"):
            return redirect(url_for("ingresar"))

    @consola.after_request
    def cabeceras(resp):
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def csrf():
        session.setdefault("_csrf", secrets.token_urlsafe(32))
        return session["_csrf"]

    @consola.route("/ingresar", methods=["GET", "POST"])
    def ingresar():
        error = None
        if request.method == "POST":
            if bloqueado():
                error = "Demasiados intentos. Espere 15 minutos."
            elif check_password_hash(hash_clave, request.form.get("clave", "")):
                fallos.pop(ip(), None)
                session.clear()
                session["creador"] = True
                return redirect(url_for("inicio"))
            else:
                n, desde = fallos.get(ip(), (0, time.time()))
                fallos[ip()] = (n + 1, desde)
                error = "Clave incorrecta."
        return render_template_string(PLANTILLA, vista="ingreso", error=error)

    @consola.route("/salir", methods=["POST"])
    def salir():
        session.clear()
        return redirect(url_for("ingresar"))

    def resumen(clave):
        from .models import Operacion, User

        e, app = por_clave[clave], apps[clave]
        with app.app_context():
            admins = [dict(id=u.id, usuario=u.usuario, nombre=u.nombre, activo=u.activo,
                           ultimo=u.ultimo_ingreso.strftime("%d/%m/%Y %H:%M") if u.ultimo_ingreso else "nunca")
                      for u in User.query.filter_by(rol="admin").order_by(User.usuario)]
            from .entidades import TIPOS_ENTIDAD

            return dict(clave=clave, nombre=e["nombre"], tipo=TIPOS_ENTIDAD.get(e.get("tipo"), ""), admins=admins,
                        usuarios=User.query.filter_by(activo=True).count(),
                        operaciones=Operacion.query.filter_by(estado="activa").count(),
                        direccion=(f"https://{e['dominios'][0]}/" if e["dominios"] else f"/{clave}/"))

    @consola.route("/")
    def inicio():
        return render_template_string(PLANTILLA, vista="inicio", entidades=[resumen(c) for c in apps],
                                      csrf=csrf(), nueva=session.pop("nueva", None))

    @consola.route("/entidad/<clave>/administrador", methods=["POST"])
    def crear_admin(clave):
        from .models import Auditoria, User, db
        from .seed import cargar_catalogos

        if clave not in apps:
            abort(404)
        usuario = (request.form.get("usuario") or "").strip().lower()
        nombre = (request.form.get("nombre") or "").strip() or "Administrador"
        reset_id = request.form.get("restablecer", type=int)
        clave_temporal = secrets.token_urlsafe(9)
        with apps[clave].app_context():
            cargar_catalogos()
            if reset_id:
                u = db.get_or_404(User, reset_id)
                if u.rol != "admin":
                    abort(400)
                accion = "Clave de administrador restablecida desde la consola del creador"
            else:
                if not usuario or len(usuario) > 60 or " " in usuario:
                    session["nueva"] = {"error": "Escriba un usuario sin espacios."}
                    return redirect(url_for("inicio"))
                if User.query.filter_by(usuario=usuario).first():
                    session["nueva"] = {"error": f"El usuario «{usuario}» ya existe en esa entidad."}
                    return redirect(url_for("inicio"))
                u = User(usuario=usuario, nombre=nombre, email=(request.form.get("email") or "").strip() or None,
                         rol="admin", recibe_cartera="ninguna")
                db.session.add(u)
                accion = "Administrador creado desde la consola del creador"
            u.activo, u.debe_cambiar_clave = True, True
            u.set_password(clave_temporal)
            db.session.flush()
            db.session.add(Auditoria(usuario_id=u.id, accion=accion, detalle=u.usuario))
            db.session.commit()
            usuario = u.usuario
        session["nueva"] = {"entidad": por_clave[clave]["nombre"], "usuario": usuario, "clave": clave_temporal}
        return redirect(url_for("inicio"))

    agregar_cambios(consola, entidades, csrf, exposicion)
    return consola


PLANTILLA = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>Consola del creador</title><link href="/static/vendor/bootstrap.min.css" rel="stylesheet">
<link href="/static/vendor/bootstrap-icons.min.css" rel="stylesheet"></head>
<body style="background:#f3f5f8">
<nav class="navbar" style="background:#1b2a41;border-bottom:3px solid #8a9bb0"><div class="container">
<span class="navbar-brand text-white"><img src="/static/iconos/logo-abogado.png" alt="" style="height:34px"> Consola del creador</span>
{% if vista == 'inicio' %}<form method="post" action="salir"><input type="hidden" name="_csrf" value="{{ csrf }}">
<button class="btn btn-sm btn-outline-light">Salir</button></form>{% endif %}</div></nav>
<div class="container py-4">
{% if vista == 'ingreso' %}
<div class="card mx-auto shadow-sm" style="max-width:420px"><div class="card-body p-4">
<h1 class="h5">Acceso del creador</h1>
<p class="text-muted small">Solo usted ve esta consola. Los administradores de las entidades no tienen acceso.</p>
{% if error %}<div class="alert alert-danger py-2">{{ error }}</div>{% endif %}
<form method="post"><input type="password" name="clave" class="form-control mb-3" placeholder="Clave del creador" required autofocus autocomplete="current-password">
<button class="btn btn-primary w-100">Ingresar</button></form></div></div>
{% else %}
<p><a class="btn btn-primary" href="cambios"><i class="bi bi-toggles"></i> Cambios por entidad</a></p>
<h1 class="h4 mb-1">Entidades que usan el CRM en este servidor: {{ entidades|length }}</h1>
<p class="text-muted">Cada entidad tiene su propia base, sus usuarios y sus documentos, y no sabe que existen las demás.
Aquí no se muestra la cartera de ninguna: solo lo necesario para administrarlas.</p>
{% if nueva and nueva.error %}<div class="alert alert-danger">{{ nueva.error }}</div>
{% elif nueva %}<div class="alert alert-success"><strong>{{ nueva.entidad }}</strong>: usuario <code>{{ nueva.usuario }}</code>,
clave temporal <code>{{ nueva.clave }}</code>. Entréguela por un medio seguro; se pedirá cambiarla en el primer ingreso. No se volverá a mostrar.</div>{% endif %}
{% for e in entidades %}
<div class="card mb-3 shadow-sm"><div class="card-header d-flex flex-wrap justify-content-between gap-2">
<strong><i class="bi bi-building"></i> {{ e.nombre }}</strong>{% if e.tipo %} <span class="badge text-bg-light border">{{ e.tipo }}</span>{% endif %}
<span class="small">Dirección: <a href="{{ e.direccion }}" target="_blank" rel="noopener">{{ e.direccion }}</a> · {{ e.usuarios }} usuarios activos · {{ e.operaciones }} operaciones activas</span></div>
<div class="card-body"><div class="row g-3"><div class="col-lg-6"><h2 class="h6">Administradores</h2>
<ul class="list-group">{% for a in e.admins %}<li class="list-group-item d-flex justify-content-between align-items-center">
<span><code>{{ a.usuario }}</code> · {{ a.nombre }}{% if not a.activo %} <span class="badge text-bg-secondary">inactivo</span>{% endif %}<br><small class="text-muted">Último ingreso: {{ a.ultimo }}</small></span>
<form method="post" action="entidad/{{ e.clave }}/administrador"><input type="hidden" name="_csrf" value="{{ csrf }}">
<input type="hidden" name="restablecer" value="{{ a.id }}"><button class="btn btn-sm btn-outline-secondary">Nueva clave temporal</button></form></li>
{% else %}<li class="list-group-item text-muted">Aún no tiene administrador.</li>{% endfor %}</ul></div>
<div class="col-lg-6"><h2 class="h6">Crear administrador de esta entidad</h2>
<form method="post" action="entidad/{{ e.clave }}/administrador" class="row g-2"><input type="hidden" name="_csrf" value="{{ csrf }}">
<div class="col-sm-6"><input name="usuario" class="form-control" placeholder="Usuario" required></div>
<div class="col-sm-6"><input name="nombre" class="form-control" placeholder="Nombre completo"></div>
<div class="col-sm-8"><input name="email" type="email" class="form-control" placeholder="Correo institucional" required></div>
<div class="col-sm-4"><button class="btn btn-primary w-100">Crear</button></div></form>
<p class="small text-muted mt-2 mb-0">El administrador maneja solo su entidad: usuarios, cartera, modelos y configuración. No ve esta consola ni las otras entidades.</p></div></div></div></div>
{% endfor %}
{% endif %}</div></body></html>"""
