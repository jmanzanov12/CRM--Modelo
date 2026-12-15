"""Pantalla «Validar firma electrónica»: cualquier usuario sube un PDF (estado de cuenta, acta, certificado)
y ve si la firma es válida. El administrador mantiene la lista de entidades de certificación de confianza."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .auth import puede_ver_socio, rol_requerido
from .firmas import ESTADOS, agregar_raices, describir_certificado, quitar_raiz, raices_confianza, validar_pdf
from .models import Socio, db
from .utils import auditar, limpiar_cedula

bp = Blueprint("firma", __name__)


@bp.route("/firma-electronica", methods=["GET", "POST"])
@login_required
def validar():
    resultado, nombre = None, None
    if request.method == "POST":
        archivo = request.files.get("archivo")
        if not archivo or not archivo.filename:
            flash("Seleccione un documento PDF firmado.", "warning")
            return redirect(url_for("firma.validar"))
        if not archivo.filename.lower().endswith(".pdf"):
            flash("Solo se validan firmas en documentos PDF.", "warning")
            return redirect(url_for("firma.validar"))
        datos = archivo.read()
        nombre = archivo.filename
        resultado = validar_pdf(datos)
        auditar("Validación de firma electrónica", f"{nombre}: {resultado['estado']}")
        cedula = limpiar_cedula(request.form.get("cedula") or "")
        if cedula and request.form.get("guardar") == "1":
            socio = Socio.query.filter_by(cedula=cedula).first()
            if not socio or not puede_ver_socio(current_user, socio):
                flash("No se encontró un socio con esa cédula en su cartera; el documento no se guardó.", "warning")
            else:
                from .views import guardar_bytes

                guardar_bytes(datos, nombre, socio.id, None, request.form.get("tipo") or "Documento firmado",
                              "Validado con firma electrónica")
                flash(f"Documento guardado en la ficha de {socio.nombre}.", "success")
        db.session.commit()
    return render_template("firma/validar.html", resultado=resultado, nombre=nombre, ESTADOS=ESTADOS,
                           raices=[describir_certificado(c) for c in raices_confianza()])


@bp.route("/firma-electronica/confianza", methods=["POST"])
@rol_requerido("admin")
def confianza():
    if request.form.get("quitar"):
        quitar_raiz(request.form["quitar"])
        auditar("Firma electrónica", f"Entidad de confianza retirada {request.form['quitar']}")
        db.session.commit()
        flash("Certificado retirado de la lista de confianza.", "info")
        return redirect(url_for("firma.validar") + "#confianza")
    total = 0
    for archivo in request.files.getlist("certificado"):
        if not archivo or not archivo.filename:
            continue
        try:
            agregados = agregar_raices(archivo.read())
        except Exception:
            flash(f"{archivo.filename}: no es un certificado válido (.cer, .crt o .pem).", "danger")
            continue
        total += len(agregados)
        for c in agregados:
            auditar("Firma electrónica", f"Entidad de confianza agregada: {c.subject.human_friendly}"[:500])
    db.session.commit()
    if total:
        flash(f"{total} certificado(s) agregado(s) a la lista de confianza.", "success")
    return redirect(url_for("firma.validar") + "#confianza")
