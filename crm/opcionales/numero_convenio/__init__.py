"""Función opcional: número de convenio del socio, visible en su ficha. Cada cambio queda guardado."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ...auth import puede_ver_socio
from ...models import Socio, db
from ...utils import ahora, auditar

bp = Blueprint("numero_convenio", __name__, url_prefix="/convenio", template_folder="templates")


class ConvenioSocio(db.Model):
    """Una fila por cada número registrado: el vigente es el último; los anteriores quedan de historial."""

    __tablename__ = "opc_convenios"
    id = db.Column(db.Integer, primary_key=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    numero = db.Column(db.String(60), nullable=False)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False)
    fecha = db.Column(db.DateTime, default=ahora)

    usuario = db.relationship("User")


def panel_ficha(socio):
    filas = ConvenioSocio.query.filter_by(socio_id=socio.id).order_by(ConvenioSocio.id.desc()).all()
    return render_template("numero_convenio/panel.html", socio=socio, filas=filas)


@bp.route("/<int:socio_id>", methods=["POST"])
@login_required
def guardar(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    numero = (request.form.get("numero") or "").strip()
    if not numero or len(numero) > 60:
        flash("Escriba el número de convenio (hasta 60 caracteres).", "danger")
    else:
        db.session.add(ConvenioSocio(socio_id=socio.id, numero=numero, usuario_id=current_user.id))
        auditar("Número de convenio", f"{socio.cedula}: {numero}")
        db.session.commit()
        flash("Número de convenio guardado.", "success")
    return redirect(url_for("main.ficha", socio_id=socio.id))
