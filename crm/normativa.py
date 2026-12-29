"""Cumplimiento normativo: reglas de contacto, medios autorizados por el socio e informe de gestiones
para responder a la Superintendencia de Economía Popular y Solidaria (SEPS) u otra autoridad."""
import io

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from . import exportar, historial, normas
from .auth import puede_ver_socio, rol_requerido
from .cumplimiento import (DIAS_SEMANA, INICIATIVA_SOCIO, INTERLOCUTORES, MARCO_NORMATIVO, MEDIOS, POR_DEFECTO,
                           evaluar_historial, feriados_sugeridos, medio_de, medios_bloqueados, reglas)
from .models import (ROLES, Acuerdo, Configuracion, Documento, Gestion, HistorialAsignacion, Operacion, Pago, Reclamo,
                     Socio, db)
from .utils import ahora, auditar, dinero, fecha_txt

bp = Blueprint("normativa", __name__)


# --------------------------------------------------------------------------
# Configuración de las reglas de contacto (administrador)
# --------------------------------------------------------------------------
@bp.route("/admin/cumplimiento", methods=["GET", "POST"])
@rol_requerido("admin")
def configurar():
    if request.method == "POST":
        if request.form.get("accion") == "sugeridos":
            anio = request.form.get("anio", type=int) or ahora().year
            actuales = reglas()["feriados"]
            nuevos = {**{f: d for f, d in feriados_sugeridos(anio).items()}, **actuales}
            _guardar("cumplimiento_feriados", "\n".join(f"{f.isoformat()} {d}" for f, d in sorted(nuevos.items())))
            auditar("Cumplimiento normativo", f"Feriados sugeridos de {anio} agregados")
            db.session.commit()
            flash(f"Se agregaron los feriados nacionales de {anio} en su fecha original. Revise los que el "
                  "Gobierno haya trasladado por decreto.", "success")
            return redirect(url_for("normativa.configurar"))
        dias = [d for d in request.form.getlist("dias") if d.isdigit() and 0 <= int(d) <= 6]
        if not dias:
            flash("Seleccione al menos un día permitido.", "danger")
            return redirect(url_for("normativa.configurar"))
        desde, hasta = request.form.get("desde") or "07:00", request.form.get("hasta") or "20:00"
        if desde >= hasta:
            flash("La hora de inicio debe ser anterior a la de fin.", "danger")
            return redirect(url_for("normativa.configurar"))
        norma = normas.vigente("contacto")
        if norma:
            v = norma["valor"]
            if ({int(d) for d in dias} - set(v["dias"]) or desde < v["desde"] or hasta > v["hasta"]
                    or (request.form.get("maximo", type=int) or 1) > v["maximo"]):
                flash("Sus reglas pueden ser más estrictas que la norma vigente, pero no más amplias: "
                      + normas.resumen("contacto", v) + ".", "danger")
                return redirect(url_for("normativa.configurar"))
        _guardar("cumplimiento_dias", ",".join(sorted(set(dias))))
        _guardar("cumplimiento_desde", desde)
        _guardar("cumplimiento_hasta", hasta)
        _guardar("cumplimiento_maximo_diario", str(max(1, request.form.get("maximo", type=int) or 1)))
        _guardar("cumplimiento_modo", "avisar" if request.form.get("modo") == "avisar" else "bloquear")
        _guardar("cumplimiento_feriados", (request.form.get("feriados") or "").strip())
        _guardar("doble_factor_obligatorio", "1" if request.form.get("doble_factor_obligatorio") else "0")
        auditar("Cumplimiento normativo", f"Reglas de contacto: días {','.join(dias)}, {desde}-{hasta}, "
                                          f"máximo {request.form.get('maximo')}, modo {request.form.get('modo')}")
        db.session.commit()
        flash("Reglas de contacto guardadas.", "success")
        return redirect(url_for("normativa.configurar"))
    fila_2f = db.session.get(Configuracion, "doble_factor_obligatorio")
    return render_template("normativa/configurar.html", doble_factor_obligatorio=bool(fila_2f and fila_2f.valor == "1"),
                           norma_contacto=normas.vigente("contacto"), resumen_norma=normas.resumen,
                           r=reglas(), DIAS_SEMANA=DIAS_SEMANA, MARCO=MARCO_NORMATIVO,
                           por_defecto=POR_DEFECTO, anio=ahora().year)


def _guardar(clave, valor):
    reg = db.session.get(Configuracion, clave) or Configuracion(clave=clave)
    reg.valor = valor
    db.session.add(reg)


# --------------------------------------------------------------------------
# Medios por los que el socio pidió no ser contactado
# --------------------------------------------------------------------------
@bp.route("/socio/<int:socio_id>/medios", methods=["POST"])
@login_required
def medios(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    antes = medios_bloqueados(socio)
    ahora_bloq = {m for m in request.form.getlist("no_contactar") if m in MEDIOS}
    if antes != ahora_bloq:
        socio.no_contactar = ",".join(sorted(ahora_bloq)) or None
        cambios = [f"no contactar por {MEDIOS[m].lower()}" for m in sorted(ahora_bloq - antes)]
        cambios += [f"vuelve a autorizar {MEDIOS[m].lower()}" for m in sorted(antes - ahora_bloq)]
        motivo = (request.form.get("motivo") or "").strip()[:200]
        detalle = f"{socio.cedula}: " + "; ".join(cambios) + (f". Motivo: {motivo}" if motivo else "")
        auditar("Medios de contacto del socio", detalle)
        db.session.commit()
        flash("Medios de contacto actualizados. " + "; ".join(cambios).capitalize() + ".", "success")
    return redirect(url_for("main.ficha", socio_id=socio.id))


# --------------------------------------------------------------------------
# Informe de gestiones para la SEPS
# --------------------------------------------------------------------------
def datos_informe(socio, desde=None, hasta=None):
    """Datos del informe. Con periodo, las gestiones, acuerdos, pagos, reclamos y documentos son solo los de esas
    fechas; los de otras fechas van aparte en `antecedentes`. Sin periodo sale el historial completo."""
    gestiones = Gestion.query.filter_by(socio_id=socio.id).order_by(Gestion.fecha, Gestion.id).all()
    evaluacion = evaluar_historial(gestiones)
    if desde:
        gestiones = [g for g in gestiones if (g.fecha_contacto or g.fecha).date() >= desde]
    if hasta:
        gestiones = [g for g in gestiones if (g.fecha_contacto or g.fecha).date() <= hasta]
    ops = Operacion.query.filter_by(socio_id=socio.id).order_by(Operacion.numero).all()
    ids = [o.id for o in ops]
    asignaciones = HistorialAsignacion.query.filter(HistorialAsignacion.operacion_id.in_(ids or [0])) \
        .order_by(HistorialAsignacion.fecha).all()
    filas = []
    resumen = {"total": len(gestiones), "contactos": 0, "observadas": 0, "terceros": 0, "iniciativa": 0, "automaticas": 0,
               "por_medio": {}}
    for g in gestiones:
        medio = g.medio or medio_de(g.tipo)
        problemas = list(evaluacion.get(g.id, []))
        if g.cumplimiento and g.cumplimiento != INICIATIVA_SOCIO and g.cumplimiento not in problemas:
            problemas.append(g.cumplimiento)
        if medio and g.categoria != "judicial":
            resumen["contactos"] += 1
            resumen["por_medio"][medio] = resumen["por_medio"].get(medio, 0) + 1
        if problemas:
            resumen["observadas"] += 1
        if g.automatica:
            resumen["automaticas"] += 1
        if g.interlocutor == "tercero":
            resumen["terceros"] += 1
        if g.cumplimiento == INICIATIVA_SOCIO:
            resumen["iniciativa"] += 1
        filas.append({
            "g": g, "momento": g.fecha_contacto or g.fecha, "registro": g.fecha,
            "medio": MEDIOS.get(medio, "—") if g.categoria != "judicial" else "Actuación judicial",
            "interlocutor": INTERLOCUTORES.get(g.interlocutor, "No registrado" if medio else "—"),
            "responsable": g.usuario.nombre if g.usuario else "",
            "rol": ROLES.get(g.usuario.rol, "") if g.usuario else "",
            "operacion": g.operacion.numero if g.operacion else "", "realizada": g.realizada_por,
            "cumple": "Contacto iniciado por el socio" if g.cumplimiento == INICIATIVA_SOCIO
            else ("Observación: " + " ".join(problemas) if problemas else ("Dentro de la norma" if medio else "—")),
        })
    listas = {
        "acuerdos": Acuerdo.query.filter_by(socio_id=socio.id).order_by(Acuerdo.fecha).all(),
        "pagos": Pago.query.filter_by(socio_id=socio.id).order_by(Pago.fecha).all(),
        "reclamos": Reclamo.query.filter_by(socio_id=socio.id).order_by(Reclamo.fecha).all(),
        "documentos": Documento.query.filter_by(socio_id=socio.id).order_by(Documento.fecha).all(),
    }
    antecedentes = {k: [] for k in listas}
    if desde or hasta:
        antecedentes = {k: [x for x in v if not historial.en_periodo(x.fecha, desde, hasta)] for k, v in listas.items()}
        listas = {k: [x for x in v if historial.en_periodo(x.fecha, desde, hasta)] for k, v in listas.items()}
    return {
        **listas, "antecedentes": antecedentes,
        "socio": socio, "operaciones": ops, "filas": filas, "asignaciones": asignaciones, "resumen": resumen,
        "bloqueados": [MEDIOS[m] for m in sorted(medios_bloqueados(socio))],
        "reglas": reglas(), "desde": desde, "hasta": hasta, "emitido": ahora(),
    }


@bp.route("/socio/<int:socio_id>/informe-seps")
@rol_requerido("admin", "lider")
def informe(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    try:
        desde, hasta = historial.leer_periodo(request.args)
    except ValueError as exc:
        # Nunca se emite con otro periodo distinto del pedido
        flash(f"No se generó el informe SEPS. {exc}", "danger")
        return redirect(url_for("main.ficha", socio_id=socio.id))
    d = datos_informe(socio, desde, hasta)
    formato = request.args.get("formato", "docx")
    auditar("Informe de gestiones para la SEPS", f"{socio.cedula} {socio.nombre} ({formato}) · {historial.nombre_periodo(desde, hasta)}")
    db.session.commit()
    if formato == "xlsx":
        return _informe_excel(d)
    return send_file(_informe_word(d), as_attachment=True,
                     download_name=f"{_nombre_archivo(d)}_{ahora():%Y%m%d}.docx",
                     mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


def _nombre_archivo(d):
    partes = [f"{f:%Y-%m-%d}" for f in (d["desde"], d["hasta"]) if f]
    if len(partes) == 2 and partes[0] == partes[1]:
        partes.pop()
    return f"informe_gestiones_{d['socio'].cedula}_" + ("_a_".join(partes) or "historial_completo")


def _informe_excel(d):
    s = d["socio"]
    gest = [[f["momento"], f["registro"], f["operacion"], f["g"].categoria, f["g"].tipo, f["medio"], f["interlocutor"],
             f["g"].contacto, f["g"].resultado, f["g"].estado_procesal, f["g"].observacion, f["responsable"], f["rol"],
             f["g"].origen or "web", f["cumple"], f["realizada"]] for f in d["filas"]]
    asig = [[a.fecha, a.operacion.numero if a.operacion else "", a.anterior.nombre if a.anterior else "",
             a.nuevo.nombre if a.nuevo else "", a.motivo] for a in d["asignaciones"]]
    def acu(lista):
        return [[a.fecha, a.operacion.numero if a.operacion else "", a.tipo_nombre, a.monto_total, a.deuda_original,
                 a.valor_condonado, a.motivo_condonacion, a.estado, a.usuario.nombre if a.usuario else ""] for a in lista]

    def pag(lista):
        return [[p.fecha, p.operacion.numero if p.operacion else "", p.monto, p.origen, p.referencia] for p in lista]

    def rec(lista):
        return [[r.fecha, r.tipo_nombre, r.origen, r.numero_tramite, r.motivo, r.calificacion, r.resolucion] for r in lista]

    res, ant = d["resumen"], d["antecedentes"]
    cab_acu = ["Fecha", "Operación", "Tipo", "Monto", "Deuda reconocida", "Condonado", "Motivo", "Estado", "Registró"]
    cab_pag = ["Fecha", "Operación", "Valor", "Origen", "Referencia"]
    cab_rec = ["Fecha", "Tipo", "Ante", "N.º trámite", "Motivo", "Calificación", "Resolución"]
    hojas = [
        ("Informe", ["Informe de gestiones de cobranza", ""], [
            ["Socio", s.nombre], ["Cédula / RUC", s.cedula], ["Periodo", historial.nombre_periodo(d["desde"], d["hasta"])],
            ["Emitido", d["emitido"]], ["Emitido por", current_user.nombre], ["Gestiones del periodo", res["total"]],
            ["Hechas por una persona", res["total"] - res["automaticas"]], ["Automáticas (CRM)", res["automaticas"]],
            ["Con observación de cumplimiento", res["observadas"]]]),
        ("Gestiones", ["Fecha y hora del contacto", "Registrado", "Operación", "Categoría", "Tipo", "Medio",
                       "Con quién", "Contacto", "Resultado", "Etapa procesal", "Observación", "Responsable", "Rol",
                       "Origen", "Cumplimiento de la norma", "Realizada por"], gest),
        ("Responsables", ["Fecha", "Operación", "Anterior", "Nuevo", "Motivo"], asig),
        ("Acuerdos", cab_acu, acu(d["acuerdos"])),
        ("Pagos", cab_pag, pag(d["pagos"])),
        ("Reclamos", cab_rec, rec(d["reclamos"])),
    ]
    if d["desde"] or d["hasta"]:
        hojas += [("Antecedentes acuerdos", cab_acu, acu(ant["acuerdos"])), ("Antecedentes pagos", cab_pag, pag(ant["pagos"])),
                  ("Antecedentes reclamos", cab_rec, rec(ant["reclamos"]))]
    return exportar.libro(_nombre_archivo(d), hojas)


NAVY = RGBColor(0x0E, 0x1B, 0x2E)


def _informe_word(d):
    s, cfg = d["socio"], Configuracion.valores()
    institucion = cfg.get("institucion") or current_app.config.get("NOMBRE_INSTITUCION", "")
    doc = Document()
    for sec in doc.sections:
        sec.left_margin = sec.right_margin = Cm(2)
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    estilo = doc.styles["Normal"]
    estilo.font.name, estilo.font.size = "Calibri", Pt(10)
    for nivel in (1, 2, 3):
        doc.styles[f"Heading {nivel}"].font.color.rgb = NAVY
    logo = _ruta_logo()
    if logo:
        doc.sections[0].header.paragraphs[0].add_run().add_picture(logo, height=Cm(1.4))
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(institucion.upper())
    r.bold, r.font.size = True, Pt(13)
    t = doc.add_heading("Informe de gestiones de cobranza del socio", level=1)
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    periodo = "Todo el historial (gestión histórica y actual)"
    con_periodo = bool(d["desde"] or d["hasta"])
    if con_periodo:
        periodo = historial.nombre_periodo(d["desde"], d["hasta"])
        if d["desde"] and d["hasta"] and d["desde"] != d["hasta"] and not periodo.startswith("Del"):  # un mes: se escriben también sus fechas
            periodo += f" (del {fecha_txt(d['desde'])} al {fecha_txt(d['hasta'])})"
    _tabla(doc, [["Socio", s.nombre], ["Cédula / RUC", s.cedula], ["Período del informe", periodo],
                 ["Fecha de emisión", d["emitido"].strftime("%d/%m/%Y %H:%M")],
                 ["Emitido por", f"{current_user.nombre} ({ROLES.get(current_user.rol, current_user.rol)})"]],
           encabezado=False)

    doc.add_heading("1. Marco normativo aplicado", level=2)
    for ley, texto in MARCO_NORMATIVO:
        p = doc.add_paragraph(style="List Bullet")
        p.add_run(ley + ": ").bold = True
        p.add_run(texto)
    r = d["reglas"]
    dias = ", ".join(DIAS_SEMANA[i].lower() for i in sorted(r["dias"]))
    doc.add_paragraph(f"Reglas de contacto configuradas en el sistema a la fecha del informe: {dias}, de "
                      f"{r['desde']:%H:%M} a {r['hasta']:%H:%M}, excepto feriados; máximo {r['maximo']} gestión(es) "
                      f"diaria(s) por medio y por socio; contacto solo con el titular, codeudor o garante. El sistema "
                      f"{'impide' if r['modo'] == 'bloquear' else 'advierte y exige justificación para'} registrar "
                      "gestiones fuera de estas reglas. Las gestiones no se pueden modificar ni eliminar.")

    doc.add_heading("2. Resumen de cumplimiento", level=2)
    res = d["resumen"]
    por_medio = ", ".join(f"{MEDIOS[m].lower()}: {n}" for m, n in sorted(res["por_medio"].items())) or "ninguno"
    _tabla(doc, [
        ["Gestiones registradas en el período", str(res["total"])],
        ["Hechas por una persona / automáticas del sistema", f"{res['total'] - res['automaticas']} / {res['automaticas']}"],
        ["Contactos de cobranza (por medio)", f"{res['contactos']} ({por_medio})"],
        ["Contactos iniciados por el socio", str(res["iniciativa"])],
        ["Gestiones con observación de cumplimiento", str(res["observadas"])],
        ["Gestiones en las que se habló con un tercero", str(res["terceros"])],
        ["Medios por los que el socio pidió no ser contactado", ", ".join(d["bloqueados"]) or "Ninguno registrado"],
    ], encabezado=False)

    doc.add_heading("3. Operaciones (saldos a la fecha de emisión)", level=2)
    _tabla(doc, [["Operación", "Producto", "Cartera", "Saldo", "Días de mora", "Estado", "Juicio", "Responsable actual"]] + [
        [o.numero, o.producto or "", o.tipo_nombre, dinero(o.saldo_total), str(o.dias_mora or 0), o.estado,
         " ".join(x for x in (o.numero_juicio, o.estado_procesal) if x), o.asignado_a.nombre if o.asignado_a else ""]
        for o in d["operaciones"]])

    doc.add_heading("4. Responsables del socio/cliente en el tiempo", level=2)
    if d["asignaciones"]:
        _tabla(doc, [["Fecha", "Operación", "Responsable anterior", "Nuevo responsable", "Motivo"]] + [
            [a.fecha.strftime("%d/%m/%Y %H:%M"), a.operacion.numero if a.operacion else "",
             a.anterior.nombre if a.anterior else "—", a.nuevo.nombre if a.nuevo else "—", a.motivo or ""]
            for a in d["asignaciones"]])
    else:
        doc.add_paragraph("Sin cambios de responsable registrados.")

    doc.add_heading("5. Detalle de gestiones " + ("del período" if con_periodo else "(histórico y actual)"), level=2)
    if d["filas"]:
        _tabla(doc, [["Fecha y hora", "Operación", "Medio / tipo", "Con quién", "Resultado", "Detalle", "Responsable",
                      "Cumplimiento"]] + [
            [f["momento"].strftime("%d/%m/%Y %H:%M"), f["operacion"], f"{f['medio']}\n{f['g'].tipo}", f["interlocutor"],
             " ".join(x for x in (f["g"].resultado, f["g"].estado_procesal) if x),
             (f["g"].observacion or "")[:600], f"{f['responsable']}\n{f['rol']}" + ("\nAutomática (CRM)" if f["g"].automatica else ""), f["cumple"]]
            for f in d["filas"]], tam=8)
    else:
        doc.add_paragraph("No hay gestiones en el período.")

    en_el_periodo = " en el período." if con_periodo else "."
    secciones = [
        ("Acuerdos de pago y actas", "acuerdos", "Sin acuerdos registrados",
         ["Fecha", "Operación", "Tipo", "Monto", "Deuda reconocida", "Condonado", "Estado"],
         lambda a: [fecha_txt(a.fecha), a.operacion.numero if a.operacion else "", a.tipo_nombre, dinero(a.monto_total),
                    dinero(a.deuda_original) if a.deuda_original is not None else "",
                    dinero(a.valor_condonado) if a.valor_condonado else "", a.estado]),
        ("Pagos registrados", "pagos",
         "Sin pagos registrados en el CRM (los pagos del core se reflejan en la baja de saldo)",
         ["Fecha", "Operación", "Valor", "Origen", "Referencia"],
         lambda p: [fecha_txt(p.fecha), p.operacion.numero if p.operacion else "", dinero(p.monto), p.origen or "",
                    p.referencia or ""]),
        ("Reclamos", "reclamos", "Sin reclamos registrados",
         ["Fecha", "Tipo", "Ante", "N.º trámite", "Calificación", "Resolución"],
         lambda r: [fecha_txt(r.fecha), r.tipo_nombre, r.origen or "", r.numero_tramite or "", r.calificacion,
                    (r.resolucion or "")[:300]]),
        ("Documentos del expediente", "documentos", "Sin documentos",
         ["Fecha", "Tipo", "Descripción", "Archivo"],
         lambda x: [x.fecha.strftime("%d/%m/%Y"), x.tipo or "", x.descripcion or "", x.nombre_original or ""]),
    ]
    for n, (titulo, clave, vacio, columnas, fila) in enumerate(secciones, start=6):
        doc.add_heading(f"{n}. {titulo}", level=2)
        if d[clave]:
            _tabla(doc, [columnas] + [fila(x) for x in d[clave]])
        else:
            doc.add_paragraph(vacio + en_el_periodo)

    if con_periodo:
        doc.add_heading("10. Antecedentes (fuera del período del informe)", level=2)
        doc.add_paragraph("Registros de otras fechas, como referencia. No forman parte del período solicitado.")
        hay = False
        for titulo, clave, _, columnas, fila in secciones:
            if d["antecedentes"][clave]:
                hay = True
                doc.add_heading(titulo, level=3)
                _tabla(doc, [columnas] + [fila(x) for x in d["antecedentes"][clave]])
        if not hay:
            doc.add_paragraph("Sin registros de otras fechas.")

    doc.add_heading("Certificación", level=2)
    doc.add_paragraph(f"El presente informe se genera del sistema de gestión de cobranza de {institucion}, que registra "
                      "cada gestión con fecha, hora, usuario y medio, y no permite modificarlas ni eliminarlas. La "
                      "información corresponde a los registros existentes a la fecha de emisión.")
    doc.add_paragraph("\n\n______________________________\nFirma\nNombre:\nCargo:")
    salida = io.BytesIO()
    doc.save(salida)
    salida.seek(0)
    return salida


def _ruta_logo():
    import os

    nombre = Configuracion.valores().get("logo_archivo")
    if nombre:
        ruta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_logo", nombre)
        if os.path.exists(ruta):
            return ruta
    return None


def _tabla(doc, filas, encabezado=True, tam=9):
    t = doc.add_table(rows=len(filas), cols=len(filas[0]))
    t.style = "Table Grid"
    for i, fila in enumerate(filas):
        for j, valor in enumerate(fila):
            celda = t.cell(i, j)
            celda.text = "" if valor is None else str(valor)
            for p in celda.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(tam)
                    if (encabezado and i == 0) or (not encabezado and j == 0):
                        r.bold = True
    doc.add_paragraph()
    return t
