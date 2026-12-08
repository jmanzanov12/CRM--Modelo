"""Reclamos y denuncias de socios ante el ente de control (SEPS) u otras instancias.

La administración registra el reclamo, adjunta la respuesta y la resolución, y lo califica:
  * FUNDADO: el socio tiene la razón (o la Superintendencia se la dio). El caso queda marcado como
    de negociación especial y, si se indica, solo administración y supervisión pueden gestionarlo.
  * SIN FUNDAMENTO: queda en el historial, pero el caso sigue con la gestión normal.
  * EN TRÁMITE: aún no se califica; se muestra como aviso para que los usuarios tengan cuidado.
Los acuerdos que salen de un reclamo quedan enlazados a él y se identifican en todas las listas.
"""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import exportar
from .auth import rol_requerido
from .models import CALIFICACIONES_RECLAMO, ORIGENES_RECLAMO, Acuerdo, Operacion, Reclamo, Socio, db
from .servicios import registrar_gestion
from .utils import a_fecha, auditar, fecha_txt

bp = Blueprint("reclamos", __name__)

ROLES_RECLAMOS = ("admin", "supervisor")


# --------------------------------------------------------------------------
# Consultas que usan las demás pantallas
# --------------------------------------------------------------------------
def reclamos_abiertos(socio_ids):
    """{socio_id: [reclamos no cerrados]} para marcar los casos en las listas."""
    res = {}
    if not socio_ids:
        return res
    for r in Reclamo.query.filter(Reclamo.socio_id.in_(list(socio_ids)), Reclamo.cerrado.is_(False)) \
            .order_by(Reclamo.fecha.desc()):
        res.setdefault(r.socio_id, []).append(r)
    return res


def reclamo_del_caso(operacion):
    """El reclamo abierto más relevante para una operación (fundado primero), o None."""
    lista = [r for r in reclamos_abiertos([operacion.socio_id]).get(operacion.socio_id, []) if r.afecta(operacion.id)]
    orden = {"fundado": 0, "en_tramite": 1, "infundado": 2}
    return sorted(lista, key=lambda r: orden.get(r.calificacion, 3))[0] if lista else None


def caso_reservado(usuario, operacion):
    """True si el caso tiene un reclamo que reserva la gestión a la administración y el usuario no lo es."""
    if usuario.rol in ROLES_RECLAMOS:
        return False
    r = reclamo_del_caso(operacion)
    return bool(r and r.solo_administracion and r.calificacion != "infundado")


def exigir_no_reservado(operacion):
    if caso_reservado(current_user, operacion):
        raise ValueError("Este caso tiene un reclamo ante el ente de control y solo la administración puede "
                         "gestionarlo. Comuníquese con el administrador.")


# --------------------------------------------------------------------------
# Pantallas
# --------------------------------------------------------------------------
def _filtrar():
    q = Reclamo.query.join(Socio)
    f = request.args
    if f.get("calificacion"):
        q = q.filter(Reclamo.calificacion == f["calificacion"])
    if f.get("estado", "abiertos") == "abiertos":
        q = q.filter(Reclamo.cerrado.is_(False))
    elif f.get("estado") == "cerrados":
        q = q.filter(Reclamo.cerrado.is_(True))
    if f.get("q"):
        patron = f"%{f['q'].strip()}%"
        q = q.filter(db.or_(Socio.cedula.like(patron), Socio.nombre.ilike(patron), Reclamo.numero_tramite.ilike(patron)))
    return q.order_by(Reclamo.fecha.desc(), Reclamo.id.desc())


def _acuerdos_por_reclamo(ids):
    res = {}
    for a in Acuerdo.query.filter(Acuerdo.reclamo_id.in_(ids or [0])).order_by(Acuerdo.fecha.desc()):
        res.setdefault(a.reclamo_id, []).append(a)
    return res


@bp.route("/reclamos")
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def lista():
    reclamos = _filtrar().all()
    todos = Reclamo.query.all()
    conteo = {k: sum(1 for r in todos if r.calificacion == k and not r.cerrado) for k in CALIFICACIONES_RECLAMO}
    conteo["cerrados"] = sum(1 for r in todos if r.cerrado)
    return render_template("reclamos/lista.html", reclamos=reclamos, conteo=conteo, CALIF=CALIFICACIONES_RECLAMO,
                           acuerdos=_acuerdos_por_reclamo([r.id for r in reclamos]))


@bp.route("/reclamos/exportar")
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def exportar_lista():
    reclamos = _filtrar().all()
    acuerdos = _acuerdos_por_reclamo([r.id for r in reclamos])
    filas = [[r.fecha, r.socio.cedula, r.socio.nombre, r.operacion.numero if r.operacion else "Todas", r.tipo_nombre,
              r.origen, r.numero_tramite, r.motivo, r.respuesta, r.resolucion, r.fecha_resolucion,
              r.calificacion_nombre, "Sí" if r.solo_administracion else "No", r.instrucciones,
              "Cerrado" if r.cerrado else "Abierto",
              "; ".join(f"{a.tipo_nombre} {fecha_txt(a.fecha)} ({a.estado})" for a in acuerdos.get(r.id, [])),
              r.usuario.nombre if r.usuario else ""] for r in reclamos]
    return exportar.excel("reclamos", "Reclamos", [
        "Fecha", "Cédula", "Socio", "Operación", "Tipo", "Origen", "N° trámite", "Motivo", "Respuesta de la cooperativa",
        "Resolución", "Fecha resolución", "Calificación", "Solo administración", "Instrucciones", "Estado",
        "Acuerdos derivados", "Registrado por"], filas)


@bp.route("/socio/<int:socio_id>/reclamo", methods=["POST"])
@bp.route("/reclamo/<int:reclamo_id>", methods=["GET", "POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def editar(socio_id=None, reclamo_id=None):
    reclamo = db.get_or_404(Reclamo, reclamo_id) if reclamo_id else Reclamo(socio_id=db.get_or_404(Socio, socio_id).id)
    socio = db.session.get(Socio, reclamo.socio_id)
    if request.method == "GET":
        return render_template("reclamos/form.html", r=reclamo, socio=socio, CALIF=CALIFICACIONES_RECLAMO,
                               ORIGENES=ORIGENES_RECLAMO, operaciones=socio.operaciones.all(),
                               acuerdos=Acuerdo.query.filter_by(reclamo_id=reclamo.id).all())
    f = request.form
    antes = reclamo.calificacion if reclamo_id else None
    op_id = f.get("operacion_id", type=int)
    if op_id and not Operacion.query.filter_by(id=op_id, socio_id=socio.id).first():
        abort(400)
    reclamo.operacion_id = op_id or None
    reclamo.tipo = "denuncia" if f.get("tipo") == "denuncia" else "reclamo"
    reclamo.origen = (f.get("origen") or "").strip()[:80] or None
    reclamo.numero_tramite = (f.get("numero_tramite") or "").strip()[:80] or None
    reclamo.fecha = a_fecha(f.get("fecha")) or reclamo.fecha
    for campo in ("motivo", "respuesta", "resolucion", "instrucciones"):
        setattr(reclamo, campo, (f.get(campo) or "").strip() or None)
    reclamo.fecha_resolucion = a_fecha(f.get("fecha_resolucion"))
    reclamo.calificacion = f.get("calificacion") if f.get("calificacion") in CALIFICACIONES_RECLAMO else "en_tramite"
    reclamo.solo_administracion = bool(f.get("solo_administracion")) and reclamo.calificacion != "infundado"
    reclamo.cerrado = bool(f.get("cerrado"))
    if not reclamo_id:
        reclamo.usuario_id = current_user.id
        db.session.add(reclamo)
    db.session.flush()
    # Deja constancia en el historial del socio
    op = reclamo.operacion or socio.operaciones.filter_by(estado="activa").first() or socio.operaciones.first()
    if op and (not reclamo_id or antes != reclamo.calificacion):
        accion = "registrado" if not reclamo_id else "calificado"
        registrar_gestion(op, current_user, categoria="prejudicial", tipo=f"{reclamo.tipo_nombre} ante ente de control",
                          resultado=reclamo.calificacion_nombre[:100],
                          observacion=f"{reclamo.tipo_nombre} {accion}. {reclamo.origen or ''} "
                                      f"{('Trámite ' + reclamo.numero_tramite) if reclamo.numero_tramite else ''}\n"
                                      f"{reclamo.instrucciones or ''}".strip())
    archivo = request.files.get("archivo")
    if archivo and archivo.filename:
        from .views import _guardar_documento
        try:
            _guardar_documento(archivo, socio.id, reclamo.operacion_id, "Reclamo / resolución SEPS",
                               f"{reclamo.tipo_nombre} {reclamo.numero_tramite or ''}".strip())
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            return redirect(url_for("main.ficha", socio_id=socio.id))
    auditar("Reclamo", f"{socio.cedula}: {reclamo.calificacion_nombre}")
    db.session.commit()
    flash(f"{reclamo.tipo_nombre} guardado: {reclamo.calificacion_nombre}.", "success")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#reclamos")
