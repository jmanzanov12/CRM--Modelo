"""Registro de gestión: árbol de gestión (rama → tipo → resultado), control de los datos del juicio y
exportaciones a Excel pensadas para cruzar con otros archivos (siempre con Cédula y Operación como llave).

Reglas de José (20-12-2026):
  * Cada tipo de gestión muestra solo sus campos: una llamada no pide etapa procesal y un avance procesal no
    pide «con quién se habló». En etapa judicial se sigue registrando cualquier gestión (llamadas, visitas,
    compromisos, acuerdos, actas transaccionales, mediación, conciliación…).
  * El N° de juicio y el procedimiento, una vez guardados, solo se cambian con confirmación y motivo; el cambio
    queda en el historial (CambioJuicio) y nunca se borra.
  * El administrador agrega ramas del árbol y etapas procesales; las establecidas (las del COGEP y las de
    fábrica) no se cambian ni se desactivan.
  * Todo es exportable.
"""
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from . import exportar, gracia, riesgo
from .auth import operaciones_visibles, puede_ver_operacion
from .lideres import TIPOS_PLAZO
from .models import (TIPOS_GASTO, RAMAS_GESTION, TIPO_AVANCE_PROCESAL, TIPOS_PROCESO, Acuerdo, AlivioFinanciero, CambioJuicio,
                     Catalogo, CuotaAcuerdo, Documento, GastoJudicial, Gestion, Operacion, Pago, Plazo, Socio, db)
from .utils import ahora, auditar, hoy

bp = Blueprint("registro", __name__)

# Lo que se guarda como tipo de la gestión judicial (el historial anterior usa este nombre).
TIPO_GUARDADO_PROCESAL = "Actuación procesal"
CAMPOS_JUICIO_PROTEGIDOS = ("numero_juicio", "tipo_proceso")


# --------------------------------------------------------------------------
# Árbol de gestión
# --------------------------------------------------------------------------
def arbol_gestion(solo_activos=True):
    """[{clave, nombre, tipos: [{valor, fijo, activo, id, resultados: [Catalogo…]}]}] en el orden de RAMAS_GESTION."""
    q_tipos = Catalogo.query.filter_by(grupo="gestion_prejudicial")
    q_res = Catalogo.query.filter_by(grupo="resultado")
    if solo_activos:
        q_tipos = q_tipos.filter(Catalogo.activo.is_(True))
        q_res = q_res.filter(Catalogo.activo.is_(True))
    resultados = q_res.order_by(Catalogo.orden, Catalogo.valor).all()
    ramas = []
    for clave, nombre in RAMAS_GESTION.items():
        tipos = []
        for t in q_tipos.filter(func.coalesce(Catalogo.categoria, "contacto") == clave).order_by(Catalogo.orden, Catalogo.valor):
            propios = [r for r in resultados if r.categoria == t.valor]
            generales = [r for r in resultados if (r.categoria or "contacto") == clave]
            tipos.append({"obj": t, "valor": t.valor, "resultados": propios + [r for r in generales if r.valor not in {p.valor for p in propios}]})
        ramas.append({"clave": clave, "nombre": nombre, "tipos": tipos,
                      "generales": [r for r in resultados if (r.categoria or "contacto") == clave]})
    return ramas


def rama_de(tipo):
    """Rama del árbol a la que pertenece un tipo de gestión (None si no está en el árbol)."""
    if not tipo:
        return None
    if tipo in (TIPO_AVANCE_PROCESAL, TIPO_GUARDADO_PROCESAL):
        return "procesal"
    c = Catalogo.query.filter(Catalogo.grupo == "gestion_prejudicial", Catalogo.valor == tipo).first()
    return (c.categoria or "contacto") if c else None


def tipo_a_guardar(tipo):
    return TIPO_GUARDADO_PROCESAL if tipo == TIPO_AVANCE_PROCESAL else tipo


@bp.after_app_request
def volver_al_registro(respuesta):
    """Desde la pantalla de registro (otra pestaña), cada formulario lleva «volver»: al guardar un acuerdo, pago,
    documento, plazo o gasto se regresa a esa misma pantalla en vez de a la ficha."""
    volver = request.form.get("volver") if request.method == "POST" else None
    if not volver or respuesta.status_code not in (301, 302, 303) or not respuesta.location:
        return respuesta
    from urllib.parse import urlsplit

    destino, pedido = urlsplit(respuesta.location), urlsplit(volver)
    if pedido.scheme or pedido.netloc or not pedido.path.startswith("/") or pedido.path.startswith("//"):
        return respuesta
    ficha = pedido.path[: -len("/registrar")] if pedido.path.endswith("/registrar") else None
    if ficha and destino.path == ficha:
        consulta = "&".join(q for q in (pedido.query, destino.query) if q)
        respuesta.location = pedido.path + (f"?{consulta}" if consulta else "") + \
            (f"#{destino.fragment}" if destino.fragment else "")
    return respuesta


# --------------------------------------------------------------------------
# Datos del juicio con confirmación
# --------------------------------------------------------------------------
def aplicar_datos_juicio(op, datos, usuario, motivo=None, confirmado=False, origen="web"):
    """Guarda N° de juicio, procedimiento y juzgado de la operación.

    La primera vez se guardan sin preguntar. Si ya había un N° de juicio o un procedimiento y llega otro
    distinto, solo se cambia con `confirmado` y `motivo` (si no, ValueError). Todo cambio queda en CambioJuicio.
    Devuelve la lista de campos cambiados."""
    cambios = []
    for campo in ("numero_juicio", "tipo_proceso", "juzgado"):
        nuevo = " ".join(str(datos.get(campo) or "").split())
        if campo == "tipo_proceso" and nuevo and nuevo not in TIPOS_PROCESO:
            continue
        if not nuevo:
            continue
        anterior = getattr(op, campo) or ""
        if anterior == nuevo:
            continue
        if anterior and campo in CAMPOS_JUICIO_PROTEGIDOS:
            nombre = CambioJuicio.CAMPOS[campo]
            valor_ant = TIPOS_PROCESO.get(anterior, anterior) if campo == "tipo_proceso" else anterior
            if not confirmado:
                raise ValueError(f"La operación {op.numero} ya tiene {nombre.lower()} «{valor_ant}». Para cambiarlo, "
                                 "pulse «Corregir datos del juicio», confirme el cambio y escriba el motivo.")
            if not (motivo or "").strip():
                raise ValueError(f"Escriba el motivo del cambio de {nombre.lower()}.")
        setattr(op, campo, nuevo[:150] if campo == "juzgado" else nuevo[:60])
        if anterior:
            db.session.add(CambioJuicio(operacion_id=op.id, campo=campo, anterior=anterior, nuevo=nuevo,
                                        motivo=(motivo or "").strip()[:300] or None,
                                        usuario_id=getattr(usuario, "id", None), origen=origen))
            auditar("Cambio de datos del juicio", f"{op.numero}: {CambioJuicio.CAMPOS[campo]} «{anterior}» → «{nuevo}»"
                    + (f" · {motivo.strip()}" if motivo and motivo.strip() else ""))
        cambios.append(campo)
    return cambios


@bp.route("/operacion/<int:op_id>/juicio", methods=["POST"])
@login_required
def datos_juicio(op_id):
    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        abort(403)
    f = request.form
    try:
        cambios = aplicar_datos_juicio(op, f, current_user, motivo=f.get("motivo_cambio_juicio"),
                                       confirmado=f.get("confirmar_cambio_juicio") == "1")
        db.session.commit()
        flash("Datos del juicio guardados." if cambios else "No hubo cambios en los datos del juicio.",
              "success" if cambios else "info")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("main.ficha", socio_id=op.socio_id) + "#operaciones")


# --------------------------------------------------------------------------
# Exportaciones
# --------------------------------------------------------------------------
@bp.route("/exportar")
@login_required
def centro():
    """Centro de exportación: todo lo que el CRM guarda, en Excel."""
    return render_template("exportar/centro.html", TIPOS_PROCESO=TIPOS_PROCESO,
                           etapas=Catalogo.valores("estado_procesal"))


def _ops(judicial=None):
    q = operaciones_visibles(current_user).join(Socio)
    f = request.args
    if f.get("estado", "activa"):
        q = q.filter(Operacion.estado == f.get("estado", "activa"))
    if judicial:
        q = q.filter((Operacion.numero_juicio.isnot(None) & (Operacion.numero_juicio != "")) | (Operacion.tipo_cartera == "judicial"))
    if f.get("tipo_proceso"):
        q = q.filter(Operacion.tipo_proceso == f["tipo_proceso"])
    if f.get("estado_procesal"):
        q = q.filter(Operacion.estado_procesal == f["estado_procesal"])
    if f.get("q"):
        patron = f"%{f['q'].strip()}%"
        q = q.filter(Socio.cedula.like(patron) | Socio.nombre.ilike(patron) | Operacion.numero.ilike(patron)
                     | Operacion.numero_juicio.ilike(patron))
    return q.options(joinedload(Operacion.socio), joinedload(Operacion.asignado_a))


def _por_operacion(modelo, ids, orden):
    res = {}
    if not ids:
        return res
    for i in range(0, len(ids), 900):
        for x in modelo.query.filter(modelo.operacion_id.in_(ids[i:i + 900])).order_by(orden):
            res.setdefault(x.operacion_id, []).append(x)
    return res


def _suma_gastos(ids):
    res = {}
    for i in range(0, len(ids), 900):
        for op_id, total in db.session.query(GastoJudicial.operacion_id, func.sum(GastoJudicial.valor)) \
                .filter(GastoJudicial.operacion_id.in_(ids[i:i + 900])).group_by(GastoJudicial.operacion_id):
            res[op_id] = total
    return res


ENCABEZADOS_JUICIOS = [
    "Cédula", "Socio", "Operación", "Tipo cartera", "Producto", "Agencia", "Responsable", "Rol responsable",
    "N° juicio", "Procedimiento", "Juzgado", "Etapa procesal", "Fecha etapa", "Días desde el último avance",
    "Último avance procesal", "Capital", "Interés", "Interés de mora", "Otros", "Saldo vencido", "Saldo total",
    "Días mora", "Cuotas vencidas", "Calificación", "Acuerdo vigente", "Tipo de acuerdo", "Formalidad",
    "Monto acordado", "Saldo pendiente del acuerdo", "Cuotas del acuerdo vencidas", "Último pago (fecha)",
    "Último pago (valor)", "Última gestión (fecha)", "Última gestión (tipo)", "Último resultado",
    "Próximo escrito/audiencia", "Fecha próximo escrito/audiencia", "Gastos judiciales (indicador interno)",
    "Alivio financiero", "Cambios de N° juicio/procedimiento", "Celular", "Correo", "Ciudad",
]


def filas_juicios(ops):
    """Una fila por operación con todo lo registrado del juicio: fácil de cruzar por Cédula u Operación."""
    ids = [o.id for o in ops]
    gestiones = _por_operacion(Gestion, ids, Gestion.fecha.desc())
    acuerdos = _por_operacion(Acuerdo, ids, Acuerdo.fecha.desc())
    pagos = _por_operacion(Pago, ids, Pago.fecha.desc())
    plazos = _por_operacion(Plazo, ids, Plazo.vence)
    cambios = _por_operacion(CambioJuicio, ids, CambioJuicio.fecha)
    gastos = _suma_gastos(ids)
    alivios = {}
    for a in AlivioFinanciero.query.filter(AlivioFinanciero.socio_id.in_({o.socio_id for o in ops} or {0})):
        alivios.setdefault(a.socio_id, []).append(a)
    hoy_ = hoy()
    filas = []
    for op in ops:
        s = op.socio
        gs = gestiones.get(op.id, [])
        avance = next((g for g in gs if g.categoria == "judicial"), None)
        ult = gs[0] if gs else None
        ac = next((a for a in acuerdos.get(op.id, []) if a.estado == "vigente"), None)
        pago = (pagos.get(op.id) or [None])[0]
        plazo = next((p for p in plazos.get(op.id, []) if not p.cumplido), None)
        al = next((a for a in sorted(alivios.get(s.id, []), key=lambda a: a.fecha_fin, reverse=True)
                   if a.estado_en(hoy_) in ("vigente", "por_iniciar") and a.operacion_id in (op.id, None)), None)
        base = op.fecha_estado_procesal or (avance.fecha.date() if avance else None)
        filas.append([
            s.cedula, s.nombre, op.numero, op.tipo_nombre, op.producto, op.agencia,
            op.asignado_a.nombre if op.asignado_a else "", op.asignado_a.rol_nombre if op.asignado_a else "",
            op.numero_juicio, TIPOS_PROCESO.get(op.tipo_proceso, op.tipo_proceso or "").split(" (")[0],
            op.juzgado, op.estado_procesal, op.fecha_estado_procesal, (hoy_ - base).days if base else None,
            (avance.observacion or avance.estado_procesal) if avance else None,
            op.saldo_capital, op.saldo_interes, op.saldo_mora, op.saldo_otros, op.saldo_vencido, op.saldo_total,
            op.dias_mora, op.cuotas_vencidas, op.calificacion_riesgo,
            "Sí" if ac else "No", ac.tipo_nombre if ac else None, getattr(ac, "formalidad_nombre", None) if ac else None,
            ac.monto_total if ac else None, ac.saldo if ac else None,
            len(ac.cuotas_vencidas) if ac else None, pago.fecha if pago else None, pago.monto if pago else None,
            ult.fecha if ult else None, ult.tipo if ult else None, ult.resultado or ult.estado_procesal if ult else None,
            plazo.descripcion if plazo else None, plazo.vence if plazo else None, gastos.get(op.id),
            (f"{al.tipo_nombre} hasta {al.fecha_fin:%d/%m/%Y}" if al and al.fecha_fin else ("Sí" if al else "No")),
            "; ".join(f"{c.fecha:%d/%m/%Y} {c.campo_nombre}: {c.texto(c.anterior)} → {c.texto(c.nuevo)}"
                      for c in cambios.get(op.id, [])) or None,
            s.celular, s.email, s.ciudad,
        ])
    return filas


@bp.route("/exportar/juicios")
@login_required
def exportar_juicios():
    ops = _ops(judicial=True).order_by(Socio.nombre).limit(100000).all()
    return exportar.excel("socios_con_juicio", "Juicios", ENCABEZADOS_JUICIOS, filas_juicios(ops))


@bp.route("/exportar/base")
@login_required
def exportar_base():
    """Libro con una hoja por cada cosa registrada. Todas empiezan con Cédula y Operación para cruzarlas
    con BUSCARV / BUSCARX o tablas dinámicas."""
    ops = _ops(judicial=request.args.get("solo_juicios") == "1").order_by(Socio.nombre).limit(100000).all()
    ids = [o.id for o in ops]
    op_de = {o.id: o for o in ops}

    def llave(op_id):
        o = op_de.get(op_id)
        return [o.socio.cedula, o.numero] if o else ["", ""]

    socios = {o.socio_id: o.socio for o in ops}
    hoja_socios = [[s.cedula, s.nombre, s.celular, s.telefono, s.email, s.ciudad, s.direccion, s.direccion_trabajo,
                    s.agencia, len([o for o in ops if o.socio_id == s.id]),
                    sum((o.saldo_total or 0) for o in ops if o.socio_id == s.id)]
                   for s in sorted(socios.values(), key=lambda s: s.nombre)]
    hoja_ops = [[o.socio.cedula, o.numero, o.socio.nombre, o.tipo_nombre, o.estado, o.producto, o.agencia,
                 o.asignado_a.nombre if o.asignado_a else "", o.monto_original, o.saldo_capital, o.saldo_interes,
                 o.saldo_mora, o.saldo_otros, o.saldo_vencido, o.saldo_total, o.dias_mora, o.cuotas_vencidas,
                 o.calificacion_riesgo, o.fecha_concesion, o.fecha_vencimiento, o.fecha_proximo_pago, o.valor_cuota,
                 o.numero_juicio, TIPOS_PROCESO.get(o.tipo_proceso, o.tipo_proceso or "").split(" (")[0], o.juzgado,
                 o.estado_procesal, o.fecha_estado_procesal, o.ultima_gestion, o.garante, o.cedula_garante,
                 gracia.tipo_nombre(o), o.gracia_meses, o.gracia_primera_cuota]
                for o in ops]
    hoja_gest = []
    for lista in _por_operacion(Gestion, ids, Gestion.fecha).values():
        for g in lista:
            hoja_gest.append(llave(g.operacion_id) + [g.fecha, "Judicial" if g.categoria == "judicial" else "Cobranza",
                             rama_nombre(g), g.tipo, g.resultado, g.estado_procesal, g.interlocutor, g.contacto,
                             g.observacion, g.monto_promesa, g.fecha_promesa, g.fecha_proxima_accion, g.proxima_accion,
                             g.usuario.nombre if g.usuario else "", g.origen, g.realizada_por])
    hoja_ac, hoja_cuotas = [], []
    for lista in _por_operacion(Acuerdo, ids, Acuerdo.fecha).values():
        for a in lista:
            hoja_ac.append(llave(a.operacion_id) + [a.id, a.fecha, a.tipo_nombre, getattr(a, "formalidad_nombre", None),
                           a.estado, a.monto_total, a.deuda_original, getattr(a, "valor_condonado", None),
                           a.total_pagado, a.saldo, len(a.cuotas_vencidas)])
            for c in a.cuotas:
                hoja_cuotas.append(llave(a.operacion_id) + [a.id, c.numero, c.descripcion, c.fecha_vencimiento, c.monto,
                                   c.monto_pagado, c.fecha_pago, "Sí" if c.pagada else "No"])
    hoja_pagos = [llave(p.operacion_id) + [p.fecha, p.monto, p.referencia, getattr(p, "calificacion", None),
                  getattr(p, "dias_mora", None)]
                  for lista in _por_operacion(Pago, ids, Pago.fecha).values() for p in lista]
    hoja_plazos = [llave(p.operacion_id) + [TIPOS_PLAZO.get(p.tipo, p.tipo), p.descripcion, p.vence, "Sí" if p.cumplido else "No",
                   getattr(p, "resultado", None)]
                   for lista in _por_operacion(Plazo, ids, Plazo.vence).values() for p in lista]
    hoja_gastos = [llave(g.operacion_id) + [g.fecha, TIPOS_GASTO.get(g.tipo, g.tipo), g.concepto, g.valor, g.comprobante]
                   for lista in _por_operacion(GastoJudicial, ids, GastoJudicial.fecha).values() for g in lista]
    hoja_cambios = [llave(c.operacion_id) + [c.fecha, c.campo_nombre, c.texto(c.anterior), c.texto(c.nuevo), c.motivo,
                    c.usuario.nombre if c.usuario else "Carga del core"]
                    for lista in _por_operacion(CambioJuicio, ids, CambioJuicio.fecha).values() for c in lista]
    hoja_docs = [[d.socio.cedula if d.socio else "", d.operacion.numero if d.operacion else "", d.fecha, d.tipo,
                  d.nombre_original, d.descripcion]
                 for d in Documento.query.filter(Documento.socio_id.in_(list(socios) or [0])).order_by(Documento.fecha)]
    estados_al = {"vigente": "Vigente", "por_iniciar": "Por iniciar", "concluido": "Concluido", "anulado": "Anulado"}
    hoja_alivios = [[a.socio.cedula if a.socio else "", a.operacion.numero if a.operacion else "", a.tipo_nombre,
                     estados_al.get(a.estado_en(), ""), a.fecha_inicio, a.fecha_fin, a.fecha_ultima_cuota,
                     a.cuotas_diferidas, a.valor_diferido]
                    for a in AlivioFinanciero.query.filter(AlivioFinanciero.socio_id.in_(list(socios) or [0]))]
    k = ["Cédula", "Operación"]
    return exportar.libro("base_cruzable", [
        ("Socios", ["Cédula", "Socio", "Celular", "Teléfono", "Correo", "Ciudad", "Dirección", "Dirección trabajo",
                    "Agencia", "N° operaciones", "Saldo total"], hoja_socios),
        ("Operaciones", ["Cédula", "Operación", "Socio", "Tipo cartera", "Estado", "Producto", "Agencia", "Responsable",
                         "Monto original", "Capital", "Interés", "Interés de mora", "Otros", "Saldo vencido",
                         "Saldo total", "Días mora", "Cuotas vencidas", "Calificación", "Fecha concesión",
                         "Fecha vencimiento", "Fecha próximo pago", "Valor cuota", "N° juicio", "Procedimiento",
                         "Juzgado", "Etapa procesal", "Fecha etapa", "Última gestión", "Garante", "Cédula garante",
                         "Origen / novación", "Meses de gracia", "Primera cuota tras la gracia"],
         hoja_ops),
        ("Juicios", ENCABEZADOS_JUICIOS, filas_juicios([o for o in ops if o.numero_juicio or o.tipo_cartera == "judicial"])),
        ("Gestiones", k + ["Fecha", "Categoría", "Rama", "Tipo de gestión", "Resultado", "Etapa procesal",
                           "Con quién se habló", "Contacto", "Observación", "Monto compromiso", "Fecha compromiso",
                           "Próxima acción (fecha)", "Próxima acción", "Registrado por", "Origen", "Realizada por"], hoja_gest),
        ("Acuerdos", k + ["N° acuerdo", "Fecha", "Tipo", "Formalidad", "Estado", "Monto acordado", "Deuda reconocida",
                          "Valor condonado", "Pagado", "Saldo pendiente", "Cuotas vencidas"], hoja_ac),
        ("Cuotas de acuerdos", k + ["N° acuerdo", "N° cuota", "Descripción", "Vence", "Valor", "Pagado", "Fecha de pago",
                                     "Pagada"], hoja_cuotas),
        ("Pagos", k + ["Fecha", "Valor", "Referencia", "Calificación al pagar", "Días mora al pagar"], hoja_pagos),
        ("Escritos y audiencias", k + ["Tipo", "Descripción", "Vence", "Cumplido", "Resultado"], hoja_plazos),
        ("Gastos judiciales", k + ["Fecha", "Tipo", "Concepto", "Valor", "Comprobante"], hoja_gastos),
        ("Cambios de juicio", k + ["Fecha", "Dato", "Anterior", "Nuevo", "Motivo", "Por"], hoja_cambios),
        ("Documentos", k + ["Fecha", "Tipo", "Archivo", "Descripción"], hoja_docs),
        ("Alivios", k + ["Tipo", "Estado", "Desde", "Hasta", "Última cuota", "Cuotas diferidas", "Valor diferido"],
         hoja_alivios),
    ])


def rama_nombre(g):
    """Nombre de la rama del árbol de una gestión (con memoria por petición: cada entidad tiene su árbol)."""
    from flask import g as contexto

    if g.categoria == "judicial":
        return RAMAS_GESTION["procesal"]
    cache = contexto.setdefault("_ramas_gestion", {})
    if g.tipo not in cache:
        cache[g.tipo] = RAMAS_GESTION.get(rama_de(g.tipo) or "contacto", "")
    return cache[g.tipo]
