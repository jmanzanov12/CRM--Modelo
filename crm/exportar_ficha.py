"""Exportar la ficha del socio (pantalla principal) a Excel o PDF, eligiendo qué secciones salen.

Cada sección se arma como una o más tablas (título, encabezados, filas). El Excel pone una hoja por tabla y
el PDF las pone una tras otra, con la marca ManzCore 360 y el nombre de la entidad. Se respeta lo que el
usuario puede ver en la ficha: quien no ve toda la cartera solo exporta los saldos de las operaciones que tiene
asignadas, y el historial de gestiones del socio completo.
"""
import os
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from flask import Blueprint, abort, current_app, flash, redirect, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from . import exportar, historial, riesgo
from .auth import operaciones_visibles, puede_ver_socio
from .models import (TIPOS_PROCESO, Acuerdo, Configuracion, Documento, GastoJudicial, Gestion, HistorialAsignacion,
                     Notificacion, Operacion, Pago, Plazo, Reclamo, Socio, db)
from .utils import ahora, auditar, hoy

bp = Blueprint("ficha_exportar", __name__)

# (clave, título, marcada por defecto, descripción corta para la pantalla)
SECCIONES = [
    ("resumen", "Resumen de la deuda", True, "Saldo total, vencido, cuotas atrasadas, calificación, juicio, acuerdo, alivio y último pago"),
    ("datos", "Datos del socio", True, "Cédula, nombres, agencia, direcciones y datos principales"),
    ("operaciones", "Operaciones y saldos", True, "Cada operación con saldos, mora, calificación y responsable"),
    ("juicio", "Juicio y etapa procesal", True, "Número de juicio, juzgado, tipo de proceso y etapa"),
    ("acuerdos", "Acuerdos y actas", True, "Acuerdos de pago y actas transaccionales con su estado"),
    ("cuotas", "Cuotas de los acuerdos", False, "Plan de pagos de cada acuerdo: vencimientos y lo pagado"),
    ("alivios", "Alivios financieros", True, "Diferimientos: periodo, próxima y última cuota, sustento"),
    ("historial", "Historial de gestión", True, "Gestiones de cobranza, avances procesales, pagos y reclamos, con fecha y hora"),
    ("pagos", "Pagos", False, "Pagos registrados o informados por el core"),
    ("contactos", "Teléfonos, correos y direcciones", False, "Todos los datos de contacto, activos y dados de baja"),
    ("calificacion", "Evolución de la calificación", False, "Calificaciones por las que pasó y en cuál pagó"),
    ("plazos", "Escritos, audiencias y plazos", False, "Plazos judiciales y si se cumplieron"),
    ("gastos", "Gastos judiciales", False, "Indicador interno (no se cobra al socio)"),
    ("documentos", "Documentos", False, "Lista de documentos cargados (sin los archivos)"),
    ("reclamos", "Reclamos", False, "Reclamos: lo establecido, novedades y acuerdos del reclamo"),
    ("avisos", "Avisos enviados al socio", False, "Correos, SMS y WhatsApp enviados"),
    ("asignaciones", "Historial de asignación", False, "Quién tuvo a cargo al socio/cliente y desde cuándo"),
]
CLAVES = [s[0] for s in SECCIONES]
TITULOS = {s[0]: s[1] for s in SECCIONES}
# Secciones a las que se aplica el rango de fechas (las demás muestran el estado actual)
CON_FECHA = {"historial", "pagos", "documentos", "avisos", "asignaciones", "gastos", "acuerdos", "cuotas"}


def _dinero(v):
    return float(v) if isinstance(v, Decimal) else v


def _datos(socio, desde=None, hasta=None, quien=None):
    """Lo mismo que muestra la ficha, con la misma regla de visibilidad."""
    if current_user.ve_todo:
        operaciones = socio.operaciones.order_by(Operacion.estado, Operacion.numero).all()
    else:
        operaciones = operaciones_visibles(current_user, socio.operaciones).order_by(Operacion.estado).all()
    ids = [o.id for o in operaciones] or [0]
    # Igual que en la pantalla: quien tiene al socio ve todo su historial de gestiones (decisión del 20-12-2026)
    gestiones = Gestion.query.filter(Gestion.socio_id == socio.id)
    if quien == "automatica":
        gestiones = gestiones.filter(Gestion.automatica)
    elif quien == "persona":
        gestiones = gestiones.filter(~Gestion.automatica)
    documentos = Documento.query.filter(Documento.socio_id == socio.id)
    if not current_user.ve_todo:
        documentos = documentos.filter(or_(Documento.operacion_id.in_(ids), Documento.operacion_id.is_(None)))
    acuerdos = Acuerdo.query.filter(Acuerdo.socio_id == socio.id, Acuerdo.operacion_id.in_(ids)) \
        .order_by(Acuerdo.estado != "vigente", Acuerdo.fecha.desc()).all()
    pagos = Pago.query.filter(Pago.operacion_id.in_(ids)).order_by(Pago.fecha.desc()).all()

    from .alivios import alivio_actual, alivios_del_socio, ids_con_sustento
    from .views import resumen_deuda

    alivios = alivios_del_socio(socio.id, None if current_user.ve_todo else ids)
    d = {
        "operaciones": operaciones, "acuerdos": acuerdos, "pagos_todos": pagos, "alivios": alivios,
        "alivio": alivio_actual(alivios), "sustento": ids_con_sustento([a.id for a in alivios]),
        "resumen": resumen_deuda(operaciones, acuerdos, pagos),
        "gestiones": gestiones.order_by(Gestion.fecha.desc(), Gestion.id.desc()).all(),
        "documentos": documentos.order_by(Documento.fecha.desc()).all(),
        "asignaciones": HistorialAsignacion.query.filter(HistorialAsignacion.operacion_id.in_(ids))
        .order_by(HistorialAsignacion.fecha.desc()).all(),
        "plazos": Plazo.query.filter(Plazo.operacion_id.in_(ids)).order_by(Plazo.cumplido, Plazo.vence).all(),
        "gastos": GastoJudicial.query.filter(GastoJudicial.operacion_id.in_(ids)).order_by(GastoJudicial.fecha.desc()).all(),
        "reclamos": Reclamo.query.filter_by(socio_id=socio.id).order_by(Reclamo.cerrado, Reclamo.fecha.desc()).all(),
        "avisos": Notificacion.query.filter(Notificacion.socio_id == socio.id,
                                            or_(Notificacion.operacion_id.in_(ids), Notificacion.operacion_id.is_(None)))
        .order_by(Notificacion.fecha.desc()).all(),
    }

    def en_rango(f):
        if f is None:
            return True
        f = f.date() if isinstance(f, datetime) else f
        return (not desde or f >= desde) and (not hasta or f <= hasta)

    if desde or hasta:
        for clave, campo in (("gestiones", "fecha"), ("documentos", "fecha"), ("asignaciones", "fecha"),
                             ("gastos", "fecha"), ("avisos", "fecha"), ("acuerdos", "fecha")):
            d[clave] = [x for x in d[clave] if en_rango(getattr(x, campo))]
        d["pagos"] = [p for p in pagos if en_rango(p.fecha)]
    else:
        d["pagos"] = pagos
    linea = historial.linea_de_tiempo(socio.id, d["gestiones"], d["pagos"])
    d["linea"] = [x for x in linea if (not quien or x["quien"] == quien)
                  and (not (desde or hasta) or historial.en_periodo(x["fecha"], desde, hasta))]
    return d


def _proceso(op):
    return TIPOS_PROCESO.get(op.tipo_proceso, op.tipo_proceso or "").split(" (")[0] if op.tipo_proceso else ""


def _tablas(clave, socio, d):
    """Devuelve [(título, encabezados, filas), ...] de una sección."""
    ops = d["operaciones"]
    if clave == "resumen":
        r = d["resumen"]
        av = d["alivio"]
        acuerdo = next((a for a in d["acuerdos"] if a.estado == "vigente"), None)
        juicios = r["juicios"]
        filas = [
            ["Saldo total de la obligación", _dinero(r["saldo_total"])],
            ["Saldo vencido", _dinero(r["saldo_vencido"])],
            ["Saldo capital", _dinero(r.get("saldo_capital"))],
            ["Operaciones activas", r["operaciones"]],
            ["Cuotas atrasadas", r["cuotas_atrasadas"]],
            ["Días de mora", r["dias_mora"]],
            ["Cuotas del acuerdo vencidas", r["cuotas_acuerdo_vencidas"]],
            ["Calificación de riesgo", f"{r['calificacion'] or ''} {r['riesgo_nombre'] or ''}".strip()],
            ["Juicio", "; ".join(f"{j.numero_juicio or 'Sin número'} · {_proceso(j) or 'proceso sin indicar'} · "
                                 f"etapa: {j.estado_procesal or 'sin registrar'}" for j in juicios) or "No tiene"],
            ["Acuerdo vigente", (f"{acuerdo.tipo_nombre} · {acuerdo.formalidad_nombre.split(' (')[0]} desde "
                                 f"{acuerdo.fecha:%d/%m/%Y} · total {acuerdo.monto_total:,.2f} · pagado "
                                 f"{acuerdo.total_pagado:,.2f} · saldo {acuerdo.saldo:,.2f}") if acuerdo else "Sin acuerdo"],
        ]
        if acuerdo and acuerdo.proxima_cuota:
            pc = acuerdo.proxima_cuota
            filas.append(["Próxima cuota del acuerdo", f"{(pc.monto - (pc.monto_pagado or 0)):,.2f} el {pc.fecha_vencimiento:%d/%m/%Y}"])
        if av:
            filas.append(["Alivio financiero", f"{av.tipo_corto} · {av.estado_nombre} · {av.fecha_inicio:%d/%m/%Y} al "
                                               f"{av.fecha_fin:%d/%m/%Y}" + ("" if av.id in d["sustento"] else " · SIN SUSTENTO")])
        else:
            filas.append(["Alivio financiero", "No tiene"])
        up = r["ultimo_pago"]
        filas.append(["Último pago", f"{up.monto:,.2f} el {up.fecha:%d/%m/%Y}" + (f" (pagó en {up.calificacion})" if up.calificacion else "")
                      if up else "Sin pagos"])
        ult = d["gestiones"][0] if d["gestiones"] else None
        filas.append(["Última gestión", f"{ult.fecha:%d/%m/%Y} · {ult.tipo}" + (f" · {ult.resultado}" if ult.resultado else "")
                      + f" ({ult.usuario.nombre})" if ult else "Sin gestiones"])
        return [("Resumen de la deuda", ["Concepto", "Valor"], filas)]
    if clave == "datos":
        filas = [["Cédula", socio.cedula], ["Nombre", socio.nombre], ["Agencia", socio.agencia],
                 ["Celular", socio.celular], ["Teléfono", socio.telefono], ["Correo", socio.email],
                 ["Dirección domicilio", socio.direccion], ["Dirección trabajo", socio.direccion_trabajo],
                 ["Datos actualizados el", socio.fecha_actualizacion_datos],
                 ["Registrado", "A mano" if socio.origen == "manual" else "Carga de cartera"]]
        return [("Datos del socio", ["Dato", "Valor"], [f for f in filas if f[1] not in (None, "")])]
    if clave == "operaciones":
        return [("Operaciones", ["Operación", "Cartera", "Estado", "Producto", "Agencia", "Monto original", "Saldo capital",
                                 "Saldo vencido", "Saldo total", "Días mora", "Cuotas atrasadas", "Calificación",
                                 "Responsable", "Asignada el"],
                 [[o.numero, o.tipo_nombre, "Activa" if o.estado == "activa" else (f"Retirada {o.fecha_retiro:%d/%m/%Y}" if o.fecha_retiro else (o.estado or "").capitalize()),
                   o.producto, o.agencia, _dinero(o.monto_original), _dinero(o.saldo_capital), _dinero(o.saldo_vencido),
                   _dinero(o.saldo_total), o.dias_mora, o.cuotas_vencidas, o.calificacion_riesgo,
                   o.asignado_a.nombre if o.asignado_a else "Sin asignar", o.fecha_asignacion] for o in ops])]
    if clave == "juicio":
        filas = [[o.numero, o.numero_juicio, o.juzgado, _proceso(o), o.estado_procesal, o.fecha_estado_procesal,
                  o.asignado_a.nombre if o.asignado_a else ""]
                 for o in ops if o.numero_juicio or o.estado_procesal or o.tipo_cartera == "judicial"]
        return [("Juicio y etapa procesal", ["Operación", "N° juicio", "Juzgado", "Tipo de proceso", "Etapa procesal",
                                             "Fecha de la etapa", "Responsable"], filas)]
    if clave == "acuerdos":
        return [("Acuerdos y actas", ["Fecha", "Tipo", "Formalidad", "Operación", "Deuda reconocida", "Condonado",
                                      "Monto acordado", "Entrada", "N° cuotas", "Pagado", "Saldo", "Estado",
                                      "Registrado por", "Observación"],
                 [[a.fecha, a.tipo_nombre, a.formalidad_nombre.split(" (")[0], a.operacion.numero, _dinero(a.deuda_original),
                   _dinero(a.valor_condonado), _dinero(a.monto_total), _dinero(a.cuota_inicial), a.numero_cuotas,
                   _dinero(a.total_pagado), _dinero(a.saldo), (a.estado or "").capitalize(), a.usuario.nombre, a.observacion]
                  for a in d["acuerdos"]])]
    if clave == "cuotas":
        return [("Cuotas de los acuerdos", ["Acuerdo", "Operación", "Cuota", "Vence", "Valor", "Pagado", "Fecha de pago", "Estado"],
                 [[f"{a.tipo_nombre} {a.fecha:%d/%m/%Y}", a.operacion.numero, c.nombre, c.fecha_vencimiento, _dinero(c.monto),
                   _dinero(c.monto_pagado), c.fecha_pago,
                   "Pagada" if c.pagada else ("Vencida" if c.fecha_vencimiento < hoy() else "Pendiente")]
                  for a in d["acuerdos"] for c in a.cuotas])]
    if clave == "alivios":
        from .models import MEDIOS_SOLICITUD

        return [("Alivios financieros", ["Alivio", "Estado", "Operación", "Solicitud", "Desde", "Hasta", "Cuotas diferidas",
                                         "Valor diferido", "Próxima cuota", "Valor próxima", "Última cuota",
                                         "Calificación al diferir", "Tramitado por", "Sustento"],
                 [[a.tipo_corto, a.estado_nombre, a.operacion.numero,
                   MEDIOS_SOLICITUD.get(a.medio_solicitud, "Sin indicar").split(" (")[0], a.fecha_inicio, a.fecha_fin,
                   a.cuotas_diferidas, _dinero(a.valor_diferido), a.fecha_proximo_pago, _dinero(a.valor_proxima_cuota),
                   a.fecha_ultima_cuota, a.calificacion, a.gestor.nombre if a.gestor else "",
                   "Con documento" if a.id in d["sustento"] else "SIN SUSTENTO"] for a in d["alivios"]])]
    if clave == "historial":
        filas = []
        for item in d["linea"]:
            o = item["obj"]
            if item["tipo"] == "gestion":
                texto = " ".join(x for x in [
                    o.observacion or "",
                    f"Promesa {o.monto_promesa:,.2f} para el {o.fecha_promesa:%d/%m/%Y}." if o.monto_promesa and o.fecha_promesa else "",
                    f"Próxima acción {o.fecha_proxima_accion:%d/%m/%Y}: {o.proxima_accion or ''}" if o.fecha_proxima_accion else ""] if x)
                filas.append([o.fecha, "Avance procesal" if o.categoria == "judicial" else "Gestión de cobranza",
                              o.tipo + (f": {o.estado_procesal}" if o.estado_procesal else ""), o.resultado,
                              o.operacion.numero if o.operacion else "", o.contacto, texto,
                              f"{o.usuario.nombre} ({o.usuario.rol_nombre})", o.realizada_por])
            elif item["tipo"] == "pago":
                filas.append([item["fecha"], "Pago", f"Pago $ {o.monto:,.2f}", "", o.operacion.numero, "",
                              f"Ref. {o.referencia}" if o.referencia else "",
                              "Core" if o.origen == "core" else (o.usuario.nombre if o.usuario else ""), ""])
            else:
                filas.append([item["fecha"], "Reclamo (no es gestión)", item["texto"], "",
                              o.operacion.numero if o.operacion else "", "",
                              f"Trámite {o.numero_tramite}" if o.numero_tramite else "", "", ""])
        return [("Historial de gestión", ["Fecha", "Clase", "Gestión", "Resultado", "Operación", "Contacto",
                                          "Observación", "Registrado por", "Realizada por"], filas)]
    if clave == "pagos":
        return [("Pagos", ["Fecha", "Operación", "Monto", "Origen", "Referencia", "Registrado por", "Calificación al pagar",
                           "Días de mora al pagar"],
                 [[p.fecha, p.operacion.numero, _dinero(p.monto), "Core" if p.origen == "core" else "Manual", p.referencia,
                   p.usuario.nombre if p.usuario else "", p.calificacion, p.dias_mora] for p in d["pagos"]])]
    if clave == "contactos":
        from . import contactos as cm

        return [("Teléfonos, correos y direcciones", ["Tipo", "Dato", "De quién", "Principal", "Para avisos", "Estado",
                                                       "Causa por la que se agregó", "Registrado", "Por"],
                 [[cm.TIPOS.get(k["tipo"], k["tipo"]) + (f" · {k['etiqueta']}" if k["etiqueta"] else ""), k["valor"],
                   cm.PERTENECE.get(k["pertenece"], k["pertenece"]), "Sí" if k["principal"] else "",
                   "Sí" if k["autorizado_avisos"] and k["pertenece"] == "titular" else "No",
                   "Activo" if k["activo"] else f"De baja: {k['causa_baja'] or ''}", k["causa"], k["creado"],
                   k["usuario"].nombre if k["usuario"] else ""] for k in cm.lista(socio)])]
    if clave == "calificacion":
        from .evolucion import evolutivo_socio

        tramos, eventos = [], []
        for ev in evolutivo_socio(ops, d["pagos_todos"]):
            n = ev["operacion"].numero
            for t in ev["tramos"]:
                es_calif = t["calificacion"] in riesgo.NOMBRES_RIESGO
                tramos.append([n, t["calificacion"], t["desde"], t["hasta"] if t["cortes"] > 1 else None,
                               f"{t['mora_min']}–{t['mora_max']}" if es_calif and t["mora_max"] != t["mora_min"]
                               else (t["mora_min"] if es_calif else ""),
                               _dinero(t["saldo_final"]) if es_calif else None, t["movimiento"] or ""])
            for e in ev["eventos"]:
                eventos.append([n, e["fecha"], e["tipo"], _dinero(e["monto"]), e["calificacion"], e["dias_mora"]])
        return [("Calificaciones por las que pasó", ["Operación", "Calificación", "Desde", "Hasta", "Días de mora", "Saldo",
                                                     "Movimiento"], tramos),
                ("En qué calificación pagó", ["Operación", "Fecha", "Cómo", "Monto", "Calificación", "Días de mora"], eventos)]
    if clave == "plazos":
        from .lideres import ESTADOS_PLAZO, TIPOS_PLAZO

        return [("Escritos, audiencias y plazos", ["Tipo", "Descripción", "Operación", "Fecha / vence", "Lugar", "Estado",
                                                   "Revisado", "Observación"],
                 [[TIPOS_PLAZO.get(p.tipo, p.tipo), p.descripcion, p.operacion.numero if p.operacion else "", p.vence,
                   p.lugar, ESTADOS_PLAZO.get(p.estado, p.estado), p.fecha_cumplido, p.observacion_cierre]
                  for p in d["plazos"]])]
    if clave == "gastos":
        return [("Gastos judiciales (no se cobran al socio)", ["Fecha", "Tipo", "Concepto", "Operación", "N° juicio",
                                                               "Valor", "Pagado", "Comprobante"],
                 [[g.fecha, g.tipo_nombre, g.concepto, g.operacion.numero, g.operacion.numero_juicio, _dinero(g.valor),
                   "Sí" if g.pagado else ("No, hasta " + f"{g.fecha_limite:%d/%m/%Y}" if g.fecha_limite else "No"),
                   g.comprobante] for g in d["gastos"]])]
    if clave == "documentos":
        return [("Documentos", ["Fecha", "Causal", "Tipo", "Archivo", "Descripción", "Operación", "Cargado por", "Desde"],
                 [[x.fecha, x.causal, x.tipo, x.nombre_original, x.descripcion,
                   x.operacion.numero if getattr(x, "operacion", None) else "", x.usuario.nombre if x.usuario else "",
                   {"movil": "Celular", "generado": "Generado", "web": "Web"}.get(x.origen, x.origen or "")]
                  for x in d["documentos"]])]
    if clave == "reclamos":
        filas_n = [[n.fecha, r.causa_nombre, n.texto, n.usuario.nombre if n.usuario else ""]
                   for r in d["reclamos"] for n in r.novedades]
        filas_a = [[a.fecha, r.causa_nombre, a.tipo_nombre, a.descripcion, a.monto_acordado, a.saldo_crm, a.total_pagado,
                    a.saldo, a.estado_nombre] for r in d["reclamos"] for a in r.acuerdos_reclamo]
        return [("Reclamos", ["Fecha", "Tipo", "Causa", "Origen", "N° trámite", "Estado", "Regla", "Lo establecido",
                              "Detalle", "Respuesta", "Resolución u orden", "Plazo de cumplimiento", "Cumplido el"],
                 [[r.fecha, r.tipo_nombre, r.causa_nombre, r.origen, r.numero_tramite, r.estado_nombre, r.regla_corta,
                   r.instrucciones, r.motivo, r.respuesta, r.resolucion, r.plazo_cumplimiento, r.fecha_cumplimiento]
                  for r in d["reclamos"]]),
                ("Novedades del reclamo", ["Fecha", "Reclamo", "Novedad", "Usuario"], filas_n),
                ("Acuerdos del reclamo", ["Fecha", "Reclamo", "Tipo", "Qué se acordó", "Monto acordado",
                                          "Saldo CRM al registrar", "Pagado", "Saldo del acuerdo", "Estado"], filas_a)]
    if clave == "avisos":
        return [("Avisos enviados al socio", ["Fecha", "Tipo", "Canal", "Enviado a", "Estado", "Mensaje"],
                 [[n.fecha, n.tipo, n.canal, n.destino, n.estado, n.mensaje] for n in d["avisos"]])]
    if clave == "asignaciones":
        return [("Historial de asignación", ["Fecha", "Operación", "Anterior", "Nuevo", "Motivo", "Realizado por"],
                 [[h.fecha, h.operacion.numero if h.operacion else "", h.anterior.nombre if h.anterior else "",
                   h.nuevo.nombre if h.nuevo else "", h.motivo, h.realizado_por.nombre if h.realizado_por else "Sistema"]
                  for h in d["asignaciones"]])]
    return []


def armar(socio, secciones, desde=None, hasta=None, quien=None):
    """Tablas de las secciones elegidas, en el orden de la ficha."""
    d = _datos(socio, desde, hasta, quien)
    tablas = []
    for clave in CLAVES:
        if clave in secciones:
            tablas += _tablas(clave, socio, d)
    return tablas


@bp.route("/socio/<int:socio_id>/exportar-ficha")
@login_required
def exportar_ficha(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    secciones = [s for s in request.args.getlist("sec") if s in CLAVES] or [s[0] for s in SECCIONES if s[2]]
    quien = request.args.get("quien") if request.args.get("quien") in historial.QUIEN else None
    try:
        desde, hasta = historial.leer_periodo(request.args)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.ficha", socio_id=socio.id) + "#historial")
    tablas = armar(socio, secciones, desde, hasta, quien)
    nombre = f"ficha_{socio.cedula}"
    if request.args.get("formato") == "pdf":
        contenido = pdf(socio, tablas, desde, hasta)
        auditar("Exportación a PDF", f"{nombre}: {', '.join(TITULOS[s] for s in secciones)}"[:500])
        db.session.commit()
        return send_file(BytesIO(contenido), as_attachment=True, mimetype="application/pdf",
                         download_name=f"{nombre}_{ahora():%Y%m%d_%H%M}.pdf")
    portada = [("Ficha", ["Ficha del socio", ""],
                [["Socio", socio.nombre], ["Cédula", socio.cedula], ["Generado", ahora()],
                 ["Por", current_user.nombre], ["Periodo", historial.nombre_periodo(desde, hasta)],
                 ["Gestiones", historial.QUIEN.get(quien, "Todas (personas y automáticas)")],
                 ["Secciones", ", ".join(TITULOS[s] for s in secciones)]])]
    return exportar.libro(nombre, portada + tablas)


# ----------------------------------------------------------------------------------------------- PDF
def _txt(v):
    """Texto apto para las fuentes estándar del PDF (latin-1), con fechas y valores a la ecuatoriana."""
    if v is None:
        return ""
    if isinstance(v, datetime):
        s = v.strftime("%d/%m/%Y %H:%M") if (v.hour or v.minute) else v.strftime("%d/%m/%Y")
    elif isinstance(v, date):
        s = v.strftime("%d/%m/%Y")
    elif isinstance(v, (float, Decimal)):
        s = f"$ {v:,.2f}"  # en la ficha los decimales son siempre valores en dólares
    else:
        s = str(v)
    s = s.replace("–", "-").replace("—", "-").replace("“", '"').replace("”", '"').replace("’", "'").replace("…", "...")
    return s.encode("latin-1", "replace").decode("latin-1")


def _color(hex_, defecto=(31, 78, 121)):
    try:
        h = (hex_ or "").lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) if len(h) == 6 else defecto
    except ValueError:
        return defecto


def pdf(socio, tablas, desde=None, hasta=None):
    from fpdf import FPDF
    from fpdf.fonts import FontFace

    conf = Configuracion.valores()
    institucion = conf.get("institucion") or ""
    color = _color(conf.get("color_menu"), (27, 42, 65))
    acento = _color(conf.get("color_acento"), (47, 93, 138))
    usuario, generado = current_user.nombre, ahora()
    logo = None
    if conf.get("logo_archivo"):
        ruta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_logo", conf["logo_archivo"])
        logo = ruta if os.path.isfile(ruta) else None

    class Ficha(FPDF):
        def header(self):
            self.set_fill_color(*color)
            self.rect(0, 0, self.w, 16, "F")
            if logo:
                try:
                    self.image(logo, x=self.w - 40, y=2, h=12)
                except Exception:  # logo dañado o formato raro: se omite
                    pass
            self.set_xy(10, 3)
            self.set_text_color(255, 255, 255)
            self.set_font("Helvetica", "B", 13)
            self.cell(0, 6, "ManzCore 360")
            self.set_xy(10, 9)
            self.set_font("Helvetica", "", 8)
            self.cell(0, 4, _txt(institucion or "Gestión de cobranza"))
            self.set_text_color(0, 0, 0)
            self.set_y(20)

        def footer(self):
            self.set_y(-10)
            self.set_font("Helvetica", "I", 7)
            self.set_text_color(110, 110, 110)
            self.cell(0, 5, _txt(f"Generado por {usuario} el {generado:%d/%m/%Y %H:%M} · Información confidencial "
                                 f"(LOPDP): uso exclusivo para la gestión de cobranza"), align="L")
            self.cell(0, 5, f"Página {self.page_no()}/{{nb}}", align="R")

    doc = Ficha(orientation="L", unit="mm", format="A4")
    doc.set_auto_page_break(True, margin=14)
    doc.set_margins(10, 20, 10)
    doc.alias_nb_pages()
    doc.add_page()
    doc.set_font("Helvetica", "B", 16)
    doc.cell(0, 8, _txt(socio.nombre), new_x="LMARGIN", new_y="NEXT")
    doc.set_font("Helvetica", "", 10)
    doc.set_text_color(80, 80, 80)
    doc.cell(0, 6, _txt(f"C.I. {socio.cedula}" + (f" · Agencia {socio.agencia}" if socio.agencia else "")
                        + f" · Periodo: {historial.nombre_periodo(desde, hasta)}"), new_x="LMARGIN", new_y="NEXT")
    doc.set_text_color(0, 0, 0)
    doc.ln(2)
    encabezado = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=acento)
    for titulo, columnas, filas in tablas:
        if doc.get_y() > doc.h - 55:  # que el título no quede solo al pie de la página
            doc.add_page()
        doc.set_font("Helvetica", "B", 11)
        doc.set_text_color(*color)
        doc.cell(0, 7, _txt(titulo), new_x="LMARGIN", new_y="NEXT")
        doc.set_text_color(0, 0, 0)
        if not filas:
            doc.set_font("Helvetica", "I", 8)
            doc.cell(0, 5, "Sin registros.", new_x="LMARGIN", new_y="NEXT")
            doc.ln(2)
            continue
        doc.set_font("Helvetica", "", 7 if len(columnas) > 8 else 8)
        anchos = _anchos(columnas, filas)
        ancho_total = doc.epw if len(columnas) > 2 else doc.epw * 0.7
        with doc.table(col_widths=anchos, width=ancho_total, align="LEFT", headings_style=encabezado, text_align="LEFT",
                       line_height=doc.font_size * 1.6, padding=1, cell_fill_color=(244, 246, 249),
                       cell_fill_mode="ROWS", first_row_as_headings=True, repeat_headings=1) as t:
            fila = t.row()
            for c in columnas:
                fila.cell(_txt(c))
            for f in filas:
                fila = t.row()
                for v in f:
                    fila.cell(_txt(v)[:1500], align="R" if isinstance(v, (float, int, Decimal)) and not isinstance(v, bool) else "L")
        doc.ln(4)
    return bytes(doc.output())


def _anchos(columnas, filas):
    """Ancho relativo de cada columna según lo largo de su contenido (con tope, para que el texto largo se envuelva)."""
    anchos = []
    for i, c in enumerate(columnas):
        palabra = max((len(w) for w in str(c).split()), default=4)  # el encabezado se parte por palabras
        largo = max([palabra] + [len(_txt(f[i])) for f in filas[:200] if i < len(f)])
        tope = 60 if c in ("Observación", "Mensaje", "Motivo", "Valor", "Causa por la que se agregó") else 28
        anchos.append(max(8, min(largo, tope)))
    return anchos


@bp.record_once
def _registrar_global(estado):
    """La ventana «Exportar ficha» lista las secciones desde aquí: una sola fuente de verdad."""
    estado.app.jinja_env.globals["SECCIONES_FICHA"] = SECCIONES
