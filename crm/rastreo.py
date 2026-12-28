"""Seguimiento en línea de gestores y cobradores de campo.

Cómo funciona:
1. La administración (o el jefe de agencia, para sus oficiales) activa «Seguimiento en línea» en la ficha del
   usuario, solo en los casos que lo requieran.
2. El gestor ve en la barra superior el botón «Iniciar jornada». Al iniciarla, el celular envía su ubicación
   cada minuto o cuando se mueve, mientras el CRM esté abierto. Siempre ve el aviso «Compartiendo ubicación».
3. Fuera del horario de trabajo configurado no se guarda nada y la jornada se cierra sola.
4. Administración, líderes y jefes de agencia ven en «Equipo en línea» un mapa con la última posición de cada
   uno, su recorrido del día, las visitas registradas con GPS y los kilómetros recorridos.

Protección de datos (LOPDP): la ubicación se usa solo para control de la gestión de campo, el usuario sabe
cuándo se comparte y los puntos se borran solos pasado el plazo de conservación (90 días por defecto).
Cada consulta de un recorrido queda en la bitácora.
"""
from datetime import datetime, time, timedelta

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from .auth import rol_requerido
from .geo import distancia_m, distancia_txt
from .models import Configuracion, Gestion, UbicacionUsuario, User, db
from .utils import ahora, auditar, hoy

bp = Blueprint("rastreo", __name__)

ROLES_MONITOR = ("admin", "lider", "jefe_agencia")
SEGUNDOS_MINIMOS = 45  # no guarda dos puntos más seguidos que esto (salvo que se haya movido bastante)
METROS_MINIMOS = 60
MINUTOS_EN_LINEA = 10  # sin señal por más de esto se muestra como «sin señal reciente»
POR_DEFECTO = {"rastreo_dias": "0,1,2,3,4", "rastreo_desde": "07:00", "rastreo_hasta": "20:00",
               "rastreo_conservar_dias": "90"}
DIAS_SEMANA = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]


def _hora(texto, defecto):
    try:
        hh, mm = (int(x) for x in str(texto).split(":"))
        return time(hh, mm)
    except ValueError:
        return defecto


def reglas():
    datos = {**POR_DEFECTO, **{k: v for k, v in Configuracion.valores().items()
                                if k.startswith("rastreo_") and v not in (None, "")}}
    return {
        "dias": {int(x) for x in datos["rastreo_dias"].split(",") if x.strip().isdigit()},
        "desde": _hora(datos["rastreo_desde"], time(7)),
        "hasta": _hora(datos["rastreo_hasta"], time(20)),
        "conservar": max(1, int(datos["rastreo_conservar_dias"] or 90)),
    }


def en_horario(momento, r=None):
    r = r or reglas()
    return momento.weekday() in r["dias"] and r["desde"] <= momento.time() <= r["hasta"]


def _cerrar_jornada(usuario, momento, lat=None, lng=None):
    usuario.jornada_desde = None
    ultimo = _ultimo_punto(usuario.id)
    if ultimo or lat is not None:
        db.session.add(UbicacionUsuario(usuario_id=usuario.id, fecha=momento, evento="fin",
                                        latitud=lat if lat is not None else ultimo.latitud,
                                        longitud=lng if lng is not None else ultimo.longitud))


def _ultimo_punto(usuario_id, desde=None):
    q = UbicacionUsuario.query.filter_by(usuario_id=usuario_id)
    if desde:
        q = q.filter(UbicacionUsuario.fecha >= desde)
    return q.order_by(UbicacionUsuario.fecha.desc(), UbicacionUsuario.id.desc()).first()


def depurar(r=None):
    """Borra los puntos más antiguos que el plazo de conservación."""
    r = r or reglas()
    limite = ahora() - timedelta(days=r["conservar"])
    return UbicacionUsuario.query.filter(UbicacionUsuario.fecha < limite).delete(synchronize_session=False)


def _numero(valor, minimo, maximo):
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return None
    return v if minimo <= v <= maximo else None


# --------------------------------------------------------------------------
# Lado del gestor
# --------------------------------------------------------------------------
@bp.route("/jornada/iniciar", methods=["POST"])
@login_required
def iniciar_jornada():
    if not current_user.seguimiento_en_linea:
        abort(403)
    momento = ahora()
    if not en_horario(momento):
        flash("Fuera del horario de trabajo configurado: la ubicación no se comparte.", "warning")
        return redirect(request.referrer or url_for("main.inicio"))
    depurar()
    current_user.jornada_desde = momento
    auditar("Jornada iniciada", "Compartiendo ubicación")
    db.session.commit()
    flash("Jornada iniciada: su ubicación se comparte con la administración mientras el CRM esté abierto. "
          "Mantenga el GPS encendido.", "success")
    return redirect(request.referrer or url_for("main.inicio"))


@bp.route("/jornada/terminar", methods=["POST"])
@login_required
def terminar_jornada():
    if current_user.jornada_desde:
        _cerrar_jornada(current_user, ahora(), _numero(request.form.get("latitud"), -90, 90),
                        _numero(request.form.get("longitud"), -180, 180))
        auditar("Jornada terminada", "Dejó de compartir ubicación")
        db.session.commit()
        flash("Jornada terminada: ya no se comparte su ubicación.", "info")
    return redirect(request.referrer or url_for("main.inicio"))


@bp.route("/ubicacion", methods=["POST"])
@login_required
def registrar_ubicacion():
    """Recibe la posición que envía el celular durante la jornada."""
    datos = request.get_json(silent=True) or request.form
    if not current_user.seguimiento_en_linea or not current_user.jornada_desde:
        return jsonify(activa=False, guardado=False)
    lat, lng = _numero(datos.get("lat"), -90, 90), _numero(datos.get("lng"), -180, 180)
    if lat is None or lng is None:
        return jsonify(activa=True, guardado=False, error="Ubicación no válida"), 400
    momento = ahora()
    if not en_horario(momento):
        _cerrar_jornada(current_user, momento, lat, lng)
        db.session.commit()
        return jsonify(activa=False, guardado=False, mensaje="Fuera del horario: la jornada se cerró.")
    ultimo = _ultimo_punto(current_user.id, current_user.jornada_desde)
    if ultimo and (momento - ultimo.fecha).total_seconds() < SEGUNDOS_MINIMOS and \
            (distancia_m(ultimo.latitud, ultimo.longitud, lat, lng) or 0) < METROS_MINIMOS:
        return jsonify(activa=True, guardado=False)
    precision = _numero(datos.get("precision"), 0, 100000)
    bateria = _numero(datos.get("bateria"), 0, 100)
    db.session.add(UbicacionUsuario(
        usuario_id=current_user.id, fecha=momento, latitud=round(lat, 6), longitud=round(lng, 6),
        precision=int(precision) if precision is not None else None,
        bateria=int(bateria) if bateria is not None else None, evento="posicion" if ultimo else "inicio"))
    db.session.commit()
    return jsonify(activa=True, guardado=True)


# --------------------------------------------------------------------------
# Lado de la administración
# --------------------------------------------------------------------------
def usuarios_monitoreables():
    q = User.query.filter(User.seguimiento_en_linea.is_(True), User.activo.is_(True))
    if current_user.rol == "jefe_agencia":
        q = q.filter(func.lower(User.agencia) == (current_user.agencia or "").lower())
    return q.order_by(User.nombre).all()


def _usuario_permitido(user_id):
    u = db.get_or_404(User, user_id)
    if u not in usuarios_monitoreables():
        abort(403)
    return u


def _dia(texto):
    try:
        return datetime.strptime(texto, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return hoy()


def recorrido(usuario, dia):
    """Puntos del día, visitas con GPS y kilómetros recorridos."""
    ini, fin = datetime.combine(dia, time()), datetime.combine(dia, time.max)
    puntos = UbicacionUsuario.query.filter(UbicacionUsuario.usuario_id == usuario.id,
                                           UbicacionUsuario.fecha.between(ini, fin)) \
        .order_by(UbicacionUsuario.fecha, UbicacionUsuario.id).all()
    metros = 0.0
    for a, b in zip(puntos, puntos[1:]):
        if b.evento != "inicio":
            metros += distancia_m(a.latitud, a.longitud, b.latitud, b.longitud) or 0
    gestiones = Gestion.query.filter(Gestion.usuario_id == usuario.id, Gestion.fecha.between(ini, fin)) \
        .order_by(Gestion.fecha).all()
    visitas = [{
        "lat": g.latitud, "lng": g.longitud, "hora": g.fecha.strftime("%H:%M"), "tipo": g.tipo,
        "resultado": g.resultado or "", "socio": g.socio.nombre if g.socio else "",
        "url": url_for("main.ficha", socio_id=g.socio_id),
        "distancia_domicilio": distancia_txt(distancia_m(g.latitud, g.longitud, g.socio.domicilio_lat,
                                                         g.socio.domicilio_lng)) if g.socio else "",
    } for g in gestiones if g.latitud is not None and g.longitud is not None]
    return {
        "puntos": [{"lat": p.latitud, "lng": p.longitud, "hora": p.fecha.strftime("%H:%M"), "evento": p.evento,
                    "precision": p.precision, "bateria": p.bateria} for p in puntos],
        "visitas": visitas, "gestiones": len(gestiones), "km": round(metros / 1000, 2),
        "inicio": puntos[0].fecha.strftime("%H:%M") if puntos else None,
        "fin": puntos[-1].fecha.strftime("%H:%M") if puntos else None,
    }


def estado_equipo():
    momento = ahora()
    inicio_dia = datetime.combine(momento.date(), time())
    equipo = []
    for u in usuarios_monitoreables():
        ult = _ultimo_punto(u.id)
        minutos = int((momento - ult.fecha).total_seconds() // 60) if ult else None
        if u.jornada_desde and minutos is not None and minutos <= MINUTOS_EN_LINEA:
            estado = "en_linea"
        elif u.jornada_desde:
            estado = "sin_senal"
        else:
            estado = "fuera"
        bateria = None
        if ult:
            con_bateria = UbicacionUsuario.query.filter(UbicacionUsuario.usuario_id == u.id,
                                                        UbicacionUsuario.bateria.isnot(None)) \
                .order_by(UbicacionUsuario.fecha.desc(), UbicacionUsuario.id.desc()).first()
            bateria = con_bateria.bateria if con_bateria else None
        equipo.append({
            "id": u.id, "nombre": u.nombre, "rol": u.rol_nombre, "agencia": u.agencia or "",
            "telefono": u.telefono or "", "estado": estado,
            "jornada_desde": u.jornada_desde.strftime("%H:%M") if u.jornada_desde else None,
            "lat": ult.latitud if ult else None, "lng": ult.longitud if ult else None,
            "ultima": ult.fecha.strftime("%d/%m/%Y %H:%M") if ult else None, "hace_min": minutos,
            "bateria": bateria, "precision": ult.precision if ult else None,
            "gestiones_hoy": Gestion.query.filter(Gestion.usuario_id == u.id, Gestion.fecha >= inicio_dia).count(),
        })
    return equipo


@bp.route("/equipo/en-linea")
@rol_requerido(*ROLES_MONITOR)
def mapa():
    r = reglas()
    return render_template("rastreo/mapa.html", reglas=r, DIAS_SEMANA=DIAS_SEMANA,
                           usuarios=usuarios_monitoreables(), dia=_dia(request.args.get("fecha")),
                           sel=request.args.get("usuario", type=int))


@bp.route("/equipo/en-linea/datos")
@rol_requerido(*ROLES_MONITOR)
def datos():
    res = {"equipo": estado_equipo(), "hora": ahora().strftime("%H:%M:%S")}
    user_id = request.args.get("usuario", type=int)
    if user_id:
        u = _usuario_permitido(user_id)
        dia = _dia(request.args.get("fecha"))
        res["recorrido"] = recorrido(u, dia)
        if request.args.get("registrar") == "1":
            auditar("Consulta de recorrido", f"{u.usuario} · {dia.strftime('%d/%m/%Y')}")
            db.session.commit()
    return jsonify(res)


@bp.route("/equipo/en-linea/exportar")
@rol_requerido(*ROLES_MONITOR)
def exportar():
    from io import BytesIO

    from openpyxl import Workbook

    u = _usuario_permitido(request.args.get("usuario", type=int))
    dia = _dia(request.args.get("fecha"))
    rec = recorrido(u, dia)
    wb = Workbook()
    ws = wb.active
    ws.title = "Recorrido"
    ws.append([f"Recorrido de {u.nombre} · {dia.strftime('%d/%m/%Y')} · {rec['km']} km · {rec['gestiones']} gestiones"])
    ws.append(["Hora", "Evento", "Latitud", "Longitud", "Precisión (m)", "Batería (%)", "Mapa"])
    for p in rec["puntos"]:
        ws.append([p["hora"], p["evento"], p["lat"], p["lng"], p["precision"], p["bateria"],
                   f"https://www.google.com/maps?q={p['lat']},{p['lng']}"])
    ws2 = wb.create_sheet("Visitas con GPS")
    ws2.append(["Hora", "Socio", "Gestión", "Resultado", "Distancia al domicilio", "Latitud", "Longitud"])
    for v in rec["visitas"]:
        ws2.append([v["hora"], v["socio"], v["tipo"], v["resultado"], v["distancia_domicilio"], v["lat"], v["lng"]])
    auditar("Exportación de recorrido", f"{u.usuario} · {dia.strftime('%d/%m/%Y')}")
    db.session.commit()
    salida = BytesIO()
    wb.save(salida)
    salida.seek(0)
    return send_file(salida, as_attachment=True, download_name=f"recorrido_{u.usuario}_{dia.isoformat()}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/equipo/en-linea/horario", methods=["POST"])
@rol_requerido("admin")
def horario():
    f = request.form
    dias = ",".join(d for d in f.getlist("dias") if d.isdigit() and 0 <= int(d) <= 6)
    valores = {"rastreo_dias": dias or POR_DEFECTO["rastreo_dias"],
               "rastreo_desde": f.get("desde") or POR_DEFECTO["rastreo_desde"],
               "rastreo_hasta": f.get("hasta") or POR_DEFECTO["rastreo_hasta"],
               "rastreo_conservar_dias": str(max(1, min(f.get("conservar", type=int) or 90, 3650)))}
    for k, v in valores.items():
        db.session.merge(Configuracion(clave=k, valor=v))
    auditar("Horario de seguimiento en línea", str(valores))
    db.session.commit()
    flash("Horario de seguimiento guardado.", "success")
    return redirect(url_for("rastreo.mapa"))
