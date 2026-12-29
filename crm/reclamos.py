"""Reclamos del socio: un aviso con «lo establecido» para todos los que atienden al socio.

El trámite del reclamo (contestación, plazos de respuesta) se lleva en la plataforma de reclamos de la cooperativa.
Aquí queda lo que todos deben saber para no perjudicar el reclamo ni ir contra un arreglo o contra lo resuelto por la
autoridad competente (SEPS u otra):

  * Aviso en la ficha del socio, visible para todos: causa (estafa, suplantación de identidad, de firmas, novación sin
    firma… lista ampliable), origen, número de trámite, estado y el detalle completo.
  * «Lo establecido»: qué se puede y qué no se puede hacer, con una de tres reglas:
      - precaucion: se gestiona normal, leyendo lo establecido.
      - segun_establecido: cualquiera ayuda a gestionar, pero no se registran otros acuerdos ni demandas y no salen
        avisos automáticos de cobranza.
      - suspendida: sin contactos, gestión automática, acuerdos normales ni demandas; solo el administrador gestiona.
    Antes de guardar una gestión, un acuerdo o una demanda de ese socio, el CRM recuerda lo establecido.
  * Documentos en espacios fijos (reclamo, respuesta, resolución u orden, cumplimiento, acuerdo, otros).
  * Novedades: cualquier usuario que ve al socio las agrega; nada se borra.
  * Acuerdo del reclamo (acuerdo de pago, acta transaccional, orden de la autoridad) con sus propias cuotas, APARTE de
    los saldos del CRM, con avisos al socio (horario legal), al administrador y al responsable.
  * Recordatorios con fecha y hora para la persona elegida y el administrador.
  * Tablero con filtros por fechas, mes y año, y exportación a Excel.

Solo el rol administrador crea o cambia el aviso, lo establecido, los documentos, el acuerdo y los recordatorios.
"""
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html import escape

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from . import exportar
from .auth import operaciones_visibles, puede_ver_socio, rol_requerido
from .models import (DOCS_RECLAMO, ESTADOS_RECLAMO_ATENDIDO, NOMBRES_REGLA, REGLA_ATENDIDO, ESTADOS_ACUERDO_RECLAMO, ESTADOS_RECLAMO, ORIGENES_RECLAMO,
                     REGLAS_RECLAMO, REGLAS_RECLAMO_DETALLE, TIPOS_ACUERDO_RECLAMO, Acuerdo, AcuerdoReclamo, Catalogo,
                     CuotaReclamo, Documento, EnvioCorreo, Notificacion, Operacion, Reclamo, ReclamoNovedad,
                     ReclamoRecordatorio, Socio, User, db)
from .utils import a_fecha, ahora, auditar, dinero, fecha_txt, hoy

bp = Blueprint("reclamos", __name__)

ROLES_RECLAMOS = ("admin",)  # decisión de José (20-12-2026): solo el administrador crea o cambia reclamos
ROLES_TABLERO = ("admin", "lider")
ORDEN_REGLA = {"suspendida": 0, "segun_establecido": 1, REGLA_ATENDIDO: 2, "precaucion": 3}
REGLAS_QUE_FRENAN = ("segun_establecido", "suspendida", REGLA_ATENDIDO)  # sin avisos automáticos de cobranza
REGLAS_QUE_BLOQUEAN = ("segun_establecido", "suspendida")  # sin acuerdos normales ni demandas
COLORES_REGLA = {"precaucion": "#b58100", "segun_establecido": "#6f42c1", "suspendida": "#b00020",
                 REGLA_ATENDIDO: "#c25e00"}
FONDOS_REGLA = {"precaucion": "#fff8e1", "segun_establecido": "#f3ecfd", "suspendida": "#fdecee",
                REGLA_ATENDIDO: "#fff1e6"}


def puede_administrar(usuario):
    return bool(usuario and usuario.is_authenticated and usuario.rol in ROLES_RECLAMOS)


def causas():
    return Catalogo.valores("tipo_reclamo") or ["Otro"]


# --------------------------------------------------------------------------
# Consultas que usan las demás pantallas
# --------------------------------------------------------------------------
def reclamos_abiertos(socio_ids):
    """{socio_id: [reclamos no cerrados]} para marcar los casos en las listas (el más restrictivo primero)."""
    res = {}
    if not socio_ids:
        return res
    for r in Reclamo.query.filter(Reclamo.socio_id.in_(list(socio_ids)), Reclamo.cerrado.isnot(True)) \
            .order_by(Reclamo.fecha.desc()):
        if r.activo:
            res.setdefault(r.socio_id, []).append(r)
    for lista in res.values():
        lista.sort(key=lambda r: ORDEN_REGLA[r.regla_efectiva])
    return res


def reclamo_del_caso(operacion):
    """El reclamo abierto más restrictivo que afecta a la operación, o None."""
    if operacion is None:
        return None
    lista = [r for r in reclamos_abiertos([operacion.socio_id]).get(operacion.socio_id, []) if r.afecta(operacion.id)]
    return lista[0] if lista else None


def regla_del_caso(operacion):
    r = reclamo_del_caso(operacion)
    return r.regla_efectiva if r else None


def frena_automaticos(operacion):
    """True si los avisos automáticos de cobranza y la gestión automática no deben salir para este caso."""
    return regla_del_caso(operacion) in REGLAS_QUE_FRENAN or condonacion_por_aplicar(operacion)


def condonacion_por_aplicar(operacion):
    """True si el socio ya cumplió su acuerdo o acta con condonación: el saldo que sigue en el core es lo condonado y
    no se cobra. Termina cuando la cooperativa lo aplica y la operación sale de la cartera."""
    if operacion is None:
        return False
    ultimo = Acuerdo.query.filter(Acuerdo.operacion_id == operacion.id, Acuerdo.estado != "anulado") \
        .order_by(Acuerdo.id.desc()).first()
    if ultimo and acuerdo_condonado(ultimo):
        return True
    return any(r.afecta(operacion.id) and r.condonacion_por_aplicar and anterior_al_reclamo(operacion, r)
               for r in Reclamo.query.filter(Reclamo.socio_id == operacion.socio_id, Reclamo.cerrado.isnot(True)))


def acuerdo_condonado(acuerdo):
    """Acta o acuerdo ya cumplido en que se pactó una condonación (con su motivo, si no es acta)."""
    return bool(acuerdo.estado == "cumplido" and (acuerdo.valor_condonado or 0) > 0
                and (acuerdo.tipo == "acta" or acuerdo.motivo_condonacion))


def anterior_al_reclamo(operacion, reclamo):
    """Un crédito que llegó después del reclamo no queda frenado por una condonación que no le corresponde."""
    return bool(reclamo.operacion_id or not operacion.creado or not reclamo.creado
                or operacion.creado <= reclamo.creado)


def caso_reservado(usuario, operacion):
    """True si la cobranza del caso está suspendida por un reclamo y el usuario no es administrador."""
    if usuario.rol in ROLES_RECLAMOS:
        return False
    return regla_del_caso(operacion) == "suspendida"


def exigir_no_reservado(operacion):
    if caso_reservado(current_user, operacion):
        raise ValueError("Este socio tiene un reclamo con la cobranza suspendida: solo el administrador puede "
                         "gestionarlo. Lea lo establecido en el aviso del reclamo.")


def bloqueo_acuerdo(usuario, operacion):
    """Mensaje si el reclamo no permite registrar acuerdos normales (o None)."""
    if usuario.rol in ROLES_RECLAMOS:
        return None
    r = reclamo_del_caso(operacion)
    if r and r.regla_efectiva in REGLAS_QUE_BLOQUEAN:
        return (f"El socio tiene un reclamo ({r.causa_nombre}) con la regla «{r.regla_corta}»: no se registran otros "
                "acuerdos. Respete lo establecido en el reclamo.")
    return None


def bloqueo_demanda(operacion):
    """Mensaje si el reclamo no permite demandar (o None). Aplica a todos: el administrador cambia la regla."""
    r = reclamo_del_caso(operacion)
    if r and r.regla_efectiva in REGLAS_QUE_BLOQUEAN:
        return f"Tiene un reclamo abierto ({r.causa_nombre}) con la regla «{r.regla_corta}»: no se demanda."
    return None


def _socios_visibles(usuario):
    """None = todos; si no, el conjunto de socios que el usuario ve."""
    if usuario.ve_todo:
        return None
    ops = operaciones_visibles(usuario, db.session.query(Operacion.socio_id))
    return {sid for (sid,) in ops}


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------
def _texto(nombre, largo=None):
    v = (request.form.get(nombre) or "").strip()
    return (v[:largo] if largo else v) or None


def _decimal(valor):
    if valor in (None, ""):
        return None
    try:
        return Decimal(str(valor).replace("$", "").replace(" ", "").replace(",", ".")).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(f"Valor no válido: {valor}")


def _usuario_activo(uid):
    return User.query.filter_by(id=uid, activo=True).first() if uid else None


def _novedad(reclamo, texto, usuario=None, documento=None, automatica=False):
    n = ReclamoNovedad(reclamo_id=reclamo.id, texto=texto[:4000], usuario_id=usuario.id if usuario else None,
                       documento_id=documento.id if documento else None, automatica=automatica)
    db.session.add(n)
    return n


def _guardar_archivo(reclamo, archivo, clave, descripcion=None):
    from .views import _guardar_documento

    doc = _guardar_documento(archivo, reclamo.socio_id, reclamo.operacion_id, f"Reclamo: {DOCS_RECLAMO[clave]}",
                             (descripcion or f"{reclamo.tipo_nombre} {reclamo.numero_tramite or ''}").strip()[:300])
    doc.reclamo_id = reclamo.id
    return doc


def documentos_por_espacio(reclamo):
    """{clave: [documentos]} según los espacios fijos del reclamo."""
    nombres = {f"Reclamo: {v}": k for k, v in DOCS_RECLAMO.items()}
    res = {k: [] for k in DOCS_RECLAMO}
    for d in Documento.query.filter_by(reclamo_id=reclamo.id).order_by(Documento.fecha.desc()):
        res[nombres.get(d.tipo, "otro")].append(d)
    return res


def _ruta_volver(reclamo):
    return url_for("reclamos.ver", reclamo_id=reclamo.id)


# --------------------------------------------------------------------------
# Expediente del reclamo
# --------------------------------------------------------------------------
@bp.route("/socio/<int:socio_id>/reclamo", methods=["POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def nuevo(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    reclamo = Reclamo(socio_id=socio.id, usuario_id=current_user.id)
    try:
        _aplicar_formulario(reclamo, socio, nuevo=True)
        db.session.add(reclamo)
        db.session.flush()
        _novedad(reclamo, f"{reclamo.tipo_nombre} registrado: {reclamo.causa_nombre}. Estado: {reclamo.estado_nombre}. "
                          f"Regla: {reclamo.regla_corta}.", current_user, automatica=True)
        for clave in DOCS_RECLAMO:
            for archivo in request.files.getlist(f"doc_{clave}"):
                if archivo and archivo.filename:
                    _guardar_archivo(reclamo, archivo, clave)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(url_for("main.ficha", socio_id=socio.id))
    auditar("Reclamo", f"{socio.cedula}: registrado ({reclamo.causa_nombre}, {reclamo.regla_corta})")
    db.session.commit()
    flash("Reclamo registrado. Todos los que atienden al socio verán el aviso y lo establecido.", "success")
    return redirect(_ruta_volver(reclamo))


def _aplicar_formulario(reclamo, socio, nuevo=False):
    f = request.form
    op_id = f.get("operacion_id", type=int)
    if op_id and not Operacion.query.filter_by(id=op_id, socio_id=socio.id).first():
        abort(400)
    causa = (f.get("causa") or "").strip()
    if not causa:
        raise ValueError("Elija la causa del reclamo.")
    if causa == "Otro" and not (f.get("causa_detalle") or "").strip():
        raise ValueError("Escriba de qué se trata el reclamo (eligió «Otro»).")
    regla = f.get("regla") if f.get("regla") in REGLAS_RECLAMO else (reclamo.regla or "suspendida")
    estado = f.get("estado") if f.get("estado") in ESTADOS_RECLAMO else "en_tramite"
    comentario = _texto("comentario_cierre")
    if estado in ESTADOS_RECLAMO_ATENDIDO and not comentario:
        raise ValueError("Escriba un breve comentario de la causa: se mostrará a todos en la ficha del socio.")
    reclamo.operacion_id = op_id or None
    reclamo.tipo = "denuncia" if f.get("tipo") == "denuncia" else "reclamo"
    reclamo.causa = causa[:120]
    reclamo.causa_detalle = _texto("causa_detalle", 300)
    reclamo.origen = _texto("origen", 80)
    reclamo.numero_tramite = _texto("numero_tramite", 80)
    reclamo.fecha = a_fecha(f.get("fecha")) or reclamo.fecha or hoy()
    for campo in ("motivo", "respuesta", "resolucion", "instrucciones"):
        setattr(reclamo, campo, _texto(campo))
    reclamo.fecha_resolucion = a_fecha(f.get("fecha_resolucion"))
    reclamo.monto_controversia = _decimal(f.get("monto_controversia"))
    reclamo.plazo_cumplimiento = a_fecha(f.get("plazo_cumplimiento"))
    reclamo.fecha_cumplimiento = a_fecha(f.get("fecha_cumplimiento"))
    reclamo.responsable_id = (_usuario_activo(f.get("responsable_id", type=int)) or current_user).id
    reclamo.regla = regla
    if estado != reclamo.estado_efectivo or not reclamo.fecha_resultado:
        reclamo.fecha_resultado = hoy() if estado != "en_tramite" else None
    reclamo.estado = estado
    reclamo.comentario_cierre = comentario
    reclamo.cerrado = estado == "improcedente"
    # Campos de la versión anterior, coherentes con la regla (otros módulos antiguos los leen)
    reclamo.solo_administracion = regla == "suspendida"
    if not reclamo.calificacion:
        reclamo.calificacion = "en_tramite"
    if not reclamo.instrucciones:
        raise ValueError("Escriba lo establecido: qué se puede y qué no se puede hacer con el socio.")


@bp.route("/reclamo/<int:reclamo_id>")
@login_required
def ver(reclamo_id):
    reclamo = db.get_or_404(Reclamo, reclamo_id)
    socio = reclamo.socio
    if not puede_ver_socio(current_user, socio):
        abort(403)
    contexto = datos_ficha(socio.id)
    contexto.pop("reclamos")
    return render_template(
        "reclamos/ver.html", r=reclamo, socio=socio, docs=documentos_por_espacio(reclamo), DOCS=DOCS_RECLAMO,
        novedades=reclamo.novedades.all(), recordatorios=reclamo.recordatorios.all(),
        acuerdos=reclamo.acuerdos_reclamo.all(), acuerdos_crm=Acuerdo.query.filter_by(reclamo_id=reclamo.id).all(),
        puede=puede_administrar(current_user), TIPOS_ACUERDO=TIPOS_ACUERDO_RECLAMO,
        ESTADOS_ACUERDO=ESTADOS_ACUERDO_RECLAMO, operaciones=socio.operaciones.all(), usuarios=_usuarios(),
        saldo_crm=_saldo_crm(reclamo), hoy_=hoy(), **contexto)


def _usuarios():
    return User.query.filter_by(activo=True).order_by(User.nombre).all()


def _saldo_crm(reclamo):
    q = Operacion.query.filter_by(socio_id=reclamo.socio_id, estado="activa")
    if reclamo.operacion_id:
        q = q.filter(Operacion.id == reclamo.operacion_id)
    return sum((o.saldo_total or 0) for o in q)


@bp.route("/reclamo/<int:reclamo_id>", methods=["POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def editar(reclamo_id):
    reclamo = db.get_or_404(Reclamo, reclamo_id)
    antes = (reclamo.estado_efectivo, reclamo.regla_efectiva, reclamo.instrucciones or "", reclamo.resolucion or "")
    try:
        _aplicar_formulario(reclamo, reclamo.socio)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(_ruta_volver(reclamo))
    cambios = []
    if antes[0] != reclamo.estado_efectivo:
        cambios.append(f"resultado del reclamo: {ESTADOS_RECLAMO.get(antes[0])} → {reclamo.estado_nombre}"
                       + (f" ({reclamo.comentario_cierre})" if reclamo.comentario_cierre else ""))
    if antes[1] != reclamo.regla_efectiva:
        cambios.append(f"regla: {NOMBRES_REGLA[antes[1]]} → {reclamo.regla_corta}")
    if antes[2] != (reclamo.instrucciones or ""):
        cambios.append(f"lo establecido: «{reclamo.instrucciones}»")
    if antes[3] != (reclamo.resolucion or "") and reclamo.resolucion:
        cambios.append(f"resolución u orden: «{reclamo.resolucion}»")
    if cambios:
        _novedad(reclamo, "Cambió " + "; ".join(cambios) + ".", current_user, automatica=True)
    auditar("Reclamo", f"{reclamo.socio.cedula}: actualizado ({'; '.join(cambios) or 'datos'})")
    db.session.commit()
    flash("Reclamo actualizado.", "success")
    return redirect(_ruta_volver(reclamo))


@bp.route("/reclamo/<int:reclamo_id>/documento", methods=["POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def documento(reclamo_id):
    reclamo = db.get_or_404(Reclamo, reclamo_id)
    clave = request.form.get("espacio") if request.form.get("espacio") in DOCS_RECLAMO else "otro"
    archivos = [a for a in request.files.getlist("archivo") if a and a.filename]
    if not archivos:
        flash("Elija el archivo.", "warning")
        return redirect(_ruta_volver(reclamo) + "#documentos")
    try:
        for archivo in archivos:
            doc = _guardar_archivo(reclamo, archivo, clave, _texto("descripcion", 300))
            db.session.flush()
            _novedad(reclamo, f"Documento cargado en «{DOCS_RECLAMO[clave]}»: {doc.nombre_original}", current_user,
                     documento=doc, automatica=True)
        if clave == "cumplimiento" and not reclamo.fecha_cumplimiento:
            reclamo.fecha_cumplimiento = hoy()
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(_ruta_volver(reclamo) + "#documentos")
    auditar("Reclamo", f"{reclamo.socio.cedula}: documento {DOCS_RECLAMO[clave]}")
    db.session.commit()
    flash("Documento cargado al reclamo y a los documentos del socio.", "success")
    return redirect(_ruta_volver(reclamo) + "#documentos")


@bp.route("/reclamo/<int:reclamo_id>/novedad", methods=["POST"])
@login_required
def novedad(reclamo_id):
    """Cualquier usuario que ve al socio agrega una novedad (con adjunto opcional)."""
    reclamo = db.get_or_404(Reclamo, reclamo_id)
    if not puede_ver_socio(current_user, reclamo.socio):
        abort(403)
    texto = _texto("texto", 4000)
    if not texto:
        flash("Escriba la novedad.", "warning")
        return redirect(_ruta_volver(reclamo) + "#novedades")
    doc = None
    archivo = request.files.get("archivo")
    try:
        if archivo and archivo.filename:
            doc = _guardar_archivo(reclamo, archivo, "otro", texto[:300])
            db.session.flush()
        _novedad(reclamo, texto, current_user, documento=doc)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(_ruta_volver(reclamo) + "#novedades")
    db.session.commit()
    flash("Novedad registrada: la verán todos los que atienden al socio.", "success")
    return redirect(request.form.get("volver") or (_ruta_volver(reclamo) + "#novedades"))


# --------------------------------------------------------------------------
# Recordatorios
# --------------------------------------------------------------------------
@bp.route("/reclamo/<int:reclamo_id>/recordatorio", methods=["POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def recordatorio(reclamo_id):
    reclamo = db.get_or_404(Reclamo, reclamo_id)
    fecha, texto = a_fecha(request.form.get("fecha")), _texto("texto", 300)
    hora = (request.form.get("hora") or "").strip()[:5] or None
    if not fecha or not texto:
        flash("Escriba qué hay que hacer y la fecha del recordatorio.", "warning")
        return redirect(_ruta_volver(reclamo) + "#recordatorios")
    para = _usuario_activo(request.form.get("para_id", type=int)) or reclamo.responsable or current_user
    rec = ReclamoRecordatorio(reclamo_id=reclamo.id, fecha=fecha, hora=hora, texto=texto, para_id=para.id,
                              creado_por_id=current_user.id)
    db.session.add(rec)
    _novedad(reclamo, f"Recordatorio para {para.nombre} el {fecha_txt(fecha)}{' a las ' + hora if hora else ''}: {texto}",
             current_user, automatica=True)
    db.session.commit()
    flash(f"Recordatorio creado para {para.nombre}.", "success")
    return redirect(_ruta_volver(reclamo) + "#recordatorios")


@bp.route("/reclamo/recordatorio/<int:rec_id>/hecho", methods=["POST"])
@login_required
def recordatorio_hecho(rec_id):
    rec = db.get_or_404(ReclamoRecordatorio, rec_id)
    if not (puede_administrar(current_user) or rec.para_id == current_user.id):
        abort(403)
    if not rec.hecho:
        rec.hecho, rec.hecho_por_id, rec.hecho_en = True, current_user.id, ahora()
        rec.nota = _texto("nota", 300)
        _novedad(rec.reclamo, f"Hecho: {rec.texto}" + (f". {rec.nota}" if rec.nota else ""), current_user,
                 automatica=True)
        db.session.commit()
        flash("Recordatorio marcado como hecho.", "success")
    return redirect(request.form.get("volver") or (_ruta_volver(rec.reclamo) + "#recordatorios"))


# --------------------------------------------------------------------------
# Acuerdo del reclamo (aparte de los saldos del CRM)
# --------------------------------------------------------------------------
def _sumar_meses(f, meses):
    import calendar

    m = f.month - 1 + meses
    anio, mes = f.year + m // 12, m % 12 + 1
    return date(anio, mes, min(f.day, calendar.monthrange(anio, mes)[1]))


def leer_tabla(archivo):
    """Cuotas de una tabla de amortización en Excel: la primera columna con fechas y la de valores (la última columna
    numérica de cada fila, que suele ser el dividendo o la cuota total). Devuelve [(fecha, valor)]."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(archivo, data_only=True, read_only=True)
    except Exception:
        raise ValueError("No se pudo leer la tabla de amortización: súbala en Excel (.xlsx).")
    filas = []
    for fila in wb.active.iter_rows(values_only=True):
        fecha = next((v.date() if isinstance(v, datetime) else v for v in fila if isinstance(v, (date, datetime))), None)
        numeros = [v for v in fila if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)]
        if fecha and numeros and float(numeros[-1]) > 0:
            filas.append((fecha, Decimal(str(numeros[-1])).quantize(Decimal("0.01"))))
    if not filas:
        raise ValueError("La tabla no tiene filas con fecha y valor.")
    return filas


def _cuotas_del_formulario():
    f = request.form
    tabla = request.files.get("tabla")
    if f.get("modo_cuotas") == "excel":
        if not (tabla and tabla.filename):
            raise ValueError("Suba la tabla de amortización en Excel o elija otra forma de registrar las cuotas.")
        filas = leer_tabla(tabla)
        tabla.seek(0)
        return filas
    if f.get("modo_cuotas") == "manual":
        filas = []
        for linea in (f.get("cuotas_texto") or "").splitlines():
            partes = [p for p in linea.replace(";", "\t").replace(",", "\t").split("\t") if p.strip()]
            if len(partes) >= 2:
                fecha = a_fecha(partes[0].strip())
                if not fecha:
                    raise ValueError(f"Fecha no válida en la línea: {linea}")
                filas.append((fecha, _decimal(partes[-1])))
        if not filas:
            raise ValueError("Pegue las cuotas: una por línea, con fecha y valor.")
        return filas
    n = f.get("numero_cuotas", type=int) or 0
    if n <= 0:
        return []
    total = _decimal(f.get("monto_acordado"))
    primera = a_fecha(f.get("fecha_primera_cuota"))
    if not total or not primera:
        raise ValueError("Para las cuotas iguales escriba el monto acordado y la fecha de la primera cuota.")
    base = (total / n).quantize(Decimal("0.01"))
    filas = [(_sumar_meses(primera, i), base) for i in range(n)]
    filas[-1] = (filas[-1][0], total - base * (n - 1))
    return filas


@bp.route("/reclamo/<int:reclamo_id>/acuerdo", methods=["POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def acuerdo(reclamo_id):
    reclamo = db.get_or_404(Reclamo, reclamo_id)
    f = request.form
    try:
        cuotas = _cuotas_del_formulario()
        monto = _decimal(f.get("monto_acordado"))
        if monto is None and cuotas:
            monto = sum(v for _, v in cuotas)
        a = AcuerdoReclamo(reclamo_id=reclamo.id, socio_id=reclamo.socio_id, usuario_id=current_user.id,
                           fecha=a_fecha(f.get("fecha")) or hoy(),
                           tipo=f.get("tipo") if f.get("tipo") in TIPOS_ACUERDO_RECLAMO else "acuerdo_pago",
                           descripcion=_texto("descripcion"), monto_acordado=monto,
                           monto_condonado=_decimal(f.get("monto_condonado")), saldo_crm=_saldo_crm(reclamo),
                           avisar_socio=bool(f.get("avisar_socio")))
        if not a.descripcion:
            raise ValueError("Describa qué se acordó o qué ordenó la autoridad.")
        db.session.add(a)
        db.session.flush()
        for i, (fecha, valor) in enumerate(sorted(cuotas), start=1):
            db.session.add(CuotaReclamo(acuerdo_id=a.id, numero=i, fecha=fecha, monto=valor))
        for campo, desc in (("tabla", "Tabla de amortización"), ("archivo", None)):
            for archivo in request.files.getlist(campo):
                if archivo and archivo.filename:
                    _guardar_archivo(reclamo, archivo, "acuerdo", desc or f"{a.tipo_nombre} del {fecha_txt(a.fecha)}")
        if reclamo.estado_efectivo != "con_acuerdo":
            reclamo.estado, reclamo.fecha_resultado, reclamo.cerrado = "con_acuerdo", hoy(), False
        _novedad(reclamo, f"{a.tipo_nombre} registrado: {a.descripcion}"
                          + (f" Monto acordado {dinero(monto)}." if monto is not None else "")
                          + (f" {len(cuotas)} cuota(s), la primera el {fecha_txt(min(cuotas)[0])}." if cuotas else ""),
                 current_user, automatica=True)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(_ruta_volver(reclamo) + "#acuerdo")
    auditar("Reclamo", f"{reclamo.socio.cedula}: {a.tipo_nombre} del reclamo")
    db.session.commit()
    flash(f"{a.tipo_nombre} del reclamo registrado. No cambia los saldos del CRM.", "success")
    return redirect(_ruta_volver(reclamo) + "#acuerdo")


@bp.route("/reclamo/acuerdo/<int:acuerdo_id>/pago", methods=["POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def pago_cuota(acuerdo_id):
    a = db.get_or_404(AcuerdoReclamo, acuerdo_id)
    cuota = db.get_or_404(CuotaReclamo, request.form.get("cuota_id", type=int))
    if cuota.acuerdo_id != a.id:
        abort(400)
    try:
        valor = _decimal(request.form.get("valor")) or cuota.pendiente
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(_ruta_volver(a.reclamo) + "#acuerdo")
    cuota.monto_pagado = (cuota.monto_pagado or 0) + valor
    cuota.fecha_pago = a_fecha(request.form.get("fecha")) or hoy()
    cuota.registrado_por_id = current_user.id
    if all(c.pagada for c in a.cuotas):
        a.estado = "cumplido"
        db.session.flush()
        if not a.reclamo.activo:
            _novedad(a.reclamo, "Acuerdo del reclamo cumplido: la cobranza vuelve a la normalidad.", current_user,
                     automatica=True)
    elif a.estado == "incumplido" and not a.cuotas_vencidas:
        a.estado = "vigente"
    _novedad(a.reclamo, f"Pago de la cuota {cuota.numero} del {a.tipo_nombre.lower()}: {dinero(valor)} el "
                        f"{fecha_txt(cuota.fecha_pago)}.", current_user, automatica=True)
    db.session.commit()
    flash("Pago registrado en el acuerdo del reclamo.", "success")
    return redirect(_ruta_volver(a.reclamo) + "#acuerdo")


@bp.route("/reclamo/acuerdo/<int:acuerdo_id>/estado", methods=["POST"])
@login_required
@rol_requerido(*ROLES_RECLAMOS)
def estado_acuerdo(acuerdo_id):
    a = db.get_or_404(AcuerdoReclamo, acuerdo_id)
    nuevo_estado = request.form.get("estado")
    if nuevo_estado not in ESTADOS_ACUERDO_RECLAMO:
        abort(400)
    a.estado, a.motivo_estado = nuevo_estado, _texto("motivo", 300)
    db.session.flush()
    if not a.reclamo.activo:
        _novedad(a.reclamo, "Acuerdo del reclamo cumplido: la cobranza vuelve a la normalidad.", current_user,
                 automatica=True)
    _novedad(a.reclamo, f"{a.tipo_nombre} quedó {a.estado_nombre.lower()}" + (f": {a.motivo_estado}" if a.motivo_estado
                                                                             else "."), current_user, automatica=True)
    db.session.commit()
    flash(f"El acuerdo del reclamo quedó {a.estado_nombre.lower()}.", "success")
    return redirect(_ruta_volver(a.reclamo) + "#acuerdo")


# --------------------------------------------------------------------------
# Tablero
# --------------------------------------------------------------------------
def _periodo(f):
    """(desde, hasta) según los filtros: rango de fechas, mes (AAAA-MM), año o día."""
    if f.get("dia"):
        d = a_fecha(f["dia"])
        return d, d
    if f.get("mes"):
        try:
            anio, mes = (int(x) for x in f["mes"].split("-"))
            ini = date(anio, mes, 1)
            return ini, _sumar_meses(ini, 1) - timedelta(days=1)
        except ValueError:
            pass
    if f.get("anio", "").isdigit():
        anio = int(f["anio"])
        return date(anio, 1, 1), date(anio, 12, 31)
    return a_fecha(f.get("desde")), a_fecha(f.get("hasta"))


def _filtrar(f):
    q = Reclamo.query.join(Socio)
    desde, hasta = _periodo(f)
    if desde:
        q = q.filter(Reclamo.fecha >= desde)
    if hasta:
        q = q.filter(Reclamo.fecha <= hasta)
    if f.get("causa"):
        q = q.filter(Reclamo.causa == f["causa"])
    if f.get("origen"):
        q = q.filter(Reclamo.origen == f["origen"])
    if f.get("q"):
        patron = f"%{f['q'].strip()}%"
        q = q.filter(or_(Socio.cedula.like(patron), Socio.nombre.ilike(patron), Reclamo.numero_tramite.ilike(patron)))
    reclamos = q.order_by(Reclamo.fecha.desc(), Reclamo.id.desc()).all()
    if f.get("estado") == "abiertos":
        reclamos = [r for r in reclamos if r.activo]
    elif f.get("estado") in ESTADOS_RECLAMO:
        reclamos = [r for r in reclamos if r.estado_efectivo == f["estado"]]
    if f.get("regla") in NOMBRES_REGLA:
        reclamos = [r for r in reclamos if r.regla_efectiva == f["regla"] and r.activo]
    return reclamos, (desde, hasta)


def _mes(d):
    return f"{d.year}-{d.month:02d}"


def resumen(reclamos, desde=None, hasta=None):
    ids = [r.id for r in reclamos] or [0]
    abiertos = [r for r in reclamos if r.activo]
    acuerdos = AcuerdoReclamo.query.filter(AcuerdoReclamo.reclamo_id.in_(ids)).all()
    activos = [a for a in acuerdos if a.estado in ("vigente", "incumplido")]
    recs = ReclamoRecordatorio.query.filter(ReclamoRecordatorio.reclamo_id.in_(ids),
                                            ReclamoRecordatorio.hecho.isnot(True)).all()
    h = hoy()
    # Evolución mensual: 12 meses hasta el fin del periodo (o hasta hoy)
    fin = hasta or h
    meses = [_mes(_sumar_meses(date(fin.year, fin.month, 1), -i)) for i in range(11, -1, -1)]
    todos = Reclamo.query.with_entities(Reclamo.fecha, Reclamo.cerrado, Reclamo.actualizado).all()
    nuevos_mes = Counter(_mes(f) for f, _, _ in todos if f)
    cerrados_mes = Counter(_mes(a.date()) for _, c, a in todos if c and a)
    # Comparativo año contra año (reclamos nuevos por mes)
    anios = sorted({f.year for f, _, _ in todos if f})[-3:]
    por_anio = {a: [sum(1 for f, _, _ in todos if f and f.year == a and f.month == m) for m in range(1, 13)]
                for a in anios}
    return {
        "total": len(reclamos), "abiertos": len(abiertos), "cerrados": len(reclamos) - len(abiertos),
        "por_regla": {k: sum(1 for r in abiertos if r.regla_efectiva == k) for k in NOMBRES_REGLA},
        "por_estado": {k: sum(1 for r in reclamos if r.estado_efectivo == k) for k in ESTADOS_RECLAMO},
        "por_causa": Counter(r.causa_nombre if r.causa != "Otro" else "Otro" for r in reclamos).most_common(),
        "por_origen": Counter(r.origen or "Sin origen" for r in reclamos).most_common(),
        "monto_controversia": sum((r.monto_controversia or 0) for r in abiertos),
        "dias_promedio": round(sum(r.dias_abierto for r in abiertos) / len(abiertos)) if abiertos else 0,
        "plazos_vencidos": [r for r in abiertos if r.plazo_vencido],
        "acuerdos": len(acuerdos), "acuerdos_activos": len(activos),
        "acuerdos_por_estado": {k: sum(1 for a in acuerdos if a.estado == k) for k in ESTADOS_ACUERDO_RECLAMO},
        "acuerdos_por_tipo": Counter(a.tipo_nombre for a in acuerdos).most_common(),
        "incumplidos": [a for a in activos if a.cuotas_vencidas],
        "monto_acordado": sum((a.monto_acordado or 0) for a in activos),
        "pagado_acuerdos": sum(a.total_pagado for a in acuerdos),
        "diferencia_crm": sum((a.diferencia_crm or 0) for a in activos),
        "condonado": sum((a.monto_condonado or 0) for a in acuerdos),
        "recordatorios_vencidos": [x for x in recs if x.fecha < h],
        "recordatorios_hoy": [x for x in recs if x.fecha == h],
        "meses": meses, "nuevos_mes": [nuevos_mes.get(m, 0) for m in meses],
        "cerrados_mes": [cerrados_mes.get(m, 0) for m in meses], "por_anio": por_anio,
        "periodo": (desde, hasta),
    }


@bp.route("/reclamos")
@login_required
@rol_requerido(*ROLES_TABLERO)
def lista():
    f = request.args
    reclamos, (desde, hasta) = _filtrar(f)
    anios = sorted({x.year for (x,) in db.session.query(Reclamo.fecha) if x} | {hoy().year}, reverse=True)
    return render_template("reclamos/lista.html", reclamos=reclamos, R=resumen(reclamos, desde, hasta), f=f,
                           REGLAS=NOMBRES_REGLA, ESTADOS=ESTADOS_RECLAMO, CAUSAS=causas(), ORIGENES=ORIGENES_RECLAMO,
                           COLORES=COLORES_REGLA, anios=anios, filtrado=any(v for k, v in f.items()),
                           puede=puede_administrar(current_user))


@bp.route("/reclamos/exportar")
@login_required
@rol_requerido(*ROLES_TABLERO)
def exportar_lista():
    reclamos, (desde, hasta) = _filtrar(request.args)
    R = resumen(reclamos, desde, hasta)
    ids = [r.id for r in reclamos] or [0]
    acuerdos = AcuerdoReclamo.query.filter(AcuerdoReclamo.reclamo_id.in_(ids)).order_by(AcuerdoReclamo.fecha).all()
    resumen_filas = [
        ["Periodo", f"{fecha_txt(desde) if desde else 'inicio'} a {fecha_txt(hasta) if hasta else 'hoy'}"],
        ["Reclamos en el periodo", R["total"]], ["Vigentes (pesan sobre la gestión)", R["abiertos"]],
        ["Improcedentes o con acuerdo cumplido", R["cerrados"]],
        *[[f"Vigentes con regla: {NOMBRES_REGLA[k]}", v] for k, v in R["por_regla"].items()],
        *[[f"Estado: {ESTADOS_RECLAMO[k]}", v] for k, v in R["por_estado"].items()],
        ["Monto en controversia (abiertos)", float(R["monto_controversia"])],
        ["Días promedio abiertos", R["dias_promedio"]], ["Plazos de cumplimiento vencidos", len(R["plazos_vencidos"])],
        ["Acuerdos del reclamo", R["acuerdos"]], ["Acuerdos activos", R["acuerdos_activos"]],
        ["Acuerdos con cuotas vencidas", len(R["incumplidos"])], ["Monto acordado (activos)", float(R["monto_acordado"])],
        ["Pagado en acuerdos del reclamo", float(R["pagado_acuerdos"])],
        ["Diferencia con el saldo del CRM (activos)", float(R["diferencia_crm"])],
        ["Recordatorios vencidos", len(R["recordatorios_vencidos"])],
        *[[f"Causa: {c}", n] for c, n in R["por_causa"]], *[[f"Origen: {c}", n] for c, n in R["por_origen"]],
    ]
    hojas = [
        ("Resumen", ["Indicador", "Valor"], resumen_filas),
        ("Reclamos", ["Fecha", "Cédula", "Socio", "Operación", "Tipo", "Causa", "Origen", "N° trámite", "Estado",
                      "Regla", "Lo establecido", "Comentario de la causa (resultado)", "Fecha del resultado",
                      "Detalle del reclamo", "Respuesta", "Resolución u orden",
                      "Fecha resolución", "Monto en controversia", "Plazo de cumplimiento", "Fecha de cumplimiento",
                      "Días abierto", "Responsable", "Registrado por"],
         [[r.fecha, r.socio.cedula, r.socio.nombre, r.operacion.numero if r.operacion else "Todas", r.tipo_nombre,
           r.causa_nombre, r.origen, r.numero_tramite, r.estado_nombre, r.regla_corta if r.activo else "Cobranza normal",
           r.instrucciones, r.comentario_cierre, r.fecha_resultado, r.motivo,
           r.respuesta, r.resolucion, r.fecha_resolucion,
           float(r.monto_controversia) if r.monto_controversia is not None else None, r.plazo_cumplimiento,
           r.fecha_cumplimiento, r.dias_abierto, r.responsable.nombre if r.responsable else "",
           r.usuario.nombre if r.usuario else ""] for r in reclamos]),
        ("Acuerdos del reclamo", ["Fecha", "Cédula", "Socio", "Causa del reclamo", "Tipo", "Qué se acordó u ordenó",
                                  "Monto acordado", "Condonado o reconocido", "Saldo CRM al registrar",
                                  "Diferencia con el CRM", "Pagado", "Saldo del acuerdo", "Cuotas", "Cuotas vencidas",
                                  "Estado"],
         [[a.fecha, a.socio.cedula, a.socio.nombre, a.reclamo.causa_nombre, a.tipo_nombre, a.descripcion,
           _f(a.monto_acordado), _f(a.monto_condonado), _f(a.saldo_crm), _f(a.diferencia_crm), _f(a.total_pagado),
           _f(a.saldo), len(a.cuotas), len(a.cuotas_vencidas), a.estado_nombre] for a in acuerdos]),
        ("Cuotas", ["Cédula", "Socio", "Acuerdo", "N°", "Fecha", "Valor", "Pagado", "Fecha de pago", "Situación"],
         [[a.socio.cedula, a.socio.nombre, a.tipo_nombre, c.numero, c.fecha, _f(c.monto), _f(c.monto_pagado),
           c.fecha_pago, "Pagada" if c.pagada else ("Vencida" if c.fecha < hoy() else "Pendiente")]
          for a in acuerdos for c in a.cuotas]),
        ("Novedades", ["Fecha y hora", "Cédula", "Socio", "Causa del reclamo", "Novedad", "Usuario", "Automática"],
         [[n.fecha, n.reclamo.socio.cedula, n.reclamo.socio.nombre, n.reclamo.causa_nombre, n.texto,
           n.usuario.nombre if n.usuario else "", "Sí" if n.automatica else "No"]
          for n in ReclamoNovedad.query.filter(ReclamoNovedad.reclamo_id.in_(ids)).order_by(ReclamoNovedad.fecha)]),
        ("Recordatorios", ["Fecha", "Hora", "Cédula", "Socio", "Qué hacer", "Para", "Hecho", "Hecho por", "Nota"],
         [[x.fecha, x.hora, x.reclamo.socio.cedula, x.reclamo.socio.nombre, x.texto, x.para.nombre if x.para else "",
           "Sí" if x.hecho else ("Vencido" if x.vencido else "No"), x.hecho_por.nombre if x.hecho_por else "", x.nota]
          for x in ReclamoRecordatorio.query.filter(ReclamoRecordatorio.reclamo_id.in_(ids))
          .order_by(ReclamoRecordatorio.fecha)]),
        ("Evolución mensual", ["Mes", "Reclamos nuevos", "Reclamos cerrados"],
         [[m, n, c] for m, n, c in zip(R["meses"], R["nuevos_mes"], R["cerrados_mes"])]),
    ]
    if R["por_anio"]:
        anios = list(R["por_anio"])
        hojas.append(("Año contra año", ["Mes", *[str(a) for a in anios]],
                      [[nombre, *[R["por_anio"][a][i] for a in anios]] for i, nombre in enumerate(MESES)]))
    return exportar.libro("tablero_reclamos", hojas)


MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
         "Noviembre", "Diciembre"]


def _f(v):
    return float(v) if v is not None else None


# --------------------------------------------------------------------------
# Alertas en pantalla (las usa crm/alertas.py)
# --------------------------------------------------------------------------
def alertas_reclamos(usuario, fecha):
    """[(tipo, nivel, título, detalle, fecha, socio, operación)]"""
    res = []
    visibles = _socios_visibles(usuario)
    abiertos = [r for r in Reclamo.query.filter(Reclamo.cerrado.isnot(True))
                if (visibles is None or r.socio_id in visibles) and r.activo]
    for r in abiertos:
        for x in r.recordatorios.filter(ReclamoRecordatorio.hecho.isnot(True),
                                        ReclamoRecordatorio.fecha <= fecha + timedelta(days=1)):
            if usuario.rol in ROLES_RECLAMOS or x.para_id == usuario.id:
                nivel = "danger" if x.fecha < fecha else ("warning" if x.fecha == fecha else "info")
                res.append(("reclamo_recordatorio", nivel, "Recordatorio del reclamo",
                            f"{x.texto}{' · ' + x.hora if x.hora else ''} (para {x.para.nombre if x.para else '—'})",
                            x.fecha, r.socio, r.operacion))
        if r.plazo_cumplimiento and not r.fecha_cumplimiento and r.plazo_cumplimiento <= fecha + timedelta(days=5):
            res.append(("reclamo_plazo", "danger" if r.plazo_cumplimiento < fecha else "warning",
                        "Plazo para cumplir lo acordado u ordenado en el reclamo",
                        f"{r.causa_nombre}: vence el {fecha_txt(r.plazo_cumplimiento)}", r.plazo_cumplimiento,
                        r.socio, r.operacion))
        for a in r.acuerdos_reclamo.filter(AcuerdoReclamo.estado.in_(("vigente", "incumplido"))):
            venc = a.cuotas_vencidas
            if venc:
                res.append(("reclamo_cuota", "danger", "Acuerdo del reclamo con cuotas vencidas",
                            f"{len(venc)} cuota(s) sin pagar desde el {fecha_txt(venc[0].fecha)} "
                            f"({dinero(sum(c.pendiente for c in venc))})", venc[0].fecha, r.socio, r.operacion))
            else:
                prox = a.proxima_cuota
                if prox and prox.fecha <= fecha + timedelta(days=5):
                    res.append(("reclamo_cuota", "warning" if prox.fecha == fecha else "info",
                                "Cuota del acuerdo del reclamo", f"{dinero(prox.pendiente)} el {fecha_txt(prox.fecha)}",
                                prox.fecha, r.socio, r.operacion))
    return res


# --------------------------------------------------------------------------
# Avisos automáticos (agenda diaria)
# --------------------------------------------------------------------------
AVISO_SOCIO_DIAS_ANTES = (3, 1, 0)
AVISO_SOCIO_DIAS_ATRASO = (1, 5)


def _destinos(r):
    """Administradores, responsable del reclamo y responsables de las operaciones afectadas."""
    correos = {u.email for u in User.query.filter_by(rol="admin", activo=True) if u.email}
    if r.responsable and r.responsable.activo and r.responsable.email:
        correos.add(r.responsable.email)
    q = Operacion.query.filter_by(socio_id=r.socio_id, estado="activa")
    for op in q:
        if r.afecta(op.id) and op.asignado_a and op.asignado_a.activo and op.asignado_a.email:
            correos.add(op.asignado_a.email)
    return sorted(correos)


def _op_del_reclamo(r):
    return r.operacion or Operacion.query.filter_by(socio_id=r.socio_id, estado="activa").order_by(Operacion.id).first()


def _correo(r, clave, asunto, titulo, intro, filas):
    from .correo import _enlace_socio, _plantilla, enviar

    if EnvioCorreo.query.filter(EnvioCorreo.clave == clave,
                                EnvioCorreo.estado.in_(("enviado", "no_configurado", "sin_correo"))).first():
        return 0
    html = _plantilla(titulo, intro, [("Reclamo", ["Socio", "Causa", "Regla", "Lo establecido", "Detalle"],
                                       [[_enlace_socio(r.socio), escape(r.causa_nombre), escape(r.regla_corta),
                                         escape(r.instrucciones or ""), escape(filas)]])])
    reg = enviar(_destinos(r), asunto, html, "reclamo", clave=clave)
    return int(reg.estado == "enviado")


def enviar_avisos(fecha=None):
    """Lo llama la agenda diaria: recordatorios del día, plazos de cumplimiento, cuotas del acuerdo del reclamo (al
    socio, en horario legal y por los medios autorizados, y al administrador y responsables). Cada aviso sale una vez."""
    from .notificaciones import _canales, config as config_avisos, notificar

    fecha = fecha or hoy()
    c = config_avisos()
    canales = _canales(c.get("notif_reclamo_canales") or "correo,whatsapp,sms") or ["correo"]
    res = {"usuarios": 0, "socios": 0}
    for r in Reclamo.query.filter(Reclamo.cerrado.isnot(True)):
        # Recordatorios del día (y los vencidos, una sola vez)
        for x in r.recordatorios.filter(ReclamoRecordatorio.hecho.isnot(True), ReclamoRecordatorio.fecha <= fecha):
            from .correo import _plantilla, enviar

            clave = f"reclamo:rec:{x.id}:{'hoy' if x.fecha == fecha else 'vencido'}"
            if not EnvioCorreo.query.filter(EnvioCorreo.clave == clave,
                                            EnvioCorreo.estado.in_(("enviado", "no_configurado", "sin_correo"))).first():
                destinos = {u.email for u in User.query.filter_by(rol="admin", activo=True) if u.email}
                if x.para and x.para.email:
                    destinos.add(x.para.email)
                estado = "hoy" if x.fecha == fecha else f"vencido desde el {fecha_txt(x.fecha)}"
                html = _plantilla(f"Recordatorio del reclamo: {r.socio.nombre}",
                                  f"<b>{escape(x.texto)}</b>{' a las ' + escape(x.hora) if x.hora else ''} ({estado}). "
                                  f"Lo establecido: {escape(r.instrucciones or '')}", [])
                reg = enviar(sorted(destinos), f"Recordatorio del reclamo · {r.socio.nombre}", html, "reclamo",
                             clave=clave)
                res["usuarios"] += reg.estado == "enviado"
        # Plazo para cumplir lo acordado u ordenado: 3 días antes y vencido
        if r.plazo_cumplimiento and not r.fecha_cumplimiento:
            faltan = (r.plazo_cumplimiento - fecha).days
            if faltan in (3, 0, -1):
                res["usuarios"] += _correo(
                    r, f"reclamo:plazo:{r.id}:{r.plazo_cumplimiento.isoformat()}:{faltan}",
                    f"Reclamo: plazo de cumplimiento {'vencido' if faltan < 0 else 'el ' + fecha_txt(r.plazo_cumplimiento)}"
                    f" · {r.socio.nombre}", "Plazo para cumplir lo acordado u ordenado",
                    "Revise que se cumpla lo acordado o lo ordenado por la autoridad y cargue el respaldo del "
                    "cumplimiento en el reclamo.", f"Vence el {fecha_txt(r.plazo_cumplimiento)}")
        # Cuotas del acuerdo del reclamo
        op = _op_del_reclamo(r)
        for a in r.acuerdos_reclamo.filter(AcuerdoReclamo.estado.in_(("vigente", "incumplido"))):
            pendientes = [x for x in a.cuotas if not x.pagada]
            vencidas = [x for x in pendientes if x.fecha < fecha]
            if vencidas and a.estado == "vigente":
                a.estado = "incumplido"
                _novedad(r, f"{a.tipo_nombre}: cuota {vencidas[0].numero} vencida sin pago (el sistema lo marcó "
                            "incumplido).", automatica=True)
            for cuota in pendientes:
                faltan = (cuota.fecha - fecha).days
                atraso = -faltan
                if faltan in AVISO_SOCIO_DIAS_ANTES or atraso in AVISO_SOCIO_DIAS_ATRASO:
                    tipo = "reclamo_cuota" if faltan >= 0 else "reclamo_incumplido"
                    detalle = (f"Cuota {cuota.numero}: {dinero(cuota.pendiente)} el {fecha_txt(cuota.fecha)}"
                               + (f" ({atraso} día(s) de atraso)" if atraso > 0 else ""))
                    res["usuarios"] += _correo(
                        r, f"reclamo:cuota:{cuota.id}:{faltan}",
                        f"Acuerdo del reclamo: {'cuota vencida' if atraso > 0 else 'cuota por vencer'} · {r.socio.nombre}",
                        f"{a.tipo_nombre} del reclamo", "Este acuerdo es aparte de los saldos del CRM: respételo en "
                        "toda gestión con el socio.", detalle)
                    if a.avisar_socio and op and c.get(f"notif_{tipo}_activa", "1") == "1":
                        clave = f"reclamo:socio:{cuota.id}:{faltan}"
                        if not Notificacion.query.filter(Notificacion.clave.like(clave + ":%"),
                                                         Notificacion.estado.in_(("enviado", "simulado"))).first():
                            extra = {"cuota_valor": dinero(cuota.pendiente), "cuota_fecha": fecha_txt(cuota.fecha),
                                     "acuerdo_tipo": a.tipo_nombre.lower(), "dias_atraso": max(atraso, 0),
                                     "saldo_acuerdo": dinero(a.saldo)}
                            creadas = notificar(op, tipo, canales, clave=f"{clave}:{fecha.isoformat()}", c=c,
                                                extra=extra)
                            res["socios"] += sum(n.estado in ("enviado", "simulado") for n in creadas)
    db.session.commit()
    return res


# --------------------------------------------------------------------------
# Datos para la ficha del socio
# --------------------------------------------------------------------------
def datos_ficha(socio_id):
    reclamos = Reclamo.query.filter_by(socio_id=socio_id).order_by(Reclamo.cerrado, Reclamo.fecha.desc()).all()
    abiertos = sorted([r for r in reclamos if r.activo], key=lambda r: ORDEN_REGLA[r.regla_efectiva])
    return {"reclamos": reclamos, "reclamos_abiertos": abiertos, "REGLAS_RECLAMO": REGLAS_RECLAMO,
            "REGLAS_RECLAMO_DETALLE": REGLAS_RECLAMO_DETALLE, "ESTADOS_RECLAMO": ESTADOS_RECLAMO,
            "ORIGENES_RECLAMO": ORIGENES_RECLAMO, "CAUSAS_RECLAMO": causas(), "COLORES_REGLA": COLORES_REGLA,
            "FONDOS_REGLA": FONDOS_REGLA, "NOMBRES_REGLA": NOMBRES_REGLA,
            "reclamos_cerrados": [r for r in reclamos if not r.activo], "puede_reclamos": puede_administrar(current_user),
            "DOCS_RECLAMO_FORM": {k: v for k, v in DOCS_RECLAMO.items() if k != "acuerdo"},
            "usuarios_reclamo": _usuarios() if puede_administrar(current_user) else []}

