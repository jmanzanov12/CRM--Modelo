"""Función opcional: reporte semanal para el directorio (pantalla y Excel)."""
from datetime import date, datetime, time, timedelta

from flask import Blueprint, render_template, request, url_for
from flask_login import login_required
from sqlalchemy import func

from ... import exportar
from ...auth import rol_requerido
from ...models import Acuerdo, Gestion, Pago, User, db
from ...utils import hoy

bp = Blueprint("reporte_semanal", __name__, url_prefix="/reporte-semanal", template_folder="templates")
ROLES = ("admin", "lider")
MENU = [{"texto": "Reporte semanal", "icono": "bi-calendar-week", "endpoint": "reporte_semanal.ver", "roles": ROLES}]


def datos(lunes):
    """Resumen de lunes a domingo: gestiones, acuerdos y pagos, y las gestiones por responsable."""
    fin = lunes + timedelta(days=7)
    en_semana = (Gestion.fecha >= datetime.combine(lunes, time.min), Gestion.fecha < datetime.combine(fin, time.min))
    total = Gestion.query.filter(*en_semana).count()
    socios = db.session.query(func.count(func.distinct(Gestion.socio_id))).filter(*en_semana).scalar()
    acuerdos, monto = db.session.query(func.count(Acuerdo.id), func.sum(Acuerdo.monto_total)).filter(
        Acuerdo.fecha >= lunes, Acuerdo.fecha < fin, func.coalesce(Acuerdo.estado, "") != "anulado").one()
    pagos, recaudado = db.session.query(func.count(Pago.id), func.sum(Pago.monto)).filter(
        Pago.fecha >= lunes, Pago.fecha < fin).one()
    por_persona = db.session.query(User.nombre, func.count(Gestion.id), func.count(func.distinct(Gestion.socio_id))) \
        .join(Gestion, Gestion.usuario_id == User.id).filter(*en_semana) \
        .group_by(User.id, User.nombre).order_by(func.count(Gestion.id).desc(), User.nombre).all()
    return {"gestiones": total, "socios": socios or 0, "acuerdos": acuerdos, "monto": monto or 0, "pagos": pagos,
            "recaudado": recaudado or 0, "por_persona": por_persona}


@bp.route("/")
@login_required
@rol_requerido(*ROLES)
def ver():
    try:
        dia = date.fromisoformat(request.args.get("semana", ""))
    except ValueError:
        dia = hoy()
    lunes = dia - timedelta(days=dia.weekday())
    d = datos(lunes)
    if request.args.get("exportar"):
        return exportar.libro("reporte_semanal", [
            ("Resumen", ["Semana desde", "Semana hasta", "Gestiones", "Socios gestionados", "Acuerdos",
                         "Monto acordado", "Pagos", "Valor pagado"],
             [[lunes, lunes + timedelta(days=6), d["gestiones"], d["socios"], d["acuerdos"], d["monto"], d["pagos"],
               d["recaudado"]]]),
            ("Por responsable", ["Responsable", "Gestiones", "Socios gestionados"], [list(f) for f in d["por_persona"]])])
    return render_template("reporte_semanal/ver.html", d=d, lunes=lunes, domingo=lunes + timedelta(days=6),
                           anterior=url_for(".ver", semana=lunes - timedelta(days=7)),
                           siguiente=url_for(".ver", semana=lunes + timedelta(days=7)))
