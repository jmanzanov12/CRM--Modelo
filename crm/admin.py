"""Administración: usuarios, catálogos, llaves de integración y bitácora."""
import secrets

import os

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_from_directory,
                   url_for)
from flask_login import current_user
from openpyxl import load_workbook
from sqlalchemy import func, or_

from . import exportar
from .auth import puede_administrar_usuario, rol_requerido
from .importer import Repartidor, asignar
from .models import (CARTERA_POR_DEFECTO, CATEGORIAS_ETAPA, GRUPOS_CATALOGO, RECIBE_CARTERA, ROLES, ApiKey, Auditoria, Catalogo,
                     Operacion, User, db)
from .utils import a_decimal, auditar, limpiar_texto, normalizar

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _roles_permitidos():
    if current_user.rol == "admin":
        return ROLES
    if current_user.rol == "jefe_agencia":
        return {"oficial": ROLES["oficial"]}
    return {}


# --------------------------------------------------------------------------
# Usuarios
# --------------------------------------------------------------------------
@bp.route("/usuarios")
@rol_requerido("admin", "jefe_agencia")
def usuarios():
    q = User.query
    if current_user.rol == "jefe_agencia":
        q = q.filter(User.rol == "oficial", func.lower(User.agencia) == (current_user.agencia or "").lower())
    if request.args.get("rol"):
        q = q.filter(User.rol == request.args["rol"])
    if request.args.get("q"):
        patron = f"%{request.args['q']}%"
        q = q.filter(or_(User.nombre.ilike(patron), User.usuario.ilike(patron), User.agencia.ilike(patron)))
    if request.args.get("estado") != "todos":
        q = q.filter(User.activo.is_(request.args.get("estado") != "inactivos"))
    lista = q.order_by(User.rol, User.nombre).all()
    cartera = dict(db.session.query(Operacion.asignado_a_id, func.count(Operacion.id))
                   .filter(Operacion.estado == "activa").group_by(Operacion.asignado_a_id).all())
    conteo_roles = dict(db.session.query(User.rol, func.count(User.id)).filter(User.activo.is_(True))
                        .group_by(User.rol).all())
    return render_template("usuarios/lista.html", usuarios=lista, cartera=cartera, roles=_roles_permitidos(),
                           conteo_roles=conteo_roles)


@bp.route("/usuarios/nuevo", methods=["GET", "POST"])
@bp.route("/usuarios/<int:user_id>", methods=["GET", "POST"])
@rol_requerido("admin", "jefe_agencia")
def usuario(user_id=None):
    u = db.get_or_404(User, user_id) if user_id else None
    if u and not puede_administrar_usuario(current_user, u):
        abort(403)
    roles = _roles_permitidos()
    if request.method == "POST":
        f = request.form
        rol = f.get("rol") if f.get("rol") in roles else (u.rol if u else "oficial")
        if not puede_administrar_usuario(current_user, rol=rol):
            abort(403)
        login = (f.get("usuario") or "").strip().lower()
        nombre = (f.get("nombre") or "").strip()
        error = None
        if not login or not nombre:
            error = "Usuario y nombre son obligatorios."
        elif " " in login:
            error = "El usuario no puede tener espacios."
        elif User.query.filter(func.lower(User.usuario) == login, User.id != (u.id if u else 0)).first():
            error = f"El usuario '{login}' ya existe."
        if error:
            flash(error, "danger")
            return render_template("usuarios/form.html", u=u, roles=roles, form=f, RECIBE_CARTERA=RECIBE_CARTERA)
        nuevo = u is None
        if nuevo:
            u = User(password_hash="")
            db.session.add(u)
        estaba_activo = u.activo if not nuevo else True
        u.usuario, u.nombre, u.rol = login, nombre, rol
        u.email = (f.get("email") or "").strip() or None
        u.telefono = (f.get("telefono") or "").strip() or None
        u.agencia = (f.get("agencia") or "").strip() or None
        if current_user.rol == "jefe_agencia":
            u.agencia = current_user.agencia
        u.recibe_cartera = f.get("recibe_cartera") if f.get("recibe_cartera") in RECIBE_CARTERA else \
            CARTERA_POR_DEFECTO.get(rol, "ninguna")
        u.peso_asignacion = max(0, min(int(f.get("peso_asignacion") or 1), 10))
        u.activo = f.get("activo") == "1" if not nuevo else True
        seguimiento = f.get("seguimiento_en_linea") == "1"
        if seguimiento != bool(u.seguimiento_en_linea):
            auditar("Seguimiento en línea " + ("activado" if seguimiento else "desactivado"), login)
        u.seguimiento_en_linea = seguimiento
        if not seguimiento:
            u.jornada_desde = None
        if f.get("desbloquear") or f.get("restablecer"):
            u.intentos_fallidos, u.bloqueado_hasta = 0, None
        clave = (f.get("clave") or "").strip()
        clave_generada = None
        if nuevo or f.get("restablecer"):
            if not clave:
                clave = clave_generada = secrets.token_urlsafe(6)
            if len(clave) < 8 and not clave_generada:
                flash("La clave debe tener al menos 8 caracteres.", "danger")
                db.session.rollback()
                return render_template("usuarios/form.html", u=None if nuevo else u, roles=roles, form=f,
                                       RECIBE_CARTERA=RECIBE_CARTERA)
            u.set_password(clave)
            u.debe_cambiar_clave = True
        db.session.flush()
        movidas = 0
        if estaba_activo and not u.activo and f.get("redistribuir"):
            movidas = redistribuir_cartera(u)
        auditar("usuario_" + ("creado" if nuevo else "editado"), f"{u.usuario} ({u.rol_nombre})")
        db.session.commit()
        msg = f"Usuario {u.usuario} {'creado' if nuevo else 'actualizado'}."
        if clave_generada or (nuevo or f.get("restablecer")):
            msg += f" Clave temporal: {clave}  (la cambiará al ingresar)."
        if movidas:
            msg += f" Se reasignaron {movidas} operaciones."
        flash(msg, "success")
        return redirect(url_for("admin.usuarios"))
    return render_template("usuarios/form.html", u=u, roles=roles, form={}, RECIBE_CARTERA=RECIBE_CARTERA)


def redistribuir_cartera(usuario):
    """Reparte la cartera activa de un usuario que se desactiva entre los demás."""
    movidas = 0
    for tipo in ("judicial", "extrajudicial"):
        rep = Repartidor(tipo)
        for op in Operacion.query.filter_by(estado="activa", asignado_a_id=usuario.id, tipo_cartera=tipo):
            destino = rep.elegir(op.agencia)
            if destino and destino != usuario.id:
                asignar(op, destino, f"Redistribución: {usuario.nombre} desactivado", current_user)
                rep.sumar(destino)
                movidas += 1
    return movidas


@bp.route("/usuarios/importar", methods=["POST"])
@rol_requerido("admin", "jefe_agencia")
def importar_usuarios():
    """Crea usuarios en lote desde Excel (columnas: usuario, nombre, rol, agencia, email, telefono, clave)."""
    archivo = request.files.get("archivo")
    if not archivo or not archivo.filename.lower().endswith(".xlsx"):
        flash("Seleccione un archivo .xlsx.", "danger")
        return redirect(url_for("admin.usuarios"))
    ws = load_workbook(archivo, read_only=True, data_only=True).worksheets[0]
    filas = list(ws.iter_rows(values_only=True))
    if not filas:
        flash("El archivo está vacío.", "danger")
        return redirect(url_for("admin.usuarios"))
    enc = [normalizar(c) for c in filas[0]]
    roles_por_nombre = {normalizar(v): k for k, v in ROLES.items()} | {k: k for k in ROLES} | {"supervisor": "lider"}
    resultado = []
    for fila in filas[1:]:
        d = {enc[i]: limpiar_texto(v) for i, v in enumerate(fila) if i < len(enc)}
        login = (d.get("usuario") or "").lower().replace(" ", "")
        nombre = d.get("nombre")
        rol = roles_por_nombre.get(normalizar(d.get("rol") or ""), "oficial" if current_user.rol == "jefe_agencia" else None)
        if not login or not nombre:
            continue
        estado = "creado"
        clave = d.get("clave") or secrets.token_urlsafe(6)
        if rol is None or not puede_administrar_usuario(current_user, rol=rol):
            estado, clave = "rol no válido o no permitido", ""
        elif User.query.filter(func.lower(User.usuario) == login).first():
            estado, clave = "ya existía (no se cambió)", ""
        else:
            u = User(usuario=login, nombre=nombre, rol=rol, email=d.get("email"), telefono=d.get("telefono"),
                     agencia=current_user.agencia if current_user.rol == "jefe_agencia" else d.get("agencia"),
                     recibe_cartera=CARTERA_POR_DEFECTO.get(rol, "ninguna"))
            u.set_password(clave)
            db.session.add(u)
            db.session.flush()
        resultado.append([login, nombre, ROLES.get(rol, rol or ""), d.get("agencia"), estado, clave])
    auditar("usuarios_importados", f"{sum(1 for r in resultado if r[4] == 'creado')} creados")
    db.session.commit()
    return exportar.excel("usuarios_creados", "Usuarios",
                          ["Usuario", "Nombre", "Rol", "Agencia", "Resultado", "Clave temporal"], resultado)


@bp.route("/usuarios/plantilla")
@rol_requerido("admin", "jefe_agencia")
def plantilla_usuarios():
    return exportar.excel("plantilla_usuarios", "Usuarios", ["Usuario", "Nombre", "Rol", "Agencia", "Email",
                                                             "Telefono", "Clave"],
                          [["ana.perez", "Ana Pérez", "Oficial de crédito", "Matriz", "ana@coop.ec", "0991111111", ""],
                           ["ab.torres", "Ab. Juan Torres", "Abogado", "", "", "", ""]])


# --------------------------------------------------------------------------
# Catálogos
# --------------------------------------------------------------------------
@bp.route("/catalogos", methods=["GET", "POST"])
@rol_requerido("admin")
def catalogos():
    if request.method == "POST":
        accion = request.form.get("accion")
        if accion == "agregar":
            grupo, valor = request.form.get("grupo"), (request.form.get("valor") or "").strip()
            if grupo in GRUPOS_CATALOGO and valor:
                orden = (db.session.query(func.max(Catalogo.orden)).filter_by(grupo=grupo).scalar() or 0) + 1
                extra = {}
                if grupo == "estado_procesal":
                    cat = request.form.get("categoria")
                    extra = dict(categoria=cat if cat in CATEGORIAS_ETAPA else "comun",
                                 nota=(request.form.get("nota") or "").strip()[:200] or None,
                                 creado_por_id=current_user.id)
                db.session.add(Catalogo(grupo=grupo, valor=valor, orden=orden, **extra))
                flash(f"'{valor}' agregado.", "success")
        elif accion == "alternar":
            c = db.get_or_404(Catalogo, request.form.get("id", type=int))
            c.activo = not c.activo
        auditar("catalogo", f"{accion} {request.form.get('valor') or request.form.get('id')}")
        db.session.commit()
        return redirect(url_for("admin.catalogos", _anchor=request.form.get("grupo", "")))
    datos = {g: Catalogo.query.filter_by(grupo=g).order_by(Catalogo.orden).all() for g in GRUPOS_CATALOGO}
    return render_template("admin/catalogos.html", datos=datos, grupos=GRUPOS_CATALOGO,
                           CATEGORIAS_ETAPA=CATEGORIAS_ETAPA)


# --------------------------------------------------------------------------
# Integración (API) y bitácora
# --------------------------------------------------------------------------
@bp.route("/integracion", methods=["GET", "POST"])
@rol_requerido("admin")
def integracion():
    token_nuevo = None
    if request.method == "POST":
        if request.form.get("accion") == "crear":
            nombre = (request.form.get("nombre") or "Core financiero").strip()
            key, token_nuevo = ApiKey.generar(nombre)
            db.session.add(key)
            auditar("api_key_creada", nombre)
        elif request.form.get("accion") == "revocar":
            key = db.get_or_404(ApiKey, request.form.get("id", type=int))
            key.activo = False
            auditar("api_key_revocada", key.nombre)
            flash(f"Llave '{key.nombre}' revocada.", "success")
        db.session.commit()
    return render_template("admin/integracion.html", llaves=ApiKey.query.order_by(ApiKey.creado.desc()).all(),
                           token_nuevo=token_nuevo)


@bp.route("/bitacora")
@rol_requerido("admin", "lider")
def bitacora():
    """Bitácora de acciones y de accesos a datos personales (consultas de fichas, exportaciones, informes)."""
    q = Auditoria.query
    texto = (request.args.get("q") or "").strip()
    accion = request.args.get("accion") or ""
    if texto:
        q = q.filter(Auditoria.detalle.ilike(f"%{texto}%"))
    if accion:
        q = q.filter(Auditoria.accion == accion)
    if request.args.get("usuario_id", type=int):
        q = q.filter(Auditoria.usuario_id == request.args.get("usuario_id", type=int))
    if request.args.get("exportar"):
        filas = [[r.fecha, r.usuario.nombre if r.usuario else "Sistema / API", r.accion, r.detalle]
                 for r in q.order_by(Auditoria.fecha.desc()).limit(50000)]
        return exportar.excel("bitacora", "Bitácora", ["Fecha", "Usuario", "Acción", "Detalle"], filas)
    pagina = q.order_by(Auditoria.fecha.desc()).paginate(per_page=100, error_out=False)
    acciones = [a for (a,) in db.session.query(Auditoria.accion).distinct().order_by(Auditoria.accion) if a]
    return render_template("admin/bitacora.html", pagina=pagina, acciones=acciones, texto=texto, accion=accion,
                           usuarios=User.query.order_by(User.nombre).all())


# --------------------------------------------------------------------------
# Alertas por correo
# --------------------------------------------------------------------------
@bp.route("/correos", methods=["GET", "POST"])
@rol_requerido("admin")
def correos():
    from flask import current_app

    from .correo import correo_configurado, enviar, enviar_agenda_diaria
    from .models import EnvioCorreo

    if request.method == "POST":
        if request.form.get("accion") == "prueba":
            reg = enviar(current_user.email, "Prueba de correo del CRM de Cobranza",
                         "<p>Si recibe este mensaje, las alertas por correo funcionan.</p>", "prueba",
                         usuario=current_user)
            db.session.commit()
            mensajes = {"enviado": ("Correo de prueba enviado a " + (current_user.email or ""), "success"),
                        "sin_correo": ("Su usuario no tiene correo. Agréguelo en Usuarios.", "warning"),
                        "no_configurado": ("El correo no está configurado todavía (archivo .env).", "warning")}
            flash(*mensajes.get(reg.estado, (f"No se pudo enviar: {reg.detalle}", "danger")))
        elif request.form.get("accion") == "agenda":
            r = enviar_agenda_diaria(forzar=True)
            flash(f"Agenda enviada: {r['enviados']} correo(s) enviados, {r['errores']} con error, "
                  f"{r['sin_correo']} usuario(s) sin correo.", "success")
        return redirect(url_for("admin.correos"))
    pagina = EnvioCorreo.query.filter(EnvioCorreo.tipo != "corrida").order_by(EnvioCorreo.fecha.desc()) \
        .paginate(per_page=100, error_out=False)
    sin_correo = User.query.filter(User.activo.is_(True), or_(User.email.is_(None), User.email == ""),
                                   or_(User.recibe_cartera != "ninguna", User.rol == "admin")).order_by(User.nombre).all()
    return render_template("admin/correos.html", pagina=pagina, configurado=correo_configurado(),
                           servidor=current_app.config.get("MAIL_SERVER"), hora=current_app.config["HORA_CORREOS"],
                           dias_aviso=current_app.config["DIAS_AVISO_CUOTA"], sin_correo=sin_correo)


@bp.route("/institucion", methods=["GET", "POST"])
@rol_requerido("admin")
def institucion():
    """Datos de la cooperativa, su gerente y su procurador judicial, que se usan en actas y documentos."""
    from .documentos import CAMPOS_INSTITUCION
    from .models import Configuracion

    if request.method == "POST":
        logo = request.files.get("logo")
        if logo and logo.filename:
            ext = logo.filename.rsplit(".", 1)[-1].lower() if "." in logo.filename else ""
            if ext not in ("png", "jpg", "jpeg"):
                flash("El logo debe ser una imagen PNG o JPG.", "danger")
                return redirect(url_for("admin.institucion"))
            carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_logo")
            os.makedirs(carpeta, exist_ok=True)
            nombre = f"{secrets.token_hex(8)}.{ext}"
            logo.save(os.path.join(carpeta, nombre))
            reg = db.session.get(Configuracion, "logo_archivo") or Configuracion(clave="logo_archivo")
            reg.valor = nombre
            db.session.add(reg)
        elif request.form.get("quitar_logo"):
            reg = db.session.get(Configuracion, "logo_archivo")
            if reg:
                reg.valor = None
        for clave, _, _ in CAMPOS_INSTITUCION:
            valor = (request.form.get(clave) or "").strip()
            reg = db.session.get(Configuracion, clave) or Configuracion(clave=clave)
            reg.valor = valor or None
            db.session.add(reg)
        auditar("Datos de la institución", "Actualizados")
        db.session.commit()
        flash("Datos de la institución guardados. Se usarán en los documentos que se generen desde ahora.", "success")
        return redirect(url_for("admin.institucion"))
    return render_template("admin/institucion.html", campos=CAMPOS_INSTITUCION, valores=Configuracion.valores())


@bp.route("/logo")
def logo_entidad():
    """Logo de la entidad (público: se muestra en la pantalla de ingreso)."""
    from .models import Configuracion

    reg = db.session.get(Configuracion, "logo_archivo")
    if not reg or not reg.valor:
        abort(404)
    return send_from_directory(os.path.join(current_app.config["UPLOAD_FOLDER"], "_logo"), reg.valor, max_age=86400)
