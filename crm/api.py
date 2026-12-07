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
"""
from datetime import timedelta
from functools import wraps

from flask import Blueprint, jsonify, request

from .importer import CargaError, procesar_carga
from .models import Acuerdo, ApiKey, Gestion, Operacion, Socio, db
from .servicios import aplicar_pago
from .utils import a_fecha, ahora, hoy, limpiar_cedula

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
        "saldo_total": _num(op.saldo_total), "dias_mora": op.dias_mora, "numero_juicio": op.numero_juicio,
        "juzgado": op.juzgado, "estado_procesal": op.estado_procesal,
        "responsable": op.asignado_a.usuario if op.asignado_a else None, "ultima_gestion": _f(op.ultima_gestion),
    }


def _acuerdo_json(a):
    return {
        "id": a.id, "tipo": a.tipo, "numero_operacion": a.operacion.numero, "cedula": a.socio.cedula,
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
                   errores=errores)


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
    return jsonify(desde=_f(desde), hasta=_f(hasta), gestiones=[_gestion_json(g) for g in q])


@bp.route("/acuerdos")
@requiere_llave
def acuerdos():
    q = Acuerdo.query
    if request.args.get("estado"):
        q = q.filter_by(estado=request.args["estado"])
    return jsonify(acuerdos=[_acuerdo_json(a) for a in q.order_by(Acuerdo.fecha.desc()).limit(20000)])
