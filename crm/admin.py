"""Administración: usuarios, catálogos, llaves de integración y bitácora."""
import secrets

import os

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_from_directory,
                   url_for)
from flask_login import current_user
from openpyxl import load_workbook
from sqlalchemy import func, or_

from . import exportar, normas
from .auth import puede_administrar_usuario, rol_requerido
from .importer import Repartidor, asignar
from .reasignaciones import causal_del_formulario, causales as causales_reasignacion
from .correo import correo_valido, es_correo_personal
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
        correo_inst = (f.get("email") or "").strip().lower()
        queda_activo = u is None or f.get("activo") == "1"
        if not login or not nombre:
            error = "Usuario y nombre son obligatorios."
        elif " " in login:
            error = "El usuario no puede tener espacios."
        elif User.query.filter(func.lower(User.usuario) == login, User.id != (u.id if u else 0)).first():
            error = f"El usuario '{login}' ya existe."
        elif correo_inst and not correo_valido(correo_inst):
            error = "El correo institucional no es válido."
        elif not correo_inst and queda_activo:
            error = ("Escriba el correo institucional del usuario: ahí recibe sus notificaciones y en su nombre salen "
                     "los avisos al socio.")
        if error:
            flash(error, "danger")
            return render_template("usuarios/form.html", u=u, roles=roles, form=f, RECIBE_CARTERA=RECIBE_CARTERA,
                           causales_reasignacion=causales_reasignacion())
        nuevo = u is None
        if nuevo:
            u = User(password_hash="")
            db.session.add(u)
        estaba_activo = u.activo if not nuevo else True
        u.usuario, u.nombre, u.rol = login, nombre, rol
        u.email = correo_inst or None
        if es_correo_personal(correo_inst):
            flash(f"{correo_inst} es un correo personal. Se recomienda uno institucional: con él salen los avisos al "
                  "socio.", "warning")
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
        if f.get("quitar_doble_factor") and current_user.rol == "admin":
            u.doble_factor, u.totp_secreto, u.totp_ultimo_paso = False, None, None
            auditar("Doble factor retirado", f"{u.usuario} (lo volverá a activar)")
        clave = (f.get("clave") or "").strip()
        clave_generada = None
        if nuevo or f.get("restablecer"):
            if not clave:
                clave = clave_generada = secrets.token_urlsafe(6)
            if len(clave) < 8 and not clave_generada:
                flash("La clave debe tener al menos 8 caracteres.", "danger")
                db.session.rollback()
                return render_template("usuarios/form.html", u=None if nuevo else u, roles=roles, form=f,
                                       RECIBE_CARTERA=RECIBE_CARTERA,
                           causales_reasignacion=causales_reasignacion())
            u.set_password(clave)
            u.debe_cambiar_clave = True
        db.session.flush()
        movidas = 0
        if estaba_activo and not u.activo and f.get("redistribuir"):
            causal, detalle, error = causal_del_formulario(f) if f.get("causal") else \
                ("Desactivación del usuario", None, None)
            if error:
                flash(error, "danger")
                db.session.rollback()
                return render_template("usuarios/form.html", u=u, roles=roles, form=f, RECIBE_CARTERA=RECIBE_CARTERA,
                                       causales_reasignacion=causales_reasignacion())
            movidas = redistribuir_cartera(u, causal, detalle)
        auditar("usuario_" + ("creado" if nuevo else "editado"), f"{u.usuario} ({u.rol_nombre})")
        db.session.commit()
        msg = f"Usuario {u.usuario} {'creado' if nuevo else 'actualizado'}."
        if clave_generada or (nuevo or f.get("restablecer")):
            msg += f" Clave temporal: {clave}  (la cambiará al ingresar)."
        if movidas:
            msg += f" Se reasignaron {movidas} operaciones."
        flash(msg, "success")
        return redirect(url_for("admin.usuarios"))
    return render_template("usuarios/form.html", u=u, roles=roles, form={}, RECIBE_CARTERA=RECIBE_CARTERA,
                           causales_reasignacion=causales_reasignacion())


def redistribuir_cartera(usuario, causal="Desactivación del usuario", detalle=None):
    """Reparte la cartera activa de un usuario que se desactiva entre los demás (con la causal elegida:
    renuncia, terminación del contrato, desactivación…)."""
    movidas = 0
    for tipo in ("judicial", "extrajudicial"):
        rep = Repartidor(tipo)
        for op in Operacion.query.filter_by(estado="activa", asignado_a_id=usuario.id, tipo_cartera=tipo):
            destino = rep.elegir(op.agencia)
            if destino and destino != usuario.id:
                asignar(op, destino, detalle if detalle and detalle != causal else
                        f"Redistribución: {usuario.nombre} desactivado", current_user, causal=causal,
                        forma="redistribucion")
                rep.sumar(destino)
                movidas += 1
    return movidas


@bp.route("/usuarios/importar", methods=["POST"])
@rol_requerido("admin", "jefe_agencia")
def importar_usuarios():
    """Crea usuarios en lote desde Excel (columnas: usuario, nombre, rol, agencia, correo institucional, telefono, clave)."""
    archivo = request.files.get("archivo")
    if not archivo or not archivo.filename.lower().endswith(".xlsx"):
        flash("Seleccione un archivo .xlsx.", "danger")
        return redirect(url_for("admin.usuarios"))
    ws = load_workbook(archivo, read_only=True, data_only=True).worksheets[0]
    filas = list(ws.iter_rows(values_only=True))
    if not filas:
        flash("El archivo está vacío.", "danger")
        return redirect(url_for("admin.usuarios"))
    enc = ["email" if normalizar(c) in ("correo", "correo_institucional", "correo_electronico") else normalizar(c)
           for c in filas[0]]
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
        elif not correo_valido((d.get("email") or "").strip()):
            estado, clave = "falta el correo institucional o no es válido (no se creó)", ""
        else:
            u = User(usuario=login, nombre=nombre, rol=rol, email=d["email"].strip().lower(), telefono=d.get("telefono"),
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
    return exportar.excel("plantilla_usuarios", "Usuarios", ["Usuario", "Nombre", "Rol", "Agencia",
                                                             "Correo institucional",
                                                             "Telefono", "Clave"],
                          [["ana.perez", "Ana Pérez", "Oficial de crédito", "Matriz", "ana@coop.ec", "0991111111", ""],
                           ["ab.torres", "Ab. Juan Torres", "Abogado", "", "juan.torres@coop.ec", "", ""]])


# --------------------------------------------------------------------------
# Catálogos
# --------------------------------------------------------------------------
@bp.route("/catalogos", methods=["GET", "POST"])
@rol_requerido("admin")
def catalogos():
    from .models import RAMAS_GESTION
    from .registro import arbol_gestion

    if request.method == "POST":
        accion = request.form.get("accion")
        if accion == "agregar":
            grupo, valor = request.form.get("grupo"), " ".join((request.form.get("valor") or "").split())[:120]
            if grupo in GRUPOS_CATALOGO and valor:
                orden = (db.session.query(func.max(Catalogo.orden)).filter_by(grupo=grupo).scalar() or 0) + 1
                extra = {"creado_por_id": current_user.id}
                cat = request.form.get("categoria")
                if grupo == "estado_procesal":
                    extra.update(categoria=cat if cat in CATEGORIAS_ETAPA else "comun",
                                 nota=(request.form.get("nota") or "").strip()[:200] or None)
                elif grupo == "gestion_prejudicial":
                    extra["categoria"] = cat if cat in RAMAS_GESTION else "contacto"
                elif grupo == "resultado":
                    tipos = {c.valor for c in Catalogo.query.filter_by(grupo="gestion_prejudicial")}
                    extra["categoria"] = cat if (cat in RAMAS_GESTION or cat in tipos) else "contacto"
                ya = Catalogo.query.filter(Catalogo.grupo == grupo, func.lower(Catalogo.valor) == valor.lower(),
                                           Catalogo.categoria == extra.get("categoria")).first()
                if ya:
                    ya.activo = True
                    flash(f"'{valor}' ya existía; quedó activo.", "info")
                else:
                    db.session.add(Catalogo(grupo=grupo, valor=valor, orden=orden, **extra))
                    flash(f"'{valor}' agregado.", "success")
        elif accion == "alternar":
            c = db.get_or_404(Catalogo, request.form.get("id", type=int))
            if c.fijo:
                flash(f"'{c.valor}' es una opción establecida (COGEP o de fábrica): no se puede cambiar ni desactivar.", "danger")
                return redirect(url_for("admin.catalogos", _anchor=request.form.get("grupo", "")))
            c.activo = not c.activo
        auditar("catalogo", f"{accion} {request.form.get('valor') or request.form.get('id')}")
        db.session.commit()
        return redirect(url_for("admin.catalogos", _anchor=request.form.get("grupo", "")))
    datos = {g: Catalogo.query.filter_by(grupo=g).order_by(Catalogo.orden).all() for g in GRUPOS_CATALOGO}
    return render_template("admin/catalogos.html", datos=datos, grupos=GRUPOS_CATALOGO,
                           CATEGORIAS_ETAPA=CATEGORIAS_ETAPA, arbol=arbol_gestion(solo_activos=False),
                           RAMAS_GESTION=RAMAS_GESTION)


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
    from .conectores import perfiles as perfiles_core
    from .intercambio import CODIFICACIONES, TIPOS_EVENTO, carpeta_base, ciclo_integracion, conf, guardar_conf
    from .models import EventoIntegracion

    if request.method == "POST" and request.form.get("accion") == "intercambio":
        f = request.form
        guardar_conf("intercambio_activo", "1" if f.get("activo") else "0")
        guardar_conf("intercambio_carpeta", (f.get("carpeta") or "").strip())
        guardar_conf("intercambio_minutos", str(max(f.get("minutos", 5, type=int) or 5, 1)))
        guardar_conf("intercambio_perfil", f.get("perfil") or "")
        guardar_conf("intercambio_codificacion", f.get("codificacion") if f.get("codificacion") in CODIFICACIONES
                     else "utf-8-sig")
        guardar_conf("intercambio_separador", f.get("separador") if f.get("separador") in (";", ",", "|") else ";")
        url = (f.get("webhook_url") or "").strip()
        if url and not url.lower().startswith(("https://", "http://")):
            flash("La dirección del webhook debe empezar con https://", "danger")
        else:
            guardar_conf("webhook_url", url)
            if f.get("webhook_secreto_nuevo"):
                guardar_conf("webhook_secreto", secrets.token_hex(24))
            guardar_conf("webhook_eventos", ",".join(t for t in TIPOS_EVENTO if f.get("ev_" + t)))
            auditar("integracion_configurada", f"carpeta {'activa' if f.get('activo') else 'inactiva'}, "
                                               f"webhook {'sí' if url else 'no'}")
            flash("Configuración de integración guardada.", "success")
        db.session.commit()
    elif request.method == "POST" and request.form.get("accion") == "procesar_ahora":
        try:
            r = ciclo_integracion(forzar=True)
            flash(f"Archivos procesados: {len(r.get('entrada', []))}. Archivos generados: "
                  f"{', '.join(r.get('salida', [])) or 'ninguno'}. Eventos enviados: {r['webhooks']['enviados']}"
                  + (f" (error: {r['webhooks']['error']})" if r['webhooks']['error'] else ""), "info")
        except OSError as exc:
            flash(f"No se pudo usar la carpeta de intercambio: {exc}", "danger")
    try:
        carpeta = carpeta_base()
    except OSError:
        carpeta = conf("intercambio_carpeta")
    pendientes = EventoIntegracion.query.filter(EventoIntegracion.enviado.is_(None)).count()
    ultimo_error = EventoIntegracion.query.filter(EventoIntegracion.enviado.is_(None),
                                                  EventoIntegracion.ultimo_error.isnot(None)).first()
    return render_template("admin/integracion.html", llaves=ApiKey.query.order_by(ApiKey.creado.desc()).all(),
                           token_nuevo=token_nuevo, perfiles=sorted(perfiles_core()), carpeta=carpeta,
                           conf=conf, CODIFICACIONES=CODIFICACIONES, TIPOS_EVENTO=TIPOS_EVENTO,
                           eventos_pendientes=pendientes, ultimo_error=ultimo_error)


@bp.route("/integracion/perfiles", methods=["GET", "POST"])
@rol_requerido("admin")
def perfiles():
    """Perfiles del core: cómo se llaman las columnas del reporte de cada core (o sus posiciones en
    ancho fijo), formato de fecha y montos sin punto decimal. Se arma subiendo un archivo de ejemplo."""
    from .conectores import (CAMPOS_CRM, FORMATOS_FECHA, FormatoError, columnas_detectadas, guardar_perfiles,
                             perfiles as leer_perfiles)
    from .intercambio import CODIFICACIONES

    todos = leer_perfiles()
    columnas, borrador = None, {}
    f = request.form
    if request.method == "POST":
        accion = f.get("accion")
        borrador = {"nombre": (f.get("nombre") or "").strip()[:60], "formato": f.get("formato") or "",
                    "separador": f.get("separador") or "", "codificacion": f.get("codificacion") or "",
                    "formato_fecha": f.get("formato_fecha") or "", "saltar_lineas": f.get("saltar_lineas", 0, type=int),
                    "decimales_implicitos": f.get("decimales_implicitos", 0, type=int)}
        if borrador["formato"] == "ancho_fijo":
            posiciones, errores = [], []
            for n, linea in enumerate((f.get("posiciones") or "").splitlines(), start=1):
                partes = [p.strip() for p in linea.replace(";", ",").split(",") if p.strip()]
                if not partes:
                    continue
                if len(partes) != 3 or partes[0] not in CAMPOS_CRM or not partes[1].isdigit() or not partes[2].isdigit():
                    errores.append(f"línea {n}")
                    continue
                posiciones.append({"campo": partes[0], "desde": int(partes[1]), "largo": int(partes[2])})
            borrador["posiciones"] = posiciones
            borrador["posiciones_txt"] = f.get("posiciones") or ""
            if errores:
                flash("Revise las posiciones (campo, desde, largo): " + ", ".join(errores), "danger")
                accion = ""
        if accion == "eliminar":
            todos.pop(f.get("perfil"), None)
            guardar_perfiles(todos)
            auditar("perfil_core_eliminado", f.get("perfil"))
            db.session.commit()
            flash("Perfil eliminado.", "success")
            return redirect(url_for("admin.perfiles"))
        if accion == "analizar":
            archivo = request.files.get("muestra")
            if not archivo or not archivo.filename:
                flash("Suba un archivo de ejemplo del core.", "danger")
            else:
                try:
                    columnas = columnas_detectadas(archivo, archivo.filename, borrador)
                except (FormatoError, ValueError, UnicodeError) as exc:
                    flash(f"No se pudo leer el ejemplo: {exc}", "danger")
        elif accion == "editar":
            borrador = dict(todos.get(f.get("perfil"), {}), nombre=f.get("perfil"))
            borrador["posiciones_txt"] = "\n".join(f"{p['campo']},{p['desde']},{p['largo']}"
                                                   for p in borrador.get("posiciones", []))
            columnas = [{"columna": k, "sugerido": v, "ejemplos": []} for k, v in borrador.get("columnas", {}).items()]
        elif accion == "guardar":
            if not borrador["nombre"]:
                flash("Escriba el nombre del perfil (por ejemplo, el nombre del core).", "danger")
            else:
                mapa = {}
                for i in range(f.get("total_columnas", 0, type=int)):
                    origen, destino = f.get(f"col_{i}"), f.get(f"campo_{i}")
                    if origen and destino in CAMPOS_CRM:
                        mapa[origen] = destino
                borrador.pop("posiciones_txt", None)
                if borrador["formato"] != "ancho_fijo":
                    borrador["columnas"] = mapa
                faltan = {"cedula", "nombre", "numero_operacion"} - set(
                    [p["campo"] for p in borrador.get("posiciones", [])] if borrador["formato"] == "ancho_fijo"
                    else mapa.values())
                if faltan and not f.get("solo_pagos"):
                    flash("Atención: el perfil no indica " + ", ".join(sorted(faltan)) +
                          ". Se intentará reconocerlas por su nombre habitual al cargar.", "warning")
                nombre = borrador.pop("nombre")
                todos[nombre] = borrador
                guardar_perfiles(todos)
                auditar("perfil_core_guardado", nombre)
                db.session.commit()
                flash(f"Perfil «{nombre}» guardado. Ya puede elegirlo en Cargar cartera.", "success")
                return redirect(url_for("admin.perfiles"))
    return render_template("admin/perfiles.html", perfiles=todos, columnas=columnas, borrador=borrador,
                           CAMPOS_CRM=CAMPOS_CRM, FORMATOS_FECHA=FORMATOS_FECHA, CODIFICACIONES=CODIFICACIONES)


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
            reg = enviar(current_user.email, "Prueba de correo de ManzCore 360",
                         "<p>Si recibe este mensaje, las alertas por correo funcionan. El remitente es como lo "
                         "verán los socios.</p>", "prueba", usuario=current_user, remitente=current_user)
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
    consulta = EnvioCorreo.query.filter(EnvioCorreo.tipo != "corrida").order_by(EnvioCorreo.fecha.desc())
    if request.args.get("exportar"):
        return exportar.excel("historial_correos", "Correos", ["Fecha", "En nombre de", "Para", "Asunto", "Tipo",
                                                               "Estado", "Detalle", "Socio"], [
            [e.fecha, e.remitente, e.destinatario, e.asunto, e.tipo, e.estado, e.detalle, e.socio.nombre if e.socio else ""]
            for e in consulta.limit(100000)])
    pagina = consulta.paginate(per_page=100, error_out=False)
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
        from . import TEMA_INSTITUCIONAL, _hex_valido, es_rojo

        for clave in TEMA_INSTITUCIONAL:
            valor = (request.form.get(clave) or "").strip()
            reg = db.session.get(Configuracion, clave) or Configuracion(clave=clave)
            if es_rojo(valor) and not request.form.get("tema_institucional"):
                flash(f"El color {valor} es rojo y no se guardó: el rojo está reservado para alertas, mora y "
                      "vencimientos. Elija otro color de la marca (azul, verde, gris, dorado…).", "warning")
                db.session.add(reg)
                continue
            reg.valor = None if request.form.get("tema_institucional") or not _hex_valido(valor) else valor
            db.session.add(reg)
        for clave, _, _ in CAMPOS_INSTITUCION:
            valor = (request.form.get(clave) or "").strip()
            reg = db.session.get(Configuracion, clave) or Configuracion(clave=clave)
            reg.valor = valor or None
            db.session.add(reg)
        auditar("Datos de la institución", "Actualizados")
        db.session.commit()
        flash("Datos de la institución guardados. Se usarán en los documentos que se generen desde ahora.", "success")
        return redirect(url_for("admin.institucion"))
    return render_template("admin/institucion.html", campos=CAMPOS_INSTITUCION, valores=Configuracion.valores(),
                           norma_sbu=normas.vigente("sbu"))


@bp.route("/logo")
def logo_entidad():
    """Logo de la entidad (público: se muestra en la pantalla de ingreso)."""
    from .models import Configuracion

    reg = db.session.get(Configuracion, "logo_archivo")
    if not reg or not reg.valor:
        abort(404)
    return send_from_directory(os.path.join(current_app.config["UPLOAD_FOLDER"], "_logo"), reg.valor, max_age=86400)


@bp.route("/corte-diario", methods=["POST"])
@rol_requerido("admin")
def corte_diario():
    """Configura la carga automática del corte diario de cartera desde una carpeta compartida."""
    from .corte_diario import revisar_corte
    from .intercambio import guardar_conf

    f = request.form
    if f.get("accion") == "revisar":
        try:
            r = revisar_corte(forzar=True, esperar=0)
        except OSError as exc:
            r = f"No se pudo leer la carpeta: {exc}"
        flash(r or "No hay un corte nuevo: el más reciente ya está cargado.", "info")
        return redirect(url_for("main.cargas") + "#corte")
    tipo = f.get("tipo") if f.get("tipo") in ("extrajudicial", "judicial") else "extrajudicial"
    guardar_conf("corte_activo", "1" if f.get("activo") else "0")
    guardar_conf("corte_carpeta", (f.get("carpeta") or "").strip())
    guardar_conf("corte_tipo", tipo)
    guardar_conf("corte_perfil", f.get("perfil") or "")
    auditar("corte_diario_configurado", f"{'activo' if f.get('activo') else 'inactivo'}: {f.get('carpeta')}")
    db.session.commit()
    flash("Carga automática del corte diario guardada.", "success")
    return redirect(url_for("main.cargas") + "#corte")
