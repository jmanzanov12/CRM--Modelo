"""Modelos de actas, acuerdos, notificaciones y correos al socio, con campos automáticos."""
import os
import uuid

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file,
                   send_from_directory, url_for)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from .auth import puede_ver_operacion, puede_ver_socio, rol_requerido
from .documentos import (CAMPOS, CAMPOS_A_PEDIR, campos_a_pedir, campos_desconocidos, componer_correo, ejemplo_word, enviar_al_socio,
                         generar_documento, modelos_para, ruta_modelo)
from .models import TIPOS_CARTERA, TIPOS_MODELO, Acuerdo, Operacion, Plantilla, Socio, db
from .utils import auditar

bp = Blueprint("modelos", __name__)


def _op(op_id):
    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        abort(403)
    return op


@bp.route("/modelos")
@login_required
def lista():
    modelos = Plantilla.query.order_by(Plantilla.activo.desc(), Plantilla.tipo, Plantilla.nombre).all()
    return render_template("modelos/lista.html", modelos=modelos, TIPOS_MODELO=TIPOS_MODELO,
                           puede_editar=current_user.rol in ("admin", "supervisor"))


@bp.route("/modelos/nuevo", methods=["GET", "POST"])
@bp.route("/modelos/<int:modelo_id>", methods=["GET", "POST"])
@login_required
@rol_requerido("admin", "supervisor")
def editar(modelo_id=None):
    modelo = db.get_or_404(Plantilla, modelo_id) if modelo_id else Plantilla(tipo=request.args.get("tipo", "acta"),
                                                                              cartera="todas")
    if request.method == "POST":
        f = request.form
        modelo.nombre = (f.get("nombre") or "").strip()[:150]
        modelo.tipo = f.get("tipo") if f.get("tipo") in TIPOS_MODELO else "notificacion"
        modelo.cartera = f.get("cartera") if f.get("cartera") in ("judicial", "extrajudicial") else "todas"
        modelo.asunto = (f.get("asunto") or "").strip()[:200] or None
        modelo.contenido = f.get("contenido") or ""
        archivo = request.files.get("archivo")
        error = None
        if not modelo.nombre:
            error = "Escriba un nombre para el modelo."
        elif archivo and archivo.filename:
            if not archivo.filename.lower().endswith(".docx"):
                error = "El modelo Word debe ser un archivo .docx (en Word: Guardar como → Documento de Word)."
            else:
                carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_modelos")
                os.makedirs(carpeta, exist_ok=True)
                interno = f"{uuid.uuid4().hex}.docx"
                archivo.save(os.path.join(carpeta, interno))
                try:
                    from docx import Document as Docx
                    texto = "\n".join(p.text for p in Docx(os.path.join(carpeta, interno)).paragraphs)
                except Exception:
                    os.remove(os.path.join(carpeta, interno))
                    error = "No se pudo abrir el archivo Word. Verifique que sea un .docx válido."
                else:
                    modelo.archivo, modelo.nombre_archivo = interno, secure_filename(archivo.filename) or "modelo.docx"
                    if not modelo.contenido.strip():
                        modelo.contenido = texto
        if f.get("quitar_word") and not (archivo and archivo.filename):
            modelo.archivo = modelo.nombre_archivo = None
        if modelo.tipo == "correo" and modelo.archivo:
            error = error or "Los correos al socio se escriben como texto; quite el archivo Word."
        if not error and not modelo.archivo and not modelo.contenido.strip():
            error = "Escriba el texto del modelo o suba un archivo Word."
        if error:
            db.session.rollback()
            flash(error, "danger")
        else:
            db.session.add(modelo)
            auditar("Modelo de documento", f"{'Editó' if modelo_id else 'Creó'} «{modelo.nombre}»")
            db.session.commit()
            desconocidos = campos_desconocidos((modelo.asunto or "") + modelo.contenido)
            if desconocidos and modelo.es_correo:
                flash("Modelo guardado, pero estos campos no existen y quedarán sin llenar: "
                      + ", ".join("{{" + c + "}}" for c in desconocidos), "warning")
            elif desconocidos:
                flash("Modelo guardado. Estos campos no están en la base y se pedirán al generar el documento: "
                      + ", ".join("{{" + c + "}}" for c in desconocidos), "info")
            else:
                flash("Modelo guardado.", "success")
            return redirect(url_for("modelos.lista"))
    return render_template("modelos/form.html", modelo=modelo, CAMPOS=CAMPOS, TIPOS_MODELO=TIPOS_MODELO,
                           CAMPOS_A_PEDIR=CAMPOS_A_PEDIR)


@bp.route("/modelos/<int:modelo_id>/estado", methods=["POST"])
@login_required
@rol_requerido("admin", "supervisor")
def cambiar_estado(modelo_id):
    modelo = db.get_or_404(Plantilla, modelo_id)
    modelo.activo = not modelo.activo
    db.session.commit()
    flash(f"Modelo «{modelo.nombre}» {'activado' if modelo.activo else 'desactivado'}.", "info")
    return redirect(url_for("modelos.lista"))


@bp.route("/modelos/<int:modelo_id>/word")
@login_required
def descargar_word(modelo_id):
    """Descarga el modelo en Word para editarlo (el original subido o uno hecho con el texto)."""
    modelo = db.get_or_404(Plantilla, modelo_id)
    if modelo.archivo:
        return send_from_directory(os.path.dirname(ruta_modelo(modelo)), modelo.archivo, as_attachment=True,
                                   download_name=modelo.nombre_archivo or "modelo.docx")
    return send_file(ejemplo_word(modelo), as_attachment=True, download_name=f"{secure_filename(modelo.nombre)}.docx",
                     mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@bp.route("/operacion/<int:op_id>/generar", methods=["GET", "POST"])
@login_required
def generar(op_id):
    """Genera el documento (acta, acuerdo o notificación) con los datos del caso y lo descarga.
    Si el modelo tiene campos que no están en la base (antecedentes, estado civil…), primero los pide."""
    op = _op(op_id)
    v = request.values
    modelo = db.get_or_404(Plantilla, v.get("modelo_id", type=int))
    acuerdo = None
    if v.get("acuerdo_id", type=int):
        acuerdo = db.get_or_404(Acuerdo, v.get("acuerdo_id", type=int))
        if acuerdo.operacion_id != op.id:
            abort(400)
    pedir = campos_a_pedir(modelo)
    if pedir and not v.get("completado"):
        return render_template("modelos/generar.html", op=op, modelo=modelo, acuerdo=acuerdo, pedir=pedir)
    extra = {clave: request.form.get(f"campo_{clave}", "") for clave, *_ in pedir}
    doc = generar_documento(modelo, op, current_user, acuerdo=acuerdo, extra=extra)
    db.session.commit()
    if pedir:  # viene del formulario: vuelve a la ficha y descarga allí
        flash(f"Documento «{doc.nombre_original}» generado y guardado en Documentos.", "success")
        return redirect(url_for("main.ficha", socio_id=op.socio_id, descargar_doc=doc.id) + "#documentos")
    return redirect(url_for("main.ver_documento", doc_id=doc.id, descargar=1))


@bp.route("/socio/<int:socio_id>/correo", methods=["GET", "POST"])
@login_required
def correo_socio(socio_id):
    """Redactar y enviar un correo preventivo o de cobranza al socio, a partir de un modelo."""
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    ops = [o for o in socio.operaciones.order_by(Operacion.estado, Operacion.numero) if puede_ver_operacion(current_user, o)]
    if not ops:
        abort(403)
    op = next((o for o in ops if o.id == request.values.get("operacion_id", type=int)), ops[0])
    modelos = modelos_para(op.tipo_cartera, ["correo"])
    from .reclamos import caso_reservado, reclamo_del_caso

    reclamo = reclamo_del_caso(op)
    if request.method == "POST" and caso_reservado(current_user, op):
        flash("Este caso tiene un reclamo ante el ente de control: solo la administración puede contactar al socio.",
              "danger")
        return redirect(url_for("main.ficha", socio_id=socio.id))
    if request.method == "POST":
        para = (request.form.get("para") or "").strip()
        asunto = (request.form.get("asunto") or "").strip()
        cuerpo = (request.form.get("cuerpo") or "").strip()
        if not para or "@" not in para:
            flash("Escriba un correo válido del socio.", "danger")
        elif not asunto or not cuerpo:
            flash("Escriba el asunto y el mensaje.", "danger")
        else:
            if request.form.get("guardar_email") and para != socio.email:
                socio.email = para
            reg = enviar_al_socio(op, asunto, cuerpo, current_user, para=para)
            db.session.commit()
            if reg.estado == "enviado":
                flash(f"Correo enviado a {para} y registrado en el historial.", "success")
                return redirect(url_for("main.ficha", socio_id=socio.id) + "#historial")
            flash("No se pudo enviar: " + (reg.detalle or reg.estado), "danger")
        modelo, asunto_v, cuerpo_v, para_v = None, asunto, cuerpo, para
    else:
        modelo = next((m for m in modelos if m.id == request.args.get("modelo_id", type=int)), modelos[0] if modelos else None)
        asunto_v, cuerpo_v = componer_correo(modelo, op, current_user) if modelo else ("", "")
        para_v = socio.email or ""
    return render_template("modelos/correo.html", socio=socio, ops=ops, op=op, modelos=modelos, modelo=modelo,
                           asunto=asunto_v, cuerpo=cuerpo_v, para=para_v, reclamo=reclamo)
