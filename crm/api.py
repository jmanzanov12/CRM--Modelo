"""API REST para integrar el CRM con el core financiero u otros sistemas.

Autenticación: cabecera  `X-API-Key: <llave>`  (se crea en Administración > Integración).
Todas las respuestas son JSON. Fechas en formato AAAA-MM-DD.

Endpoints:
  GET  /api/v1/estado                          Prueba de conexión.
  POST /api/v1/cartera                         Envía la cartera (misma lógica que el Excel).
  POST /api/v1/pagos                           Informa pagos recibidos en el core.
  GET  /api/v1/socios/<cedula>                 Ficha completa: operaciones, acuerdos, gestiones.
  GET  /api/v1/gestiones?desde=&hasta=         Gestiones registradas en un rango.
  GET  /api/v1/acuerdos?estado=vigente         Acuerdos y sus cuotas.
  POST /api/v1/gestiones                       Registra una gestión hecha en otro sistema
                                               (central telefónica, bot de WhatsApp, app propia).
  GET  /api/v1/reclamos?estado=abiertos        Reclamos del socio: causa, estado, regla y lo establecido.
  GET  /api/v1/operaciones?pagina=1            Cartera con responsable y estado (paginada).
  GET  /api/v1/eventos?desde=<id>              Eventos en línea (gestiones, acuerdos, pagos) desde un id.
  GET  /api/v1/openapi.json                    Descripción OpenAPI 3 (para Postman, Swagger, etc.).

Los listados aceptan ?formato=csv para sistemas antiguos que solo leen texto separado por ";".
"""
from datetime import timedelta
from functools import wraps

import csv
import io

from flask import Blueprint, Response, jsonify, request

from .importer import CargaError, procesar_carga
from .models import Acuerdo, ApiKey, EventoIntegracion, Gestion, Operacion, Reclamo, Socio, User, db
from .servicios import aplicar_pago, registrar_gestion
from .utils import a_decimal, a_fecha, ahora, hoy, limpiar_cedula

bp = Blueprint("api", __name__, url_prefix="/api/v1")


def requiere_llave(vista):
    @wraps(vista)
    def envoltura(*args, **kwargs):
        key = ApiKey.buscar(request.headers.get("X-API-Key"))
        if not key:
            return jsonify(error="Llave de API inválida o ausente (cabecera X-API-Key)."), 401
        key.ultimo_uso = ahora()
        db.session.commit()
        return vista(*args, **kwargs)

    return envoltura


def _num(v):
    return float(v) if v is not None else None


def _f(v):
    return v.isoformat() if v else None


def _op_json(op):
    return {
        "numero_operacion": op.numero, "tipo_cartera": op.tipo_cartera, "estado": op.estado,
        "producto": op.producto, "agencia": op.agencia, "saldo_capital": _num(op.saldo_capital),
        "saldo_total": _num(op.saldo_total), "saldo_vencido": _num(op.saldo_vencido),
        "cuotas_vencidas": op.cuotas_vencidas, "dias_mora": op.dias_mora, "calificacion": op.calificacion_riesgo,
        "numero_juicio": op.numero_juicio,
        "juzgado": op.juzgado, "estado_procesal": op.estado_procesal,
        "responsable": op.asignado_a.usuario if op.asignado_a else None, "ultima_gestion": _f(op.ultima_gestion),
    }


def _acuerdo_json(a):
    return {
        "id": a.id, "tipo": a.tipo, "formalidad": a.formalidad_efectiva, "numero_operacion": a.operacion.numero, "cedula": a.socio.cedula,
        "fecha": _f(a.fecha), "estado": a.estado, "monto_total": _num(a.monto_total), "pagado": _num(a.total_pagado),
        "saldo": _num(a.saldo),
        "cuotas": [{"numero": c.numero, "vence": _f(c.fecha_vencimiento), "valor": _num(c.monto),
                    "pagado": _num(c.monto_pagado), "fecha_pago": _f(c.fecha_pago)} for c in a.cuotas],
    }


def _gestion_json(g):
    return {
        "id": g.id, "fecha": _f(g.fecha), "cedula": g.socio.cedula, "numero_operacion": g.operacion.numero
        if g.operacion else None, "categoria": g.categoria, "tipo": g.tipo, "resultado": g.resultado,
        "estado_procesal": g.estado_procesal, "observacion": g.observacion, "monto_promesa": _num(g.monto_promesa),
        "fecha_promesa": _f(g.fecha_promesa), "usuario": g.usuario.usuario,
        "latitud": g.latitud, "longitud": g.longitud, "origen": g.origen or "web",
        "medio": g.medio, "interlocutor": g.interlocutor, "fecha_contacto": _f(g.fecha_contacto),
        "observacion_norma": g.cumplimiento,
    }


def _reclamo_json(r):
    return {
        "id": r.id, "cedula": r.socio.cedula, "numero_operacion": r.operacion.numero if r.operacion else None,
        "tipo": r.tipo, "origen": r.origen, "numero_tramite": r.numero_tramite, "fecha": _f(r.fecha),
        "causa": r.causa_nombre, "estado": r.estado_efectivo, "regla": r.regla_efectiva,
        "lo_establecido": r.instrucciones, "instrucciones": r.instrucciones, "cerrado": bool(r.cerrado),
        "calificacion": r.calificacion, "solo_administracion": r.regla_efectiva == "suspendida",
    }


@bp.route("/estado")
@requiere_llave
def estado():
    return jsonify(ok=True, hora=_f(ahora()), operaciones_activas=Operacion.query.filter_by(estado="activa").count())


@bp.route("/cartera", methods=["POST"])
@requiere_llave
def cartera():
    """Cuerpo: {"tipo_cartera": "judicial|extrajudicial", "completa": true, "operaciones": [{...}, ...]}

    Cada operación usa los mismos nombres de columna que la plantilla Excel
    (cedula, nombre, numero_operacion, saldo_total, dias_mora, agencia, ...).
    completa=true retira las operaciones que no vengan; completa=false solo agrega/actualiza.
    """
    datos = request.get_json(silent=True) or {}
    operaciones = datos.get("operaciones")
    if not isinstance(operaciones, list):
        return jsonify(error="Envíe 'operaciones' como lista."), 400
    try:
        carga = procesar_carga(operaciones, datos.get("tipo_cartera"), None, "api", "API",
                               retirar=bool(datos.get("completa", True)))
    except CargaError as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 400
    errores = [{"fila": d.fila, "numero_operacion": d.numero_operacion, "mensaje": d.mensaje}
               for d in carga.detalles.filter_by(resultado="error")]
    return jsonify(carga_id=carga.id, nuevos=carga.nuevos, continuan=carga.continuan, reingresos=carga.reingresos,
                   cambios_tipo=carga.cambios_tipo, retirados=carga.retirados, sin_asignar=carga.sin_asignar,
                   errores=errores, excluidos_por_doble_asignacion=[
                       {"numero_operacion": d.numero_operacion, "cedula": d.cedula, "mensaje": d.mensaje}
                       for d in carga.detalles.filter_by(resultado="excluido")])


@bp.route("/pagos", methods=["POST"])
@requiere_llave
def pagos():
    """Cuerpo: {"pagos": [{"numero_operacion": "...", "monto": 100.5, "fecha": "2026-12-01", "referencia": "TX1"}]}"""
    datos = request.get_json(silent=True) or {}
    lista = datos.get("pagos")
    if not isinstance(lista, list):
        return jsonify(error="Envíe 'pagos' como lista."), 400
    aplicados, errores = 0, []
    for i, p in enumerate(lista):
        op = Operacion.query.filter_by(numero=str(p.get("numero_operacion", "")).strip()).first()
        try:
            if not op:
                raise ValueError("operación no encontrada")
            with db.session.begin_nested():
                aplicar_pago(op, p.get("monto"), a_fecha(p.get("fecha")), p.get("referencia"), "core")
            aplicados += 1
        except ValueError as exc:
            errores.append({"indice": i, "numero_operacion": p.get("numero_operacion"), "mensaje": str(exc)})
    db.session.commit()
    return jsonify(aplicados=aplicados, errores=errores)


@bp.route("/socios/<cedula>")
@requiere_llave
def socio(cedula):
    s = Socio.query.filter_by(cedula=limpiar_cedula(cedula)).first()
    if not s:
        return jsonify(error="Socio no encontrado."), 404
    acuerdos = Acuerdo.query.filter_by(socio_id=s.id).order_by(Acuerdo.fecha.desc()).all()
    gestiones = Gestion.query.filter_by(socio_id=s.id).order_by(Gestion.fecha.desc()).limit(200).all()
    vigente = next((a for a in acuerdos if a.estado == "vigente"), None)
    return jsonify(
        cedula=s.cedula, nombre=s.nombre, celular=s.celular, telefono=s.telefono, email=s.email,
        direccion=s.direccion, operaciones=[_op_json(o) for o in s.operaciones],
        acuerdo_vigente=_acuerdo_json(vigente) if vigente else None,
        acuerdos=[_acuerdo_json(a) for a in acuerdos], gestiones=[_gestion_json(g) for g in gestiones],
        reclamos=[_reclamo_json(r) for r in Reclamo.query.filter_by(socio_id=s.id).order_by(Reclamo.fecha.desc())],
    )


@bp.route("/gestiones")
@requiere_llave
def gestiones():
    try:
        desde = a_fecha(request.args.get("desde")) or hoy() - timedelta(days=1)
        hasta = a_fecha(request.args.get("hasta")) or hoy()
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    q = Gestion.query.filter(Gestion.fecha >= desde, Gestion.fecha < hasta + timedelta(days=1)) \
        .order_by(Gestion.fecha).limit(50000)
    lista = [_gestion_json(g) for g in q]
    if request.args.get("formato") == "csv":
        return _csv("gestiones", lista)
    return jsonify(desde=_f(desde), hasta=_f(hasta), gestiones=lista)


@bp.route("/acuerdos")
@requiere_llave
def acuerdos():
    q = Acuerdo.query
    if request.args.get("estado"):
        q = q.filter_by(estado=request.args["estado"])
    lista = [_acuerdo_json(a) for a in q.order_by(Acuerdo.fecha.desc()).limit(20000)]
    if request.args.get("formato") == "csv":
        return _csv("acuerdos", [{k: v for k, v in a.items() if k != "cuotas"} for a in lista])
    return jsonify(acuerdos=lista)


@bp.route("/gestiones", methods=["POST"])
@requiere_llave
def nueva_gestion():
    """Registra una gestión. JSON: numero_operacion (o cedula), tipo, resultado, observacion, usuario
    (opcional: si falta, se usa el responsable del caso), monto_promesa, fecha_promesa,
    fecha_proxima_accion, proxima_accion, latitud, longitud."""
    d = request.get_json(silent=True) or {}
    op = None
    if d.get("numero_operacion"):
        op = Operacion.query.filter_by(numero=str(d["numero_operacion"]).strip()).first()
    elif d.get("cedula"):
        s = Socio.query.filter_by(cedula=limpiar_cedula(d["cedula"])).first()
        op = s and s.operaciones.filter_by(estado="activa").first()
    if not op:
        return jsonify(error="Operación o socio no encontrado (envíe numero_operacion o cedula)."), 404
    usuario = User.query.filter_by(usuario=d["usuario"]).first() if d.get("usuario") else op.asignado_a
    if not usuario:
        return jsonify(error="Indique 'usuario' (la operación no tiene responsable)."), 400
    if not d.get("tipo"):
        return jsonify(error="Falta 'tipo' (ej.: Llamada telefónica)."), 400
    from .cumplimiento import INTERLOCUTORES, medio_de, verificar_contacto
    from .utils import a_fecha_hora

    try:
        categoria = "judicial" if d.get("categoria") == "judicial" else "prejudicial"
        momento = a_fecha_hora(d.get("fecha_contacto")) or ahora()
        interlocutor = d.get("interlocutor") if d.get("interlocutor") in INTERLOCUTORES else None
        medio = medio_de(d["tipo"]) if categoria == "prejudicial" else None
        # La API no rechaza (el contacto ya ocurrió en otro sistema), pero deja la observación de la norma.
        problemas = verificar_contacto(op.socio, medio, momento, interlocutor, d.get("resultado"))
        g = registrar_gestion(
            op, usuario, categoria=categoria, medio=medio, interlocutor=interlocutor, fecha_contacto=momento,
            cumplimiento=(" ".join(problemas)[:600] or None),
            tipo=str(d["tipo"])[:80], resultado=(d.get("resultado") or None), observacion=d.get("observacion"),
            contacto=d.get("contacto"), monto_promesa=a_decimal(d.get("monto_promesa")),
            fecha_promesa=a_fecha(d.get("fecha_promesa")), fecha_proxima_accion=a_fecha(d.get("fecha_proxima_accion")),
            proxima_accion=d.get("proxima_accion"), estado_procesal=d.get("estado_procesal"),
            latitud=float(d["latitud"]) if d.get("latitud") is not None else None,
            longitud=float(d["longitud"]) if d.get("longitud") is not None else None, origen="api")
    except (ValueError, TypeError) as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 400
    db.session.commit()
    return jsonify(ok=True, gestion=_gestion_json(g)), 201


@bp.route("/reclamos")
@requiere_llave
def reclamos():
    q = Reclamo.query
    if request.args.get("estado", "abiertos") == "abiertos":
        q = q.filter(Reclamo.cerrado.is_(False))
    return jsonify(reclamos=[_reclamo_json(r) for r in q.order_by(Reclamo.fecha.desc()).limit(20000)])


def _csv(nombre, filas):
    """Texto separado por ";" con BOM UTF-8 (Excel y sistemas Windows lo abren con tildes correctas)."""
    salida = io.StringIO()
    if filas:
        w = csv.DictWriter(salida, fieldnames=list(filas[0].keys()), delimiter=";", extrasaction="ignore")
        w.writeheader()
        for f in filas:
            w.writerow({k: ("" if v is None else v) for k, v in f.items()})
    return Response("\ufeff" + salida.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={nombre}.csv"})


@bp.route("/operaciones")
@requiere_llave
def operaciones():
    """Cartera paginada para sincronizar con el core: ?estado=activa|retirada|todas&pagina=1&por_pagina=500."""
    q = Operacion.query
    estado = request.args.get("estado", "activa")
    if estado != "todas":
        q = q.filter_by(estado=estado)
    por_pagina = min(max(request.args.get("por_pagina", 500, type=int), 1), 5000)
    pagina = max(request.args.get("pagina", 1, type=int), 1)
    total = q.count()
    lista = [dict(_op_json(o), cedula=o.socio.cedula, nombre=o.socio.nombre)
             for o in q.order_by(Operacion.id).offset((pagina - 1) * por_pagina).limit(por_pagina)]
    if request.args.get("formato") == "csv":
        return _csv("operaciones", lista)
    return jsonify(pagina=pagina, por_pagina=por_pagina, total=total, paginas=-(-total // por_pagina),
                   operaciones=lista)


@bp.route("/eventos")
@requiere_llave
def eventos():
    """Eventos en orden desde un id (sin incluirlo). El core guarda el último id que procesó y vuelve a
    preguntar cada pocos segundos o minutos: así trabaja "en línea" aunque no pueda recibir webhooks."""
    from .intercambio import evento_json

    desde = request.args.get("desde", 0, type=int)
    limite = min(max(request.args.get("limite", 500, type=int), 1), 5000)
    q = EventoIntegracion.query.filter(EventoIntegracion.id > desde)
    if request.args.get("tipo"):
        q = q.filter(EventoIntegracion.tipo.in_(request.args["tipo"].split(",")))
    lista = [evento_json(e) for e in q.order_by(EventoIntegracion.id).limit(limite)]
    return jsonify(eventos=lista, ultimo_id=lista[-1]["id"] if lista else desde)


@bp.route("/openapi.json")
def openapi():
    """Descripción OpenAPI 3.0 de la API (no contiene datos; no requiere llave)."""
    def op(resumen, params=None, cuerpo=None, respuesta="Respuesta JSON"):
        d = {"summary": resumen, "responses": {"200": {"description": respuesta},
                                               "401": {"description": "Llave inválida"}}}
        if params:
            d["parameters"] = [{"name": n, "in": "query", "required": False, "schema": {"type": t},
                                "description": desc} for n, t, desc in params]
        if cuerpo:
            d["requestBody"] = {"required": True, "content": {"application/json": {"schema": {
                "type": "object", "properties": {k: {"type": v} for k, v in cuerpo.items()}}}}}
        return d

    fila = {"cedula": "string", "nombre": "string", "numero_operacion": "string", "saldo_total": "number",
            "dias_mora": "integer", "agencia": "string"}
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "ManzCore 360 - API de integración", "version": "1.1",
                 "description": "Autenticación con la cabecera X-API-Key. Fechas ISO 8601 (AAAA-MM-DD). "
                                "Montos en dólares con punto decimal. Ver docs/API.md."},
        "servers": [{"url": request.host_url.rstrip("/") + "/api/v1"}],
        "components": {"securitySchemes": {"llave": {"type": "apiKey", "in": "header", "name": "X-API-Key"}}},
        "security": [{"llave": []}],
        "paths": {
            "/estado": {"get": op("Prueba de conexión")},
            "/cartera": {"post": op("Envía la cartera (misma lógica que la carga por archivo)", cuerpo={
                "tipo_cartera": "string", "completa": "boolean", "operaciones": "array"})},
            "/pagos": {"post": op("Informa pagos del core", cuerpo={"pagos": "array"})},
            "/socios/{cedula}": {"get": dict(op("Ficha completa del socio"), parameters=[
                {"name": "cedula", "in": "path", "required": True, "schema": {"type": "string"}}])},
            "/gestiones": {
                "get": op("Gestiones de un periodo", [("desde", "string", "AAAA-MM-DD"), ("hasta", "string",
                                                      "AAAA-MM-DD"), ("formato", "string", "json o csv")]),
                "post": op("Registra una gestión hecha en otro sistema", cuerpo={
                    "numero_operacion": "string", "cedula": "string", "tipo": "string", "resultado": "string",
                    "observacion": "string", "monto_promesa": "number", "fecha_promesa": "string",
                    "usuario": "string", "interlocutor": "string", "fecha_contacto": "string"})},
            "/acuerdos": {"get": op("Acuerdos y cuotas", [("estado", "string", "vigente, cumplido, incumplido, "
                                                           "anulado"), ("formato", "string", "json o csv")])},
            "/reclamos": {"get": op("Reclamos ante el ente de control", [("estado", "string", "abiertos o todos")])},
            "/operaciones": {"get": op("Cartera paginada", [("estado", "string", "activa, retirada o todas"),
                                                            ("pagina", "integer", "desde 1"),
                                                            ("por_pagina", "integer", "hasta 5000"),
                                                            ("formato", "string", "json o csv")])},
            "/eventos": {"get": op("Eventos en línea desde un id", [("desde", "integer", "último id procesado"),
                                                                     ("limite", "integer", "hasta 5000"),
                                                                     ("tipo", "string", "gestion.creada, ...")])},
        },
        "x-ejemplo-operacion": fila,
    }
    return jsonify(spec)
