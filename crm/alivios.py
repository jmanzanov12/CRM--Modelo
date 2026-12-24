"""Alivios financieros: diferimiento extraordinario de cuotas (fenómeno El Niño, Res. JPRFM-2026-051-F) y otros.

Qué hace:
  * Registrar el alivio de una o varias operaciones del socio, con o sin documento de sustento (la solicitud física
    o electrónica, la aceptación expresa y la tabla de amortización actualizada). Los documentos quedan en el
    expediente del socio («Documentos cargados»), enlazados al alivio.
  * Carga masiva desde Excel (lo que reporta el core) y carga de las solicitudes en lote: cada archivo se asigna al
    socio por la cédula o el número de operación que tenga en el nombre o dentro del documento.
  * Mostrar en la ficha del socio si tiene alivio, cuándo concluye, la próxima cuota y la nueva última cuota.
  * Recuperación preventiva: cada mes, antes de que concluya el periodo y antes de la primera cuota, avisa al
    responsable, al administrador y al socio cuándo concluye el periodo diferido, la cuota y la fecha del próximo
    pago. Al socio solo dentro del horario legal de contacto (crm/cumplimiento.py).
  * Tablero: socios con alivio, alivios por abogado/gestor con sus fechas de vencimiento y alivios sin sustento.

Reglas de la norma que el CRM controla: hasta 90 días de diferimiento; una sola vez por socio en la entidad (puede
incluir varias operaciones en la misma solicitud); aceptación expresa y escrita del socio (si falta el documento,
queda la alerta «sin sustento»); la calificación de riesgo que tenía al diferir queda registrada.
"""
import os
import re
import tempfile
from collections import defaultdict
from datetime import date, timedelta
from html import escape

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from . import exportar
from .auth import operaciones_visibles, puede_cargar_cartera, puede_ver_operacion, rol_requerido
from .models import (CARTERA_POR_DEFECTO, ESTADOS_ALIVIO, MEDIOS_SOLICITUD, ORIGENES_ALIVIO, TIPOS_ALIVIO,
                     AlivioFinanciero, Catalogo, Configuracion, Documento, EnvioCorreo, Notificacion, Operacion, Socio,
                     User, db)
from .utils import (a_decimal, a_entero, a_fecha, ahora, auditar, dinero, fecha_txt, hoy,
                    limpiar_cedula, normalizar)

bp = Blueprint("alivios", __name__)

TIPO_DOCUMENTO = "Solicitud de alivio financiero"
DIAS_MAXIMO_NINO = 90  # Decreto Ejecutivo 529 y Res. JPRFM-2026-051-F, art. 4
ROLES_ADMIN = ("admin", "lider")

CONFIG_POR_DEFECTO = {
    "alivio_avisar_socio": "1",
    "alivio_canales": "correo",
    "alivio_dias_fin": "5",       # aviso antes de que concluya el periodo diferido
    "alivio_dias_pago": "3",      # aviso antes de la primera cuota después del alivio
    "alivio_dias_reintento": "5",  # si ese día no se pudo avisar al socio (fin de semana, feriado), se reintenta
}


def config():
    guardado = {c.clave: c.valor for c in Configuracion.query.filter(Configuracion.clave.like("alivio_%"))}
    return {**CONFIG_POR_DEFECTO, **{k: v for k, v in guardado.items() if v is not None}}


def _entero(valor, defecto):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return defecto


# --------------------------------------------------------------------------
# Consultas que usan las demás pantallas
# --------------------------------------------------------------------------
def alivios_visibles(usuario, q=None):
    q = q if q is not None else AlivioFinanciero.query
    q = q.join(Operacion, AlivioFinanciero.operacion_id == Operacion.id)
    if usuario.ve_todo:
        return q
    ids = operaciones_visibles(usuario, db.session.query(Operacion.id))
    return q.filter(or_(AlivioFinanciero.operacion_id.in_(ids), AlivioFinanciero.gestor_id == usuario.id))


def alivios_del_socio(socio_id, operacion_ids=None):
    q = AlivioFinanciero.query.filter(AlivioFinanciero.socio_id == socio_id)
    if operacion_ids is not None:
        q = q.filter(AlivioFinanciero.operacion_id.in_(list(operacion_ids) or [0]))
    return q.order_by(AlivioFinanciero.anulado, AlivioFinanciero.fecha_fin.desc()).all()


def alivio_actual(alivios):
    """El alivio que hay que mostrar primero: vigente o por iniciar (el que concluye antes) o el último concluido."""
    activos = [a for a in alivios if a.estado in ("vigente", "por_iniciar")]
    if activos:
        return sorted(activos, key=lambda a: a.fecha_fin)[0]
    concluidos = [a for a in alivios if a.estado == "concluido"]
    return concluidos[0] if concluidos else None


def socios_con_alivio(socio_ids):
    """{socio_id: alivio vigente o por iniciar} para marcar a los socios en las listas."""
    res = {}
    if not socio_ids:
        return res
    h = hoy()
    for a in AlivioFinanciero.query.filter(AlivioFinanciero.socio_id.in_(list(socio_ids)),
                                           AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_fin >= h) \
            .order_by(AlivioFinanciero.fecha_fin):
        res.setdefault(a.socio_id, a)
    return res


def ids_con_sustento(ids):
    if not ids:
        return set()
    return {i for (i,) in db.session.query(Documento.alivio_id).filter(Documento.alivio_id.in_(list(ids))).distinct()}


# --------------------------------------------------------------------------
# Registro y validación
# --------------------------------------------------------------------------
def _gestor_por_defecto(op, usuario):
    if usuario.rol in CARTERA_POR_DEFECTO:
        return usuario
    return op.asignado_a or usuario


def leer_datos(f):
    """Datos del alivio desde un formulario (o una fila de Excel ya convertida a dict). Lanza ValueError."""
    def fecha(nombre):
        try:
            return a_fecha(f.get(nombre))
        except ValueError:
            raise ValueError(f"La fecha «{f.get(nombre)}» no es válida (use dd/mm/aaaa).")

    tipo = f.get("tipo") if f.get("tipo") in TIPOS_ALIVIO else "diferimiento_nino"
    datos = {
        "tipo": tipo,
        "origen": f.get("origen") if f.get("origen") in ORIGENES_ALIVIO else "socio",
        "medio_solicitud": f.get("medio_solicitud") if f.get("medio_solicitud") in MEDIOS_SOLICITUD else None,
        "fecha_solicitud": fecha("fecha_solicitud"), "fecha_aceptacion": fecha("fecha_aceptacion"),
        "fecha_inicio": fecha("fecha_inicio"), "fecha_fin": fecha("fecha_fin"),
        "fecha_proximo_pago": fecha("fecha_proximo_pago"), "fecha_ultima_cuota": fecha("fecha_ultima_cuota"),
        "cuotas_diferidas": a_entero(f.get("cuotas_diferidas")), "valor_diferido": a_decimal(f.get("valor_diferido")),
        "valor_proxima_cuota": a_decimal(f.get("valor_proxima_cuota")),
        "observacion": (f.get("observacion") or "").strip() or None,
    }
    datos["fecha_inicio"] = datos["fecha_inicio"] or datos["fecha_aceptacion"]
    dias = a_entero(f.get("dias"))
    if not datos["fecha_fin"] and datos["fecha_inicio"] and dias:
        datos["fecha_fin"] = datos["fecha_inicio"] + timedelta(days=dias - 1)
    if not datos["fecha_inicio"]:
        raise ValueError("Indique la fecha de inicio del alivio (o la de aceptación del socio).")
    if not datos["fecha_fin"]:
        raise ValueError("Indique cuándo concluye el alivio (fecha de fin o número de días).")
    if datos["fecha_fin"] < datos["fecha_inicio"]:
        raise ValueError("La fecha de fin del alivio es anterior a la de inicio.")
    if tipo == "diferimiento_nino" and (datos["fecha_fin"] - datos["fecha_inicio"]).days + 1 > DIAS_MAXIMO_NINO:
        raise ValueError(f"El diferimiento por El Niño es de hasta {DIAS_MAXIMO_NINO} días (Res. JPRFM-2026-051-F, art. 4). "
                         f"Del {fecha_txt(datos['fecha_inicio'])} al {fecha_txt(datos['fecha_fin'])} hay "
                         f"{(datos['fecha_fin'] - datos['fecha_inicio']).days + 1} días.")
    if datos["fecha_proximo_pago"] and datos["fecha_proximo_pago"] <= datos["fecha_fin"] and tipo.startswith("diferimiento"):
        raise ValueError("La próxima cuota debe vencer después de que concluya el periodo diferido.")
    return datos


def advertencias(op, datos, excluir_id=None):
    """Avisos que no impiden registrar el alivio. Lanza ValueError si la operación ya tiene ese diferimiento."""
    avisos = []
    previos = AlivioFinanciero.query.filter(AlivioFinanciero.socio_id == op.socio_id, AlivioFinanciero.anulado.is_(False),
                                            AlivioFinanciero.tipo == datos["tipo"])
    if excluir_id:
        previos = previos.filter(AlivioFinanciero.id != excluir_id)
    previos = previos.all()
    if datos["tipo"] == "diferimiento_nino":
        if any(a.operacion_id == op.id for a in previos):
            raise ValueError(f"La operación {op.numero} ya tiene registrado el diferimiento por El Niño: la norma lo "
                             "permite una sola vez. Si el registro anterior está mal, anúlelo y regístrelo de nuevo.")
        otra_vez = [a for a in previos if a.fecha_inicio != datos["fecha_inicio"]]
        if otra_vez:
            avisos.append(f"El socio ya se acogió al diferimiento por El Niño el {fecha_txt(otra_vez[0].fecha_inicio)} "
                          f"(operación {otra_vez[0].operacion.numero}). La norma lo permite una sola vez por entidad; "
                          "varias operaciones solo en la misma solicitud. Revise el historial del socio/cliente.")
    if datos["origen"] == "entidad":
        avisos.append("Por iniciativa de la entidad la norma exige la aceptación expresa y escrita del socio: "
                      "adjunte el documento.")
    return avisos


def _asegurar_tipo_documento():
    if not Catalogo.query.filter_by(grupo="tipo_documento", valor=TIPO_DOCUMENTO).first():
        db.session.add(Catalogo(grupo="tipo_documento", valor=TIPO_DOCUMENTO, orden=99))


def registrar(op, datos, usuario, gestor=None, carga="manual"):
    """Crea el alivio, deja la gestión en el historial del socio y devuelve el registro."""
    from .servicios import registrar_gestion

    a = AlivioFinanciero(socio_id=op.socio_id, operacion_id=op.id, usuario_id=usuario.id, carga=carga,
                         gestor_id=(gestor or _gestor_por_defecto(op, usuario)).id,
                         calificacion=op.calificacion_riesgo, dias_mora=op.dias_mora, **datos)
    db.session.add(a)
    db.session.flush()
    detalle = (f"{a.tipo_nombre}. Del {fecha_txt(a.fecha_inicio)} al {fecha_txt(a.fecha_fin)}"
               + (f", {a.cuotas_diferidas} cuota(s) diferida(s)" if a.cuotas_diferidas else "")
               + (f". Próxima cuota {dinero(a.valor_proxima_cuota)}" if a.valor_proxima_cuota else "")
               + (f" el {fecha_txt(a.fecha_proximo_pago)}" if a.fecha_proximo_pago else "")
               + (f". Última cuota {fecha_txt(a.fecha_ultima_cuota)}" if a.fecha_ultima_cuota else "")
               + f". Solicitud {MEDIOS_SOLICITUD.get(a.medio_solicitud, 'sin indicar').split(' (')[0].lower()}"
               + f" ({ORIGENES_ALIVIO[a.origen].split(',')[0].lower()}). Calificación al diferir: {a.calificacion or '—'}."
               + (f" {a.observacion}" if a.observacion else ""))
    registrar_gestion(op, usuario, categoria="prejudicial", tipo="Alivio financiero registrado",
                      resultado="Alivio financiero", observacion=detalle[:4000], origen="sistema")
    auditar("Alivio financiero", f"{op.socio.cedula} op. {op.numero}: {a.tipo_corto} hasta {fecha_txt(a.fecha_fin)}")
    return a


def guardar_sustento(alivio, archivos, descripcion=None):
    """Guarda los archivos como documentos del socio enlazados al alivio. Devuelve los Documento creados."""
    from .views import guardar_bytes

    _asegurar_tipo_documento()
    docs = []
    for archivo in archivos:
        datos = archivo.read() if hasattr(archivo, "read") else archivo[1]
        nombre = archivo.filename if hasattr(archivo, "filename") else archivo[0]
        doc = guardar_bytes(datos, nombre, alivio.socio_id, alivio.operacion_id, TIPO_DOCUMENTO,
                            descripcion or f"Sustento del alivio: {alivio.tipo_corto} hasta {fecha_txt(alivio.fecha_fin)}")
        doc.alivio_id = alivio.id
        docs.append(doc)
    return docs


# --------------------------------------------------------------------------
# Pantallas: registro desde la ficha, edición, sustento y anulación
# --------------------------------------------------------------------------
def _alivio_permitido(alivio_id):
    a = db.get_or_404(AlivioFinanciero, alivio_id)
    if not (puede_ver_operacion(current_user, a.operacion) or a.gestor_id == current_user.id):
        abort(403)
    return a


def _puede_corregir(a):
    return current_user.rol in ROLES_ADMIN or current_user.id in (a.usuario_id, a.gestor_id)


def _gestor_elegido(f, op):
    if current_user.rol in ROLES_ADMIN and f.get("gestor_id", type=int):
        u = db.session.get(User, f.get("gestor_id", type=int))
        if u:
            return u
    return _gestor_por_defecto(op, current_user)


def operaciones_de_busqueda(texto, usuario):
    """«0401234567» → operaciones activas del socio; «OP1, OP2» → esas operaciones. Solo las que el usuario ve."""
    partes = [p.strip() for p in re.split(r"[,;\s]+", texto or "") if p.strip()]
    if not partes:
        raise ValueError("Escriba la cédula del socio o el número de operación.")
    ops = []
    for p in partes:
        op = Operacion.query.filter_by(numero=p).first()
        if op:
            ops.append(op)
            continue
        socio = Socio.query.filter_by(cedula=limpiar_cedula(p)).first()
        if not socio:
            raise ValueError(f"No se encontró ningún socio ni operación con «{p}».")
        ops += socio.operaciones.filter_by(estado="activa").all()
    ops = [o for o in dict.fromkeys(ops) if puede_ver_operacion(usuario, o)]
    if not ops:
        raise ValueError("Ese socio no tiene operaciones activas en su cartera.")
    if len({o.socio_id for o in ops}) > 1:
        raise ValueError("Las operaciones son de socios distintos: registre un alivio por socio.")
    return ops


@bp.route("/alivios/nuevo", methods=["POST"])
@login_required
def nuevo_desde_lista():
    try:
        ops = operaciones_de_busqueda(request.form.get("buscar"), current_user)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("alivios.lista"))
    return nuevo(ops[0].socio_id, ops, volver=url_for("alivios.lista"))


@bp.route("/socio/<int:socio_id>/alivio", methods=["POST"])
@login_required
def nuevo(socio_id, ops=None, volver=None):
    socio = db.get_or_404(Socio, socio_id)
    f = request.form
    volver = volver or url_for("main.ficha", socio_id=socio.id) + "#alivios"
    if ops is None:
        ops = [db.session.get(Operacion, i) for i in f.getlist("operacion_id", type=int)]
        ops = [o for o in ops if o and o.socio_id == socio.id]
    if not ops:
        flash("Elija al menos una operación del socio.", "danger")
        return redirect(volver)
    if not all(puede_ver_operacion(current_user, o) for o in ops):
        abort(403)
    archivos = [a for a in request.files.getlist("archivo") if a and a.filename]
    try:
        datos = leer_datos(f)
        avisos = []
        for op in ops:
            avisos += advertencias(op, datos)
        contenidos = [(a.filename, a.read()) for a in archivos]
        creados = []
        for op in ops:
            alivio = registrar(op, dict(datos), current_user, _gestor_elegido(f, op))
            creados.append(alivio)
            guardar_sustento(alivio, contenidos)
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(volver)
    msg = (f"Alivio financiero de {socio.nombre} registrado en {len(creados)} operación(es): concluye el "
           f"{fecha_txt(datos['fecha_fin'])}." + (f" Documento de sustento guardado en su expediente ({len(archivos)})."
                                                  if archivos else ""))
    if not archivos:
        msg += " Quedó SIN documento de sustento: súbalo cuando lo tenga (saldrá en alertas hasta entonces)."
    flash(" ".join([msg] + list(dict.fromkeys(avisos))), "warning" if avisos or not archivos else "success")
    return redirect(volver)


@bp.route("/alivio/<int:alivio_id>", methods=["GET", "POST"])
@login_required
def ver(alivio_id):
    a = _alivio_permitido(alivio_id)
    if request.method == "POST":
        if not _puede_corregir(a) or a.anulado:
            abort(403)
        try:
            datos = leer_datos(request.form)
            avisos = advertencias(a.operacion, datos, excluir_id=a.id)
            cambios = [k for k, v in datos.items() if getattr(a, k) != v]
            for k, v in datos.items():
                setattr(a, k, v)
            if current_user.rol in ROLES_ADMIN and request.form.get("gestor_id", type=int):
                a.gestor_id = request.form.get("gestor_id", type=int)
            auditar("Alivio financiero corregido", f"Alivio #{a.id} op. {a.operacion.numero}: {', '.join(cambios) or 'sin cambios'}")
            db.session.commit()
            flash("Alivio actualizado. " + " ".join(avisos), "warning" if avisos else "success")
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
        return redirect(url_for("alivios.ver", alivio_id=a.id))
    return render_template("alivios/ver.html", a=a, alivio_editar=a, TIPOS_ALIVIO=TIPOS_ALIVIO,
                           ORIGENES_ALIVIO=ORIGENES_ALIVIO, MEDIOS_SOLICITUD=MEDIOS_SOLICITUD,
                           puede_corregir=_puede_corregir(a), gestores=_gestores(), eventos=eventos(a),
                           enviados={":".join(n.clave.split(":")[2:4]) for n in Notificacion.query.filter(
                               Notificacion.clave.like(f"alivio:{a.id}:%"), Notificacion.estado.in_(("enviado", "simulado")))})


@bp.route("/alivio/<int:alivio_id>/sustento", methods=["POST"])
@login_required
def sustento(alivio_id):
    a = _alivio_permitido(alivio_id)
    archivos = [x for x in request.files.getlist("archivo") if x and x.filename]
    destino = request.form.get("volver") or url_for("alivios.ver", alivio_id=a.id)
    if not destino.startswith("/"):
        destino = url_for("alivios.ver", alivio_id=a.id)
    try:
        if not archivos:
            raise ValueError("Seleccione el documento de sustento (solicitud, aceptación o tabla actualizada).")
        docs = guardar_sustento(a, archivos, (request.form.get("descripcion") or "").strip() or None)
        auditar("Sustento de alivio", f"Alivio #{a.id}: {len(docs)} documento(s)")
        db.session.commit()
        flash(f"{len(docs)} documento(s) de sustento guardado(s) en el expediente del socio.", "success")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(destino)


@bp.route("/alivio/<int:alivio_id>/anular", methods=["POST"])
@login_required
def anular(alivio_id):
    a = _alivio_permitido(alivio_id)
    if not _puede_corregir(a):
        abort(403)
    motivo = (request.form.get("motivo") or "").strip()
    if not motivo:
        flash("Escriba el motivo de la anulación (el registro no se borra: queda anulado en el historial).", "danger")
    elif not a.anulado:
        a.anulado, a.motivo_anulacion, a.fecha_anulacion, a.anulado_por_id = True, motivo[:300], ahora(), current_user.id
        auditar("Alivio financiero anulado", f"Alivio #{a.id} op. {a.operacion.numero}: {motivo}"[:500])
        db.session.commit()
        flash("Alivio anulado. Sigue en el historial del socio, marcado como anulado.", "success")
    return redirect(url_for("alivios.ver", alivio_id=a.id))


def _gestores():
    return User.query.filter(User.activo.is_(True)).order_by(User.nombre).all()


# --------------------------------------------------------------------------
# Lista y tablero de alivios
# --------------------------------------------------------------------------
def _filtrar():
    f = request.args
    h = hoy()
    q = alivios_visibles(current_user).join(Socio, AlivioFinanciero.socio_id == Socio.id)
    estado = f.get("estado", "activos")
    if estado == "activos":
        q = q.filter(AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_fin >= h)
    elif estado == "vigente":
        q = q.filter(AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_inicio <= h, AlivioFinanciero.fecha_fin >= h)
    elif estado == "por_concluir":
        q = q.filter(AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_fin >= h,
                     AlivioFinanciero.fecha_fin <= h + timedelta(days=_entero(f.get("dias"), 30)))
    elif estado == "concluido":
        q = q.filter(AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_fin < h)
    elif estado == "anulado":
        q = q.filter(AlivioFinanciero.anulado.is_(True))
    elif estado != "todos":
        q = q.filter(AlivioFinanciero.anulado.is_(False))
    if f.get("tipo") in TIPOS_ALIVIO:
        q = q.filter(AlivioFinanciero.tipo == f["tipo"])
    if f.get("gestor_id", type=int):
        q = q.filter(AlivioFinanciero.gestor_id == f.get("gestor_id", type=int))
    if f.get("sustento") in ("si", "no"):
        con = db.session.query(Documento.alivio_id).filter(Documento.alivio_id.isnot(None))
        q = q.filter(AlivioFinanciero.id.in_(con) if f["sustento"] == "si" else AlivioFinanciero.id.notin_(con))
    for campo, nombre in (("fin_desde", ">="), ("fin_hasta", "<=")):
        try:
            valor = a_fecha(f.get(campo))
        except ValueError:
            valor = None
        if valor:
            q = q.filter(AlivioFinanciero.fecha_fin >= valor if nombre == ">=" else AlivioFinanciero.fecha_fin <= valor)
    if f.get("q"):
        patron = f"%{f['q'].strip()}%"
        q = q.filter(or_(Socio.cedula.like(patron), Socio.nombre.ilike(patron), Operacion.numero.ilike(patron)))
    return q.order_by(AlivioFinanciero.fecha_fin, AlivioFinanciero.id)


def alivios_de_acuerdos(usuario, estado):
    """Alivios con los estados de la pantalla Acuerdos: vigente (vigentes y por iniciar), cumplido (concluido),
    anulado o todos ('')."""
    h = hoy()
    q = alivios_visibles(usuario)
    if estado == "vigente":
        q = q.filter(AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_fin >= h)
    elif estado == "cumplido":
        q = q.filter(AlivioFinanciero.anulado.is_(False), AlivioFinanciero.fecha_fin < h)
    elif estado == "anulado":
        q = q.filter(AlivioFinanciero.anulado.is_(True))
    elif estado:
        q = q.filter(AlivioFinanciero.id < 0)  # un alivio no se «incumple»: el atraso se ve en la mora
    return q.order_by(AlivioFinanciero.fecha_fin, AlivioFinanciero.id)


def resumen(alivios, con_sustento):
    """Indicadores y la tabla por responsable (abogado, gestor u oficial que tramitó el alivio)."""
    h = hoy()
    validos = [a for a in alivios if not a.anulado]
    activos = [a for a in validos if a.fecha_fin >= h]
    datos = {
        "socios": len({a.socio_id for a in activos}), "activos": len(activos),
        "vigentes": sum(1 for a in activos if a.fecha_inicio <= h),
        "por_concluir": sum(1 for a in activos if a.fecha_fin <= h + timedelta(days=30)),
        "concluidos": sum(1 for a in validos if a.fecha_fin < h),
        "sin_sustento": sum(1 for a in validos if a.id not in con_sustento),
        "sin_sustento_activos": sum(1 for a in activos if a.id not in con_sustento),
        "anulados": sum(1 for a in alivios if a.anulado),
        "valor_diferido": sum((a.valor_diferido or 0) for a in activos),
    }
    por = defaultdict(lambda: {"total": 0, "activos": 0, "concluidos": 0, "sin_sustento": 0, "fechas": []})
    for a in validos:
        p = por[a.gestor_id]
        p["usuario"] = a.gestor
        p["total"] += 1
        p["sin_sustento"] += a.id not in con_sustento
        if a.fecha_fin >= h:
            p["activos"] += 1
            p["fechas"].append((a.fecha_fin, a))
        else:
            p["concluidos"] += 1
    for p in por.values():
        p["fechas"].sort(key=lambda x: x[0])
    datos["por_gestor"] = sorted(por.values(), key=lambda p: (-p["activos"], -p["total"]))
    return datos


@bp.route("/alivios")
@login_required
def lista():
    alivios = _filtrar().all()
    con = ids_con_sustento([a.id for a in alivios])
    # El tablero siempre mira todos los alivios que el usuario puede ver (no solo los filtrados por estado)
    todos = alivios_visibles(current_user).all()
    return render_template("alivios/lista.html", alivios=alivios, con_sustento=con,
                           R=resumen(todos, ids_con_sustento([a.id for a in todos])), TIPOS=TIPOS_ALIVIO,
                           ESTADOS=ESTADOS_ALIVIO, gestores=_gestores(), c=config(), alivio_buscar=True,
                           TIPOS_ALIVIO=TIPOS_ALIVIO, ORIGENES_ALIVIO=ORIGENES_ALIVIO, MEDIOS_SOLICITUD=MEDIOS_SOLICITUD,
                           puede_cargar=puede_cargar_cartera(current_user))


def _filas_export(alivios, con):
    return [[a.socio.cedula, a.socio.nombre, a.operacion.numero, a.operacion.tipo_nombre, a.tipo_nombre, a.estado_nombre,
             ORIGENES_ALIVIO.get(a.origen, ""), MEDIOS_SOLICITUD.get(a.medio_solicitud, "Sin indicar"),
             a.fecha_solicitud, a.fecha_aceptacion, a.fecha_inicio, a.fecha_fin, a.cuotas_diferidas, a.valor_diferido,
             a.fecha_proximo_pago, a.valor_proxima_cuota, a.fecha_ultima_cuota, a.calificacion, a.dias_mora,
             "Sí" if a.id in con else "NO", a.gestor.nombre if a.gestor else "", a.gestor.rol_nombre if a.gestor else "",
             a.operacion.asignado_a.nombre if a.operacion.asignado_a else "", a.usuario.nombre if a.usuario else "",
             a.creado, a.motivo_anulacion or "", a.observacion or ""] for a in alivios]


ENCABEZADOS = ["Cédula", "Socio", "Operación", "Cartera", "Tipo de alivio", "Estado", "Origen", "Solicitud",
               "Fecha solicitud", "Fecha aceptación", "Inicio", "Concluye", "Cuotas diferidas", "Valor diferido",
               "Próximo pago", "Valor próxima cuota", "Última cuota", "Calificación al diferir", "Días mora al diferir",
               "Documento de sustento", "Tramitado por", "Rol", "Responsable actual", "Registrado por", "Registrado el",
               "Motivo de anulación", "Observación"]


@bp.route("/alivios/exportar")
@login_required
def exportar_lista():
    alivios = _filtrar().all()
    con = ids_con_sustento([a.id for a in alivios])
    todos = alivios_visibles(current_user).all()
    R = resumen(todos, ids_con_sustento([a.id for a in todos]))
    indicadores = [["Socios con alivio activo", R["socios"]], ["Alivios activos (vigentes y por iniciar)", R["activos"]],
                   ["Concluyen en los próximos 30 días", R["por_concluir"]], ["Concluidos", R["concluidos"]],
                   ["Sin documento de sustento", R["sin_sustento"]], ["Anulados", R["anulados"]],
                   ["Valor diferido (activos)", R["valor_diferido"]]]
    por = [[p["usuario"].nombre if p["usuario"] else "Sin responsable", p["usuario"].rol_nombre if p["usuario"] else "",
            p["total"], p["activos"], p["concluidos"], p["sin_sustento"],
            "; ".join(f"{fecha_txt(f)} ({a.socio.nombre})" for f, a in p["fechas"])] for p in R["por_gestor"]]
    return exportar.libro("alivios_financieros", [
        ("Alivios", ENCABEZADOS, _filas_export(alivios, con)),
        ("Por responsable", ["Responsable", "Rol", "Alivios", "Activos", "Concluidos", "Sin sustento",
                             "Fechas en que concluyen"], por),
        ("Indicadores", ["Indicador", "Valor"], indicadores),
    ])


@bp.route("/alivios/configurar", methods=["POST"])
@rol_requerido("admin")
def configurar():
    from .notificaciones import CANALES, _canales

    f = request.form
    valores = {"alivio_avisar_socio": "1" if f.get("alivio_avisar_socio") else "0",
               "alivio_canales": ",".join(_canales(",".join(f.getlist("alivio_canales")))) or "correo"}
    for k in ("alivio_dias_fin", "alivio_dias_pago", "alivio_dias_reintento"):
        valores[k] = str(max(0, min(60, _entero(f.get(k), int(CONFIG_POR_DEFECTO[k])))))
    for k, v in valores.items():
        db.session.merge(Configuracion(clave=k, valor=v))
    for k in ("notif_alivio_asunto", "notif_alivio_texto"):
        if (f.get(k) or "").strip():
            db.session.merge(Configuracion(clave=k, valor=f[k].strip()))
    auditar("configuracion", "Avisos de alivios financieros")
    db.session.commit()
    flash("Avisos de alivios guardados. Canales al socio: " + ", ".join(CANALES[c] for c in valores["alivio_canales"].split(",")), "success")
    return redirect(url_for("alivios.lista") + "#avisos")


@bp.route("/alivios/enviar-avisos", methods=["POST"])
@rol_requerido("admin", "lider")
def enviar_hoy():
    r = enviar_avisos(hoy())
    flash(f"Avisos de alivios de hoy: {r['usuarios']} correo(s) a responsables y administración, "
          f"{r['socios']} aviso(s) al socio.", "success")
    return redirect(url_for("alivios.lista"))


# --------------------------------------------------------------------------
# Carga masiva desde Excel y solicitudes en lote
# --------------------------------------------------------------------------
ALIAS_EXCEL = {
    "cedula": ["cedula", "identificacion", "ci", "cedula_socio"],
    "numero_operacion": ["numero_operacion", "operacion", "nro_operacion", "no_operacion", "numero_de_operacion",
                         "credito", "numero_credito", "prestamo"],
    "tipo": ["tipo", "tipo_alivio", "tipo_de_alivio", "alivio"],
    "origen": ["origen", "iniciativa"],
    "medio_solicitud": ["medio", "medio_solicitud", "solicitud", "tipo_solicitud", "medio_de_solicitud"],
    "fecha_solicitud": ["fecha_solicitud", "fecha_de_solicitud"],
    "fecha_aceptacion": ["fecha_aceptacion", "fecha_de_aceptacion", "fecha_acuerdo"],
    "fecha_inicio": ["fecha_inicio", "inicio", "desde", "fecha_de_inicio", "inicio_diferimiento"],
    "fecha_fin": ["fecha_fin", "fin", "hasta", "concluye", "fecha_de_fin", "fin_diferimiento", "fecha_fin_diferimiento"],
    "dias": ["dias", "plazo", "dias_diferidos", "dias_de_diferimiento"],
    "cuotas_diferidas": ["cuotas_diferidas", "numero_cuotas_diferidas", "cuotas"],
    "valor_diferido": ["valor_diferido", "monto_diferido"],
    "fecha_proximo_pago": ["fecha_proximo_pago", "proximo_pago", "fecha_proxima_cuota", "primera_cuota"],
    "valor_proxima_cuota": ["valor_proxima_cuota", "valor_cuota", "cuota", "proxima_cuota"],
    "fecha_ultima_cuota": ["fecha_ultima_cuota", "ultima_cuota", "nueva_fecha_vencimiento", "fecha_vencimiento"],
    "responsable": ["responsable", "usuario", "gestor", "abogado", "tramitado_por"],
    "observacion": ["observacion", "observaciones", "comentario"],
}
_ALIAS = {alias: canon for canon, lista_alias in ALIAS_EXCEL.items() for alias in lista_alias}
_VALORES = {
    "tipo": {"nino": "diferimiento_nino", "el_nino": "diferimiento_nino", "diferimiento_nino": "diferimiento_nino",
             "diferimiento_extraordinario": "diferimiento_nino", "diferimiento": "diferimiento",
             "refinanciamiento": "refinanciamiento", "reestructuracion": "reestructuracion", "novacion": "novacion",
             "otro": "otro"},
    "medio_solicitud": {"fisica": "fisica", "fisico": "fisica", "papel": "fisica", "electronica": "electronica",
                        "electronico": "electronica", "digital": "electronica", "correo": "electronica", "web": "electronica"},
    "origen": {"socio": "socio", "deudor": "socio", "cliente": "socio", "entidad": "entidad", "cooperativa": "entidad"},
}


def _valor_catalogo(campo, valor):
    n = normalizar(valor)
    if campo == "tipo" and "nino" in n:
        return "diferimiento_nino"
    return _VALORES[campo].get(n) or next((v for k, v in _VALORES[campo].items() if k and k in n), None)


def _buscar_usuario(texto):
    if not texto:
        return None
    t = str(texto).strip()
    return User.query.filter(or_(User.usuario == t, User.nombre.ilike(t))).first()


def procesar_excel(archivo, nombre, usuario):
    from .conectores import FormatoError, aplicar_perfil, leer_tabla

    try:
        filas = leer_tabla(archivo, nombre)
    except FormatoError as exc:
        raise ValueError(str(exc))
    encabezado, registros = aplicar_perfil(filas, {}, _ALIAS, ["numero_operacion", "cedula", "fecha_inicio"])
    if not encabezado:
        raise ValueError("No se encontró la fila de encabezados. Use la plantilla: Número de operación (o Cédula), "
                         "Fecha inicio y Fecha fin (o Días).")
    res = {"creados": [], "duplicados": [], "errores": [], "avisos": []}
    for r in registros:
        fila = r["_fila"]
        try:
            op = None
            if r.get("numero_operacion") not in (None, ""):
                numero = str(r["numero_operacion"]).strip()
                numero = numero[:-2] if numero.endswith(".0") else numero
                op = Operacion.query.filter_by(numero=numero).first()
                if not op:
                    raise ValueError(f"La operación {numero} no está en la cartera.")
            elif r.get("cedula"):
                socio = Socio.query.filter_by(cedula=limpiar_cedula(r["cedula"])).first()
                activas = socio.operaciones.filter_by(estado="activa").all() if socio else []
                if len(activas) != 1:
                    raise ValueError("Socio no encontrado." if not socio else
                                     f"El socio tiene {len(activas)} operaciones activas: indique el número de operación.")
                op = activas[0]
            else:
                raise ValueError("Falta el número de operación o la cédula.")
            if r.get("cedula") and limpiar_cedula(r["cedula"]) != op.socio.cedula:
                raise ValueError(f"La operación {op.numero} es de {op.socio.cedula}, no de {limpiar_cedula(r['cedula'])}.")
            for campo in ("tipo", "medio_solicitud", "origen"):
                if r.get(campo) not in (None, ""):
                    r[campo] = _valor_catalogo(campo, r[campo])
            datos = leer_datos(r)
            if AlivioFinanciero.query.filter_by(operacion_id=op.id, fecha_inicio=datos["fecha_inicio"],
                                                tipo=datos["tipo"], anulado=False).first():
                res["duplicados"].append((fila, op))
                continue
            avisos = advertencias(op, datos)
            gestor = _buscar_usuario(r.get("responsable")) or op.asignado_a or usuario
            res["creados"].append((fila, registrar(op, datos, usuario, gestor, carga="excel")))
            res["avisos"] += [(fila, a) for a in avisos if not a.startswith("Por iniciativa")]
        except ValueError as exc:
            res["errores"].append((fila, str(exc)))
    auditar("Carga de alivios", f"{nombre}: {len(res['creados'])} registrados, {len(res['duplicados'])} ya estaban, "
                                f"{len(res['errores'])} con error")
    return res


_RE_CEDULA = re.compile(r"(?<!\d)(\d{10}|\d{13})(?!\d)")


def _socio_del_texto(texto):
    for m in _RE_CEDULA.finditer(texto or ""):
        cedula = m.group(1)
        socio = Socio.query.filter_by(cedula=cedula).first()
        if not socio and len(cedula) == 13 and cedula.endswith("001"):  # RUC de persona natural
            socio = Socio.query.filter_by(cedula=cedula[:10]).first()
        if socio:
            return socio, None
    for token in re.findall(r"[A-Za-z0-9\-]{4,}", texto or ""):
        op = Operacion.query.filter_by(numero=token).first()
        if op:
            return op.socio, op
    return None, None


def identificar(nombre, datos):
    """Socio (y operación, si se reconoce) de una solicitud: por el nombre del archivo y, si no, por su contenido."""
    socio, op = _socio_del_texto(os.path.splitext(nombre)[0].replace("_", " "))
    if socio:
        return socio, op, "nombre del archivo"
    from .lector import extraer_texto

    ext = os.path.splitext(nombre)[1].lower()
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(datos)
        ruta = tmp.name
    try:
        texto, _ = extraer_texto(ruta, ext.lstrip("."))
    except Exception:  # un archivo dañado no detiene el lote
        texto = ""
    finally:
        os.unlink(ruta)
    socio, op = _socio_del_texto(texto)
    return socio, op, "contenido del documento" if socio else None


def procesar_solicitudes(archivos, usuario):
    """Guarda cada solicitud en el expediente de su socio y la enlaza a su alivio (si ya está registrado)."""
    res = {"enlazados": [], "sin_alivio": [], "no_identificados": [], "errores": []}
    for archivo in archivos:
        nombre, datos = archivo.filename, archivo.read()
        socio, op, como = identificar(nombre, datos)
        if not socio:
            res["no_identificados"].append(nombre)
            continue
        visibles = operaciones_visibles(usuario, socio.operaciones).all()
        if not visibles:
            res["no_identificados"].append(nombre)
            continue
        candidatos = [a for a in alivios_del_socio(socio.id, [o.id for o in visibles]) if not a.anulado
                      and (op is None or a.operacion_id == op.id)]
        candidatos.sort(key=lambda a: (a.tiene_sustento, -a.fecha_inicio.toordinal()))
        try:
            if candidatos:
                guardar_sustento(candidatos[0], [(nombre, datos)])
                res["enlazados"].append((nombre, candidatos[0], como))
            else:
                from .views import guardar_bytes

                _asegurar_tipo_documento()
                guardar_bytes(datos, nombre, socio.id, (op or visibles[0]).id, TIPO_DOCUMENTO,
                              "Solicitud de alivio (aún sin alivio registrado)")
                res["sin_alivio"].append((nombre, socio, como))
        except ValueError as exc:
            res["errores"].append((nombre, str(exc)))
    return res


@bp.route("/alivios/cargar", methods=["GET", "POST"])
@login_required
def cargar():
    resultado = solicitudes = None
    if request.method == "POST":
        if request.form.get("accion") == "solicitudes":
            archivos = [a for a in request.files.getlist("archivo") if a and a.filename]
            if not archivos:
                flash("Seleccione las solicitudes (PDF, fotos o Word).", "danger")
            else:
                solicitudes = procesar_solicitudes(archivos, current_user)
                auditar("Solicitudes de alivio en lote", f"{len(archivos)} archivo(s)")
                db.session.commit()
        else:
            if not puede_cargar_cartera(current_user):
                abort(403)
            archivo = request.files.get("archivo")
            if not archivo or not archivo.filename:
                flash("Seleccione el archivo de Excel con los alivios.", "danger")
            else:
                try:
                    resultado = procesar_excel(archivo, archivo.filename, current_user)
                    db.session.commit()
                except ValueError as exc:
                    db.session.rollback()
                    flash(str(exc), "danger")
    return render_template("alivios/cargar.html", resultado=resultado, solicitudes=solicitudes,
                           puede_cargar=puede_cargar_cartera(current_user))


@bp.route("/alivios/plantilla")
@login_required
def plantilla():
    ejemplo = [["0401234567", "OP-0001", "El Niño", "Física", "Socio", "05/12/2026", "08/12/2026", "08/12/2026",
                "07/03/2027", "", 3, 450.00, "08/04/2027", 150.00, "08/12/2029", "abogado1", "Agricultor afectado"]]
    return exportar.excel("plantilla_alivios", "Alivios", [
        "Cédula", "Número de operación", "Tipo de alivio", "Medio de solicitud", "Origen", "Fecha solicitud",
        "Fecha aceptación", "Fecha inicio", "Fecha fin", "Días", "Cuotas diferidas", "Valor diferido",
        "Fecha próximo pago", "Valor próxima cuota", "Fecha última cuota", "Responsable", "Observación"], ejemplo)


# --------------------------------------------------------------------------
# Recuperación preventiva: avisos mensuales y antes de concluir
# --------------------------------------------------------------------------
def _sumar_meses(f, meses):
    m = f.month - 1 + meses
    anio, mes = f.year + m // 12, m % 12 + 1
    import calendar

    return date(anio, mes, min(f.day, calendar.monthrange(anio, mes)[1]))


def eventos(a, c=None):
    """[(clave, fecha, título)] de los avisos que corresponden a un alivio."""
    c = c or config()
    res = []
    k = 1
    while True:
        d = _sumar_meses(a.fecha_inicio, k)
        if d >= a.fecha_fin:
            break
        res.append((f"mes{k}", d, f"Recordatorio mensual ({k}.º mes del alivio)"))
        k += 1
    fin = a.fecha_fin - timedelta(days=_entero(c["alivio_dias_fin"], 5))
    res.append(("fin", max(fin, a.fecha_inicio), "El alivio concluye pronto"))
    if a.fecha_proximo_pago:
        res.append(("pago", a.fecha_proximo_pago - timedelta(days=_entero(c["alivio_dias_pago"], 3)),
                    "Se acerca la primera cuota después del alivio"))
    return res


def datos_aviso(a):
    return {"alivio_tipo": a.tipo_corto.lower(), "alivio_fin": fecha_txt(a.fecha_fin),
            "alivio_inicio": fecha_txt(a.fecha_inicio),
            "alivio_proximo_pago": fecha_txt(a.fecha_proximo_pago) if a.fecha_proximo_pago else "la fecha de su tabla",
            "alivio_valor_cuota": dinero(a.valor_proxima_cuota) if a.valor_proxima_cuota else "la indicada en su tabla",
            "alivio_ultima_cuota": fecha_txt(a.fecha_ultima_cuota) if a.fecha_ultima_cuota else "la de su tabla actualizada"}


def enviar_avisos(fecha=None):
    """Lo llama la agenda diaria. Correo al responsable, a quien tramitó el alivio y a la administración, y aviso
    al socio (respetando el horario y los medios autorizados). Cada aviso sale una sola vez."""
    from .correo import _enlace_socio, _plantilla, enviar
    from .notificaciones import _canales, notificar

    fecha = fecha or hoy()
    c = config()
    reintento = _entero(c["alivio_dias_reintento"], 5)
    canales = _canales(c["alivio_canales"]) or ["correo"]
    admins = [u.email for u in User.query.filter_by(rol="admin", activo=True) if u.email]
    con = ids_con_sustento([a.id for a in AlivioFinanciero.query.filter_by(anulado=False)])
    res = {"usuarios": 0, "socios": 0}
    q = AlivioFinanciero.query.filter(AlivioFinanciero.anulado.is_(False),
                                      or_(AlivioFinanciero.fecha_fin >= fecha - timedelta(days=reintento),
                                          AlivioFinanciero.fecha_proximo_pago >= fecha - timedelta(days=reintento)))
    for a in q:
        op = a.operacion
        for evento, dia, titulo in eventos(a, c):
            if not (dia <= fecha <= dia + timedelta(days=reintento)):
                continue
            base = f"alivio:{a.id}:{evento}:{dia.isoformat()}"
            # 1) Responsable, quien tramitó el alivio y administración
            if not EnvioCorreo.query.filter(EnvioCorreo.clave == base,
                                            EnvioCorreo.estado.in_(("enviado", "no_configurado", "sin_correo"))).first():
                destinos = {u.email for u in (op.asignado_a, a.gestor) if u and u.activo and u.email} | set(admins)
                d = datos_aviso(a)
                filas = [[_enlace_socio(a.socio), escape(op.numero), escape(a.tipo_corto), d["alivio_fin"],
                          d["alivio_valor_cuota"] + " el " + d["alivio_proximo_pago"], d["alivio_ultima_cuota"],
                          "Sí" if a.id in con else "<b style='color:#b00020'>NO</b>",
                          escape(op.asignado_a.nombre if op.asignado_a else "Sin asignar")]]
                html = _plantilla(f"{titulo}: {a.socio.nombre}",
                                  "Recuperación preventiva: el periodo diferido concluye el "
                                  f"<b>{d['alivio_fin']}</b>. Contacte al socio para que retome sus pagos a tiempo.",
                                  [("Alivio financiero", ["Socio", "Operación", "Alivio", "Concluye", "Próxima cuota",
                                                          "Última cuota", "Sustento", "Responsable"], filas)])
                reg = enviar(sorted(destinos), f"Alivio financiero: {titulo.lower()} · {a.socio.nombre}", html,
                             "alivio", clave=base)
                res["usuarios"] += reg.estado == "enviado"
            # 2) Socio
            if c["alivio_avisar_socio"] == "1" and op.estado == "activa" and not Notificacion.query.filter(
                    Notificacion.clave.like(base + ":%"), Notificacion.estado.in_(("enviado", "simulado"))).first():
                creadas = notificar(op, "alivio", canales, clave=f"{base}:{fecha.isoformat()}", extra=datos_aviso(a))
                res["socios"] += sum(n.estado in ("enviado", "simulado") for n in creadas)
    db.session.commit()
    return res


# --------------------------------------------------------------------------
# Alertas en pantalla (las usa crm/alertas.py)
# --------------------------------------------------------------------------
def alertas_alivios(usuario, fecha):
    """[(tipo, nivel, título, detalle, fecha, socio, operación)]"""
    res = []
    q = alivios_visibles(usuario).filter(AlivioFinanciero.anulado.is_(False))
    activos = q.filter(or_(AlivioFinanciero.fecha_fin >= fecha - timedelta(days=7),
                           AlivioFinanciero.fecha_proximo_pago >= fecha)).all()
    con = ids_con_sustento([a.id for a in q])
    for a in activos:
        d = datos_aviso(a)
        if fecha <= a.fecha_fin <= fecha + timedelta(days=15):
            res.append(("alivio_fin", "warning", "Alivio financiero por concluir",
                        f"Concluye el {d['alivio_fin']}; próxima cuota {d['alivio_valor_cuota']} el {d['alivio_proximo_pago']}",
                        a.fecha_fin, a.socio, a.operacion))
        elif a.fecha_fin < fecha and a.fecha_proximo_pago and fecha <= a.fecha_proximo_pago <= fecha + timedelta(days=7):
            res.append(("alivio_pago", "info", "Alivio concluido: retoma sus pagos",
                        f"Cuota de {d['alivio_valor_cuota']} el {d['alivio_proximo_pago']}", a.fecha_proximo_pago,
                        a.socio, a.operacion))
    for a in q.filter(AlivioFinanciero.id.notin_(list(con) or [0])).order_by(AlivioFinanciero.fecha_fin.desc()).limit(300):
        res.append(("alivio_sustento", "warning", "Alivio sin documento de sustento",
                    f"{a.tipo_corto} hasta el {fecha_txt(a.fecha_fin)}: falta la solicitud o aceptación del socio",
                    a.fecha_inicio, a.socio, a.operacion))
    return res
