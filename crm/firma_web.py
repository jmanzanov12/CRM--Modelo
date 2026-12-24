"""Pantalla «Validar firma electrónica»: cualquier usuario sube un PDF (estado de cuenta, acta, certificado)
y ve si la firma es válida. El administrador mantiene la lista de entidades de certificación de confianza."""
import json
import os
import re
import uuid

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .auth import operaciones_visibles, puede_ver_socio, rol_requerido
from .firmas import ESTADOS, agregar_raices, describir_certificado, quitar_raiz, raices_confianza, validar_pdf
from .models import Catalogo, Operacion, Socio, db
from .servicios import registrar_gestion
from .utils import auditar, limpiar_cedula

bp = Blueprint("firma", __name__)


TIPO_GESTION_RESPALDO = "Documento de respaldo"


def _carpeta_por_asignar():
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_por_asignar")
    os.makedirs(carpeta, exist_ok=True)
    return carpeta


def _pendiente(token):
    """Documento validado que aún no se asigna a un socio (solo lo ve quien lo subió)."""
    if not token or not re.fullmatch(r"[0-9a-f]{32}", token):
        abort(404)
    carpeta = _carpeta_por_asignar()
    ruta_pdf, ruta_json = os.path.join(carpeta, f"{token}.pdf"), os.path.join(carpeta, f"{token}.json")
    if not os.path.exists(ruta_json):
        return None, None, None
    with open(ruta_json, encoding="utf-8") as fh:
        meta = json.load(fh)
    if meta.get("usuario_id") != current_user.id:
        abort(403)
    return meta, ruta_pdf, ruta_json


def _buscar_socios(texto):
    """Socios visibles para el usuario por cédula exacta o por nombre (máximo 20)."""
    texto = (texto or "").strip()
    if not texto:
        return []
    cedula = limpiar_cedula(texto)
    if cedula and cedula.isdigit():
        q = Socio.query.filter(Socio.cedula == cedula)
    else:
        q = Socio.query
        for palabra in texto.split()[:6]:
            q = q.filter(Socio.nombre.ilike(f"%{palabra}%"))
    return [s for s in q.order_by(Socio.nombre).limit(60) if puede_ver_socio(current_user, s)][:20]


@bp.route("/firma-electronica", methods=["GET", "POST"])
@login_required
def validar():
    resultado, nombre, token = None, None, None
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
        # Se guarda aparte hasta que el usuario elija a qué socio pertenece (pasa a su ficha y a su historial).
        token = uuid.uuid4().hex
        carpeta = _carpeta_por_asignar()
        with open(os.path.join(carpeta, f"{token}.pdf"), "wb") as fh:
            fh.write(datos)
        with open(os.path.join(carpeta, f"{token}.json"), "w", encoding="utf-8") as fh:
            json.dump({"usuario_id": current_user.id, "nombre": nombre, "estado": resultado["estado"],
                       "resumen": resultado.get("resumen", ""),
                       "firmantes": [f.get("nombre") for f in resultado.get("firmas", []) if f.get("nombre")]},
                      fh, ensure_ascii=False)
        db.session.commit()
    return render_template("firma/validar.html", resultado=resultado, nombre=nombre, token=token, ESTADOS=ESTADOS,
                           raices=[describir_certificado(c) for c in raices_confianza()])


@bp.route("/firma-electronica/asignar/<token>", methods=["GET", "POST"])
@login_required
def asignar(token):
    """Después de validar: elegir el socio (por cédula o nombre) y la operación; el documento queda en su ficha
    y se registra en su historial de gestión como «Documento de respaldo»."""
    meta, ruta_pdf, ruta_json = _pendiente(token)
    if meta is None:
        flash("Ese documento ya se asignó o venció. Valídelo de nuevo.", "warning")
        return redirect(url_for("firma.validar"))
    busqueda = request.values.get("q", "")
    socio = db.session.get(Socio, request.values.get("socio_id", type=int) or 0)
    if socio and not puede_ver_socio(current_user, socio):
        abort(403)
    operaciones = (operaciones_visibles(current_user, Operacion.query.filter_by(socio_id=socio.id))
                   .order_by(Operacion.estado, Operacion.id).all() if socio else [])
    if request.method == "POST" and socio:
        op = next((o for o in operaciones if o.id == request.form.get("operacion_id", type=int)), None)
        if not op:
            flash("Elija la operación a la que corresponde el documento.", "warning")
        else:
            from .views import guardar_bytes

            tipo = (request.form.get("tipo") or "Documento firmado").strip()[:80]
            observacion = (request.form.get("observacion") or "").strip()
            estado = ESTADOS.get(meta["estado"], ESTADOS["error"])[0]
            with open(ruta_pdf, "rb") as fh:
                datos = fh.read()
            doc = guardar_bytes(datos, meta["nombre"], socio.id, op.id, tipo, f"Validado con firma electrónica: {estado}")
            firmantes = ", ".join(meta.get("firmantes") or []) or "sin firmantes identificados"
            registrar_gestion(op, current_user, categoria="judicial" if op.tipo_cartera == "judicial" else "prejudicial",
                              tipo=TIPO_GESTION_RESPALDO, resultado=f"{tipo} · {estado}"[:100],
                              observacion=(f"Documento «{meta['nombre']}» agregado como respaldo. Firma electrónica: "
                                           f"{estado} ({firmantes}). " + observacion).strip(),
                              origen="web")
            auditar("Documento validado asignado", f"{meta['nombre']} → {socio.cedula} op {op.numero}")
            db.session.commit()
            for ruta in (ruta_pdf, ruta_json):
                if os.path.exists(ruta):
                    os.remove(ruta)
            flash(f"Documento guardado en la ficha de {socio.nombre} y registrado en su historial de gestión.",
                  "success")
            return redirect(url_for("main.ficha", socio_id=socio.id))
    return render_template("firma/asignar.html", meta=meta, token=token, busqueda=busqueda,
                           socios=[] if socio else _buscar_socios(busqueda), socio=socio, operaciones=operaciones,
                           ESTADOS=ESTADOS, tipos_documento=Catalogo.valores("tipo_documento"))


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
