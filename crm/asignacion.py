"""Asignar cartera sin responsable.

La administración decide cómo repartir los casos que quedaron sin responsable (por ejemplo, una carga
hecha con "dejar sin asignar"):

- Al azar y equilibrado entre los usuarios que elija (todos o algunos), con uno o más criterios de
  equilibrio (número de socios, número de casos, monto) y filtros por agencia, ciudad, producto,
  días de mora o saldo.
- Todo a un solo usuario, existente o creado en ese momento.
- Socio por socio.

Siempre se muestra una vista previa y nada cambia hasta que se confirma. Un socio que ya tiene
responsable en ese tipo de cartera recibe sus casos nuevos con el mismo responsable (nunca queda con
dos responsables sin autorización).
"""
import json
import os
import random
import re
import secrets
from collections import defaultdict
from datetime import datetime

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import func

from .auth import rol_requerido
from .correo import correo_valido, notificar_reasignacion
from .importer import asignar
from .models import CARTERA_POR_DEFECTO, ROLES, TIPOS_CARTERA, Carga, Operacion, Socio, User, db
from .utils import a_decimal, a_entero, auditar, limpiar_texto

bp = Blueprint("asignacion", __name__, url_prefix="/asignacion")

CRITERIOS = {"socios": "Número de socios/clientes", "casos": "Número de operaciones", "monto": "Monto (saldo total)"}
METODOS = {
    "azar": "Al azar y equilibrado entre los usuarios que elija",
    "uno": "Todo a un solo usuario",
    "nuevo": "Crear un usuario nuevo y asignarle todo",
    "manual": "Socio por socio",
}
LIMITE_MANUAL = 300


# --------------------------------------------------------------------------
# Casos a asignar
# --------------------------------------------------------------------------
def leer_filtros(fuente):
    tipo = fuente.get("tipo")
    if tipo not in TIPOS_CARTERA:
        tipo = None
    return {
        "tipo": tipo,
        "carga": fuente.get("carga", type=int),
        "agencias": [v for v in fuente.getlist("agencia") if v],
        "ciudades": [v for v in fuente.getlist("ciudad") if v],
        "productos": [v for v in fuente.getlist("producto") if v],
        "mora_desde": a_entero(fuente.get("mora_desde")),
        "mora_hasta": a_entero(fuente.get("mora_hasta")),
        "saldo_desde": a_decimal(fuente.get("saldo_desde")),
        "saldo_hasta": a_decimal(fuente.get("saldo_hasta")),
    }


def _base(tipo):
    return (Operacion.query.join(Socio, Operacion.socio_id == Socio.id)
            .filter(Operacion.estado == "activa", Operacion.asignado_a_id.is_(None), Operacion.tipo_cartera == tipo))


def casos_sin_asignar(f):
    q = _base(f["tipo"])
    if f["carga"]:
        q = q.filter(Operacion.ultima_carga_id == f["carga"])
    if f["agencias"]:
        q = q.filter(Operacion.agencia.in_(f["agencias"]))
    if f["ciudades"]:
        q = q.filter(Socio.ciudad.in_(f["ciudades"]))
    if f["productos"]:
        q = q.filter(Operacion.producto.in_(f["productos"]))
    if f["mora_desde"] is not None:
        q = q.filter(Operacion.dias_mora >= f["mora_desde"])
    if f["mora_hasta"] is not None:
        q = q.filter(Operacion.dias_mora <= f["mora_hasta"])
    if f["saldo_desde"] is not None:
        q = q.filter(Operacion.saldo_total >= f["saldo_desde"])
    if f["saldo_hasta"] is not None:
        q = q.filter(Operacion.saldo_total <= f["saldo_hasta"])
    return q.order_by(Socio.nombre, Operacion.id).all()


def opciones_de_filtro(tipo):
    def distintos(col):
        return [v for (v,) in _base(tipo).with_entities(col).distinct().order_by(col) if v]
    return {"agencias": distintos(Operacion.agencia), "ciudades": distintos(Socio.ciudad),
            "productos": distintos(Operacion.producto)}


def responsables_actuales(ops, tipo):
    """socio_id -> responsable activo que ya tiene en este tipo de cartera."""
    socio_ids = list({o.socio_id for o in ops})
    resultado = {}
    for i in range(0, len(socio_ids), 500):
        filas = (db.session.query(Operacion.socio_id, Operacion.asignado_a_id)
                 .join(User, User.id == Operacion.asignado_a_id)
                 .filter(Operacion.socio_id.in_(socio_ids[i:i + 500]), Operacion.estado == "activa",
                         Operacion.tipo_cartera == tipo, User.activo.is_(True)).all())
        resultado.update({s: u for s, u in filas})
    return resultado


def agrupar_por_socio(ops):
    grupos = defaultdict(list)
    for o in ops:
        grupos[o.socio_id].append(o)
    return list(grupos.values())


def _monto(ops):
    return float(sum((o.saldo_total or 0) for o in ops))


def cartera_actual(tipo):
    """Carga de cada usuario en este tipo de cartera: socios, casos y monto."""
    filas = (db.session.query(Operacion.asignado_a_id, func.count(func.distinct(Operacion.socio_id)),
                              func.count(Operacion.id), func.coalesce(func.sum(Operacion.saldo_total), 0))
             .filter(Operacion.estado == "activa", Operacion.tipo_cartera == tipo, Operacion.asignado_a_id.isnot(None))
             .group_by(Operacion.asignado_a_id).all())
    return {u: {"socios": s, "casos": c, "monto": float(m)} for u, s, c, m in filas}


def usuarios_asignables():
    return User.query.filter(User.activo.is_(True), User.rol.in_(list(CARTERA_POR_DEFECTO))).order_by(User.nombre).all()


# --------------------------------------------------------------------------
# Reparto al azar equilibrado
# --------------------------------------------------------------------------
def repartir_al_azar(grupos, usuarios, criterios, respetar_agencia=True, actual=None, semilla=None):
    """Reparte socios completos (con todos sus casos) entre `usuarios`.

    El orden es al azar; cada socio va al usuario con menor carga según los criterios elegidos (uno o
    varios: se suman como proporción del total de cada criterio, así pesan igual). Con el criterio
    monto, los socios de mayor saldo se reparten primero para que los montos queden parejos.
    actual={usuario_id: {socios, casos, monto}} hace que se tome en cuenta la cartera que ya tienen.
    Devuelve ({operacion_id: usuario_id}, [grupos sin usuario posible]).
    """
    rnd = random.Random(semilla)
    grupos = list(grupos)
    rnd.shuffle(grupos)
    if "monto" in criterios:
        grupos.sort(key=lambda g: -_monto(g))  # orden estable: a igual monto se conserva el azar
    carga = {u.id: dict((actual or {}).get(u.id, {"socios": 0, "casos": 0, "monto": 0.0})) for u in usuarios}
    total = {c: sum(carga[u][c] for u in carga) for c in CRITERIOS}
    total["socios"] += len(grupos)
    total["casos"] += sum(len(g) for g in grupos)
    total["monto"] += sum(_monto(g) for g in grupos)

    def puntaje(uid):
        return sum(carga[uid][c] / total[c] for c in criterios if total[c])

    plan, sin_usuario = {}, []
    for g in grupos:
        ag = (g[0].agencia or "").strip().lower()
        candidatos = [u for u in usuarios if not respetar_agencia or not u.agencia
                      or (ag and u.agencia.strip().lower() == ag)]
        if not candidatos:
            sin_usuario.append(g)
            continue
        elegido = min(candidatos, key=lambda u: (puntaje(u.id), rnd.random()))
        carga[elegido.id]["socios"] += 1
        carga[elegido.id]["casos"] += len(g)
        carga[elegido.id]["monto"] += _monto(g)
        for o in g:
            plan[o.id] = elegido.id
    return plan, sin_usuario


# --------------------------------------------------------------------------
# Vista previa guardada (nada cambia hasta confirmar)
# --------------------------------------------------------------------------
def _carpeta():
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_asignaciones_pendientes")
    os.makedirs(carpeta, exist_ok=True)
    limite = datetime.now().timestamp() - 86400
    for nombre in os.listdir(carpeta):
        ruta = os.path.join(carpeta, nombre)
        if os.path.getmtime(ruta) < limite:
            os.remove(ruta)
    return carpeta


def _ruta(token):
    if not re.fullmatch(r"[0-9a-f]{32}", token or ""):
        abort(404)
    return os.path.join(_carpeta(), f"{token}.json")


def resumen_plan(plan, ops_por_id, nombres):
    por_usuario = defaultdict(lambda: {"socios": set(), "casos": 0, "monto": 0.0})
    for op_id, uid in plan.items():
        o = ops_por_id[int(op_id)]
        r = por_usuario[uid]
        r["socios"].add(o.socio_id)
        r["casos"] += 1
        r["monto"] += float(o.saldo_total or 0)
    filas = []
    for uid, r in por_usuario.items():
        n = len(r["socios"])
        filas.append({"usuario": nombres.get(uid, uid), "socios": n, "casos": r["casos"], "monto": r["monto"],
                      "promedio": r["monto"] / n if n else 0})
    return sorted(filas, key=lambda x: str(x["usuario"]))


# --------------------------------------------------------------------------
# Pantallas
# --------------------------------------------------------------------------
@bp.route("/")
@rol_requerido("admin", "lider")
def inicio():
    f = leer_filtros(request.args)
    pendientes = {t: _base(t).count() for t in TIPOS_CARTERA}
    if not f["tipo"]:
        if f["carga"]:
            carga = db.session.get(Carga, f["carga"])
            f["tipo"] = carga.tipo_cartera if carga else None
        f["tipo"] = f["tipo"] or max(pendientes, key=pendientes.get)
    ops = casos_sin_asignar(f)
    actuales = responsables_actuales(ops, f["tipo"])
    libres = [o for o in ops if o.socio_id not in actuales]
    con_responsable = [o for o in ops if o.socio_id in actuales]
    grupos = agrupar_por_socio(libres)
    usuarios = usuarios_asignables()
    return render_template(
        "asignacion/inicio.html", f=f, pendientes=pendientes, opciones=opciones_de_filtro(f["tipo"]),
        grupos=[{"op": g[0], "numeros": ", ".join(o.numero for o in g), "saldo": _monto(g),
                 "mora": max((o.dias_mora or 0) for o in g)} for g in grupos[:LIMITE_MANUAL]], total_grupos=len(grupos), casos=len(libres), monto=_monto(libres),
        con_responsable=con_responsable, socios_con_responsable=len({o.socio_id for o in con_responsable}),
        usuarios=usuarios, actual=cartera_actual(f["tipo"]), CRITERIOS=CRITERIOS, METODOS=METODOS,
        ROLES={k: v for k, v in ROLES.items() if k in CARTERA_POR_DEFECTO}, LIMITE_MANUAL=LIMITE_MANUAL,
        carga=db.session.get(Carga, f["carga"]) if f["carga"] else None, TIPOS_CARTERA=TIPOS_CARTERA,
    )


@bp.route("/vista-previa", methods=["POST"])
@rol_requerido("admin", "lider")
def vista_previa():
    fm = request.form
    f = leer_filtros(fm)
    volver = redirect(url_for("asignacion.inicio", **{k: v for k, v in fm.items(multi=True)
                                                      if k in ("tipo", "carga", "agencia", "ciudad", "producto",
                                                               "mora_desde", "mora_hasta", "saldo_desde",
                                                               "saldo_hasta")}))
    if not f["tipo"]:
        flash("Elija el tipo de cartera.", "danger")
        return volver
    metodo = fm.get("metodo")
    ops = casos_sin_asignar(f)
    actuales = responsables_actuales(ops, f["tipo"])
    plan = {o.id: actuales[o.socio_id] for o in ops if o.socio_id in actuales}
    del_responsable = len(plan)
    libres = [o for o in ops if o.socio_id not in actuales]
    grupos = agrupar_por_socio(libres)
    usuarios = {u.id: u for u in usuarios_asignables()}
    nuevo_usuario, sin_usuario, elegidos = None, [], []

    if metodo == "azar":
        elegidos = [usuarios[i] for i in fm.getlist("usuarios", type=int) if i in usuarios]
        criterios = [c for c in fm.getlist("criterio") if c in CRITERIOS]
        if not elegidos:
            flash("Elija al menos un usuario para repartir.", "danger")
            return volver
        if not criterios:
            flash("Elija al menos un criterio de equilibrio (socios/clientes, operaciones o monto).", "danger")
            return volver
        reparto, sin_usuario = repartir_al_azar(
            grupos, elegidos, criterios, respetar_agencia=fm.get("respetar_agencia") == "1",
            actual=cartera_actual(f["tipo"]) if fm.get("considerar_actual") == "1" else None)
        plan.update(reparto)
        detalle = (f"al azar entre {len(elegidos)} usuario(s), equilibrando por "
                   + ", ".join(CRITERIOS[c].lower() for c in criterios))
    elif metodo == "uno":
        u = usuarios.get(fm.get("usuario_id", type=int))
        if not u:
            flash("Elija el usuario que recibirá la cartera.", "danger")
            return volver
        plan.update({o.id: u.id for o in libres})
        detalle = f"todo a {u.nombre}"
    elif metodo == "nuevo":
        if current_user.rol != "admin":
            abort(403)
        login = (fm.get("nuevo_usuario") or "").strip().lower()
        nombre = limpiar_texto(fm.get("nuevo_nombre"))
        rol = fm.get("nuevo_rol")
        if not login or not nombre or rol not in CARTERA_POR_DEFECTO or not re.fullmatch(r"[a-z0-9._-]{3,60}", login):
            flash("Para el usuario nuevo escriba nombre, usuario (letras, números, punto o guion) y rol.", "danger")
            return volver
        if not correo_valido((fm.get("nuevo_email") or "").strip()):
            flash("Escriba el correo institucional del usuario nuevo: ahí recibe sus notificaciones y en su nombre salen "
                  "los avisos al socio.", "danger")
            return volver
        if User.query.filter(func.lower(User.usuario) == login).first():
            flash(f"El usuario {login} ya existe: elíjalo en «Todo a un solo usuario».", "danger")
            return volver
        nuevo_usuario = {"usuario": login, "nombre": nombre, "rol": rol,
                         "agencia": limpiar_texto(fm.get("nuevo_agencia")),
                         "email": fm["nuevo_email"].strip().lower()}
        plan.update({o.id: "nuevo" for o in libres})
        detalle = f"todo al usuario nuevo {nombre} ({login})"
    elif metodo == "manual":
        for g in grupos:
            uid = fm.get(f"s_{g[0].socio_id}", type=int)
            if uid in usuarios:
                plan.update({o.id: uid for o in g})
        detalle = "socio por socio"
    else:
        flash("Elija cómo desea asignar.", "danger")
        return volver

    if not ops:
        flash("No hay socios/clientes sin asignar con esos filtros.", "warning")
        return volver
    if libres and len(plan) == del_responsable:
        flash("Ningún socio/cliente quedó con usuario: " + ("elija el usuario de al menos un socio." if metodo == "manual" else
              "revise los usuarios elegidos o desmarque «respetar la agencia»."), "warning")
        return volver
    token = secrets.token_hex(16)
    with open(_ruta(token), "w", encoding="utf-8") as fh:
        json.dump({"plan": {str(k): v for k, v in plan.items()}, "usuario_id": current_user.id,
                   "tipo": f["tipo"], "metodo": metodo, "detalle": detalle, "nuevo_usuario": nuevo_usuario,
                   "carga": f["carga"]}, fh)
    ops_por_id = {o.id: o for o in ops}
    nombres = {uid: u.nombre for uid, u in usuarios.items()}
    nombres.update({u.id: u.nombre for u in User.query.filter(User.id.in_(set(actuales.values())))})
    if nuevo_usuario:
        nombres["nuevo"] = f"{nuevo_usuario['nombre']} (usuario nuevo)"
    muestra = [(ops_por_id[k], nombres.get(v, v)) for k, v in list(plan.items())[:50]]
    resumen = resumen_plan(plan, ops_por_id, nombres)
    con_casos = set(plan.values())
    for u in elegidos:
        if u.id not in con_casos:
            resumen.append({"usuario": u.nombre, "socios": 0, "casos": 0, "monto": 0, "promedio": 0,
                            "nota": "No recibió socios/clientes: ninguno es de su agencia ({})".format(u.agencia)
                            if fm.get("respetar_agencia") == "1" and u.agencia else "No recibió socios/clientes"})
    return render_template(
        "asignacion/vista_previa.html", token=token, resumen=resumen,
        detalle=detalle, total=len(plan), del_responsable=del_responsable, muestra=muestra,
        sin_asignar=len(ops) - len(plan), sin_usuario=sum(len(g) for g in sin_usuario), tipo=f["tipo"],
        TIPOS_CARTERA=TIPOS_CARTERA, volver=volver.location,
    )


@bp.route("/aplicar/<token>", methods=["POST"])
@rol_requerido("admin", "lider")
def aplicar(token):
    ruta = _ruta(token)
    if not os.path.exists(ruta):
        flash("Esa vista previa ya se aplicó o venció. Vuelva a armar la asignación.", "warning")
        return redirect(url_for("asignacion.inicio"))
    with open(ruta, encoding="utf-8") as fh:
        datos = json.load(fh)
    if datos["usuario_id"] != current_user.id:
        abort(403)
    if request.form.get("accion") == "cancelar":
        os.remove(ruta)
        flash("Asignación cancelada. No se cambió nada.", "info")
        return redirect(url_for("asignacion.inicio", tipo=datos["tipo"], carga=datos.get("carga") or None))

    clave = None
    nuevo = None
    if datos.get("nuevo_usuario"):
        n = datos["nuevo_usuario"]
        if User.query.filter(func.lower(User.usuario) == n["usuario"]).first():
            flash(f"El usuario {n['usuario']} ya existe. Vuelva a armar la asignación.", "danger")
            return redirect(url_for("asignacion.inicio", tipo=datos["tipo"]))
        clave = secrets.token_urlsafe(9)
        nuevo = User(usuario=n["usuario"], nombre=n["nombre"], rol=n["rol"], agencia=n["agencia"], email=n["email"],
                     recibe_cartera=CARTERA_POR_DEFECTO.get(n["rol"], "ninguna"), debe_cambiar_clave=True)
        nuevo.set_password(clave)
        db.session.add(nuevo)
        db.session.flush()
        auditar("usuario_creado", f"{nuevo.usuario} ({nuevo.rol_nombre}) desde Asignar cartera")

    ids = [int(k) for k in datos["plan"]]
    ops = {o.id: o for o in Operacion.query.filter(Operacion.id.in_(ids)).all()} if ids else {}
    usuarios = {u.id: u for u in User.query.filter_by(activo=True)}
    por_usuario, omitidas = defaultdict(list), 0
    motivo = "Asignación de cartera: " + datos["detalle"]
    for k, uid in datos["plan"].items():
        o = ops.get(int(k))
        uid = nuevo.id if uid == "nuevo" else uid
        if o is None or o.estado != "activa" or o.asignado_a_id is not None or uid not in usuarios:
            omitidas += 1  # ya la asignó otra persona o salió de la cartera
            continue
        asignar(o, uid, motivo, current_user, forma="asignacion")
        por_usuario[uid].append(o)
    asignadas = sum(len(v) for v in por_usuario.values())
    auditar("asignacion_cartera", f"{asignadas} operación(es) {TIPOS_CARTERA.get(datos['tipo'], '')}: {datos['detalle']}")
    db.session.commit()
    os.remove(ruta)
    for uid, lista in por_usuario.items():
        u = nuevo if nuevo and uid == nuevo.id else usuarios[uid]
        try:
            notificar_reasignacion(u, lista, current_user)
        except Exception:  # el correo no debe impedir la asignación
            current_app.logger.exception("No se pudo avisar la asignación a %s", u.usuario)
    msg = f"Se asignaron {asignadas} operación(es) a {len(por_usuario)} usuario(s)."
    if omitidas:
        msg += f" {omitidas} ya no estaban sin asignar y se omitieron."
    if nuevo:
        msg += f" Usuario nuevo {nuevo.usuario}: clave temporal {clave} (la cambiará al ingresar)."
    flash(msg, "success")
    return redirect(url_for("asignacion.inicio", tipo=datos["tipo"]))
