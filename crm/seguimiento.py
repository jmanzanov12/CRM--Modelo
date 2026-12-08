"""Seguimiento de casos: una sola lista para ver qué casos tienen acuerdo, cuáles tienen pagos
vencidos o próximos y cuáles no tienen gestión. Cada usuario ve sus casos; el administrador y el
supervisor ven toda la cartera (el jefe de agencia, la de su agencia)."""
from datetime import timedelta

from flask import Blueprint, current_app, render_template, request
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload, selectinload

from . import exportar
from .auth import operaciones_visibles
from .models import Acuerdo, Gestion, Operacion, Socio, User, db
from .utils import hoy

bp = Blueprint("seguimiento", __name__)

VISTAS = {
    "vencidos": "Acuerdos con pagos vencidos",
    "proximos": "Pagos de los próximos 7 días",
    "acuerdos": "Todos con acuerdo vigente",
    "sin_gestion": "Sin gestión reciente",
    "sin_acuerdo": "Sin acuerdo",
    "todos": "Todos los casos",
}


def _casos():
    h = hoy()
    dias_sin = current_app.config["DIAS_SIN_GESTION"]
    q = operaciones_visibles(current_user, Operacion.query.filter(Operacion.estado == "activa")).join(Socio)
    f = request.args
    if f.get("responsable", type=int):
        q = q.filter(Operacion.asignado_a_id == f.get("responsable", type=int))
    if f.get("tipo"):
        q = q.filter(Operacion.tipo_cartera == f["tipo"])
    if f.get("q"):
        patron = f"%{f['q'].strip()}%"
        q = q.filter(db.or_(Socio.cedula.like(patron), Socio.nombre.ilike(patron), Operacion.numero.ilike(patron)))
    ops = q.options(joinedload(Operacion.socio), joinedload(Operacion.asignado_a)).all()
    ids = [o.id for o in ops]
    acuerdos = {}
    for a in Acuerdo.query.filter(Acuerdo.operacion_id.in_(ids or [0]), Acuerdo.estado == "vigente") \
            .options(selectinload(Acuerdo.cuotas)).order_by(Acuerdo.id):
        acuerdos[a.operacion_id] = a
    ultimas = {}
    sub = db.session.query(db.func.max(Gestion.id)).filter(Gestion.operacion_id.in_(ids or [0])) \
        .group_by(Gestion.operacion_id)
    for g in Gestion.query.filter(Gestion.id.in_(sub)):
        ultimas[g.operacion_id] = g
    casos = []
    for op in ops:
        a = acuerdos.get(op.id)
        vencidas = [c for c in a.cuotas if not c.pagada and c.fecha_vencimiento < h] if a else []
        prox = next((c for c in a.cuotas if not c.pagada and c.fecha_vencimiento >= h), None) if a else None
        g = ultimas.get(op.id)
        ref = op.ultima_gestion or op.fecha_asignacion
        dias = (h - ref.date()).days if ref else None
        casos.append({
            "op": op, "socio": op.socio, "acuerdo": a, "vencidas": vencidas,
            "monto_vencido": sum((c.pendiente for c in vencidas), 0), "proxima": prox, "ultima": g,
            "dias_sin_gestion": dias, "sin_gestion": op.ultima_gestion is None or dias is None or dias > dias_sin,
        })
    return casos, h


def _filtrar(casos, vista, h):
    if vista == "vencidos":
        r = [c for c in casos if c["vencidas"]]
        return sorted(r, key=lambda c: c["vencidas"][0].fecha_vencimiento)
    if vista == "proximos":
        r = [c for c in casos if c["proxima"] and c["proxima"].fecha_vencimiento <= h + timedelta(days=7)]
        return sorted(r, key=lambda c: c["proxima"].fecha_vencimiento)
    if vista == "acuerdos":
        return sorted([c for c in casos if c["acuerdo"]],
                      key=lambda c: (c["proxima"].fecha_vencimiento if c["proxima"] else h + timedelta(days=9999)))
    if vista == "sin_gestion":
        return sorted([c for c in casos if c["sin_gestion"]], key=lambda c: -(c["dias_sin_gestion"] or 99999))
    if vista == "sin_acuerdo":
        return sorted([c for c in casos if not c["acuerdo"]], key=lambda c: -(c["op"].dias_mora or 0))
    return sorted(casos, key=lambda c: -(c["op"].dias_mora or 0))


@bp.route("/seguimiento")
@login_required
def lista():
    vista = request.args.get("vista", "vencidos")
    if vista not in VISTAS:
        vista = "vencidos"
    casos, h = _casos()
    conteos = {k: len(_filtrar(casos, k, h)) for k in VISTAS}
    filas = _filtrar(casos, vista, h)
    pagina = max(request.args.get("page", 1, type=int), 1)
    por_pagina = 50
    total_paginas = max((len(filas) + por_pagina - 1) // por_pagina, 1)
    usuarios = User.query.filter(User.activo.is_(True), User.recibe_cartera != "ninguna").order_by(User.nombre).all() \
        if current_user.rol in ("admin", "supervisor", "jefe_agencia") else []
    return render_template("seguimiento.html", vista=vista, VISTAS=VISTAS, conteos=conteos,
                           filas=filas[(pagina - 1) * por_pagina: pagina * por_pagina], total=len(filas),
                           pagina=pagina, total_paginas=total_paginas, usuarios=usuarios,
                           dias_sin=current_app.config["DIAS_SIN_GESTION"])


@bp.route("/seguimiento/exportar")
@login_required
def exportar_lista():
    vista = request.args.get("vista", "todos")
    casos, h = _casos()
    filas = []
    for c in _filtrar(casos, vista if vista in VISTAS else "todos", h):
        op, a, prox, g = c["op"], c["acuerdo"], c["proxima"], c["ultima"]
        filas.append([
            c["socio"].cedula, c["socio"].nombre, op.numero, op.tipo_nombre, op.saldo_total, op.dias_mora,
            op.estado_procesal, op.asignado_a.nombre if op.asignado_a else "",
            a.tipo_nombre if a else "", a.monto_total if a else None, a.total_pagado if a else None,
            len(c["vencidas"]), c["monto_vencido"] or None,
            prox.fecha_vencimiento if prox else None, prox.pendiente if prox else None,
            g.fecha if g else None, (g.tipo + (f" · {g.resultado}" if g.resultado else "")) if g else "",
            c["dias_sin_gestion"], g.fecha_proxima_accion if g else None, g.proxima_accion if g else "",
            c["socio"].celular,
        ])
    return exportar.excel(f"seguimiento_{vista}", VISTAS.get(vista, "Seguimiento")[:31], [
        "Cédula", "Socio", "Operación", "Cartera", "Saldo", "Días mora", "Estado procesal", "Responsable",
        "Acuerdo", "Monto acuerdo", "Pagado", "Pagos vencidos", "Monto vencido", "Próximo pago", "Valor próximo pago",
        "Última gestión", "Detalle última gestión", "Días sin gestión", "Próxima acción", "Detalle próxima acción",
        "Celular",
    ], filas)
