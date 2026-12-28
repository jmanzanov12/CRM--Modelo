"""Pantallas principales: inicio, búsqueda, ficha del socio, cartera, cargas, gestiones y acuerdos."""
import json
import os
import re
import secrets
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_from_directory, session,
                   url_for)
from flask_login import current_user, login_required
from sqlalchemy import func, or_
from sqlalchemy.orm import contains_eager, joinedload
from werkzeug.utils import secure_filename

from . import exportar, geo, historial, riesgo
from .firmas import ESTADOS as ESTADOS_FIRMA
from .geo import puntos_del_socio
from .evolucion import evolutivo_socio
from .alertas import alertas_de_socio, contar_alertas
from .auth import (operaciones_visibles, puede_cargar_cartera, puede_reasignar, puede_ver_operacion,
                   puede_ver_socio, rol_requerido)
from .conectores import EXTENSIONES, perfil as perfil_core, perfiles as perfiles_core
from .reasignaciones import causal_del_formulario, causales as causales_reasignacion, linea_de_responsables
from .importer import DECISIONES_DOBLE, RESULTADOS, CargaError, asignar, dobles_asignaciones, leer_excel, leer_plan_excel, procesar_carga
from .lideres import AUDIENCIAS_SUGERIDAS, ESCRITOS_SUGERIDOS, ESTADOS_PLAZO, TIPOS_PLAZO
from .cumplimiento import (INTERLOCUTORES, MEDIOS, avisos_de_hoy, medio_de, medios_bloqueados,
                           problemas_de_horario, revisar_gestion)
from .models import (RAMAS_GESTION, CambioJuicio, TIPOS_CARTERA, TIPOS_PROCESO, Acuerdo, Auditoria, Plantilla, Reclamo, Carga, CargaDetalle, Catalogo, CuotaAcuerdo, Documento, Gestion,
                     GastoJudicial, HistorialAsignacion, TIPOS_GASTO, Operacion, Pago, Plazo, Socio, User, db)
from .correo import notificar_acuerdo, notificar_reasignacion
from .reclamos import (bloqueo_acuerdo, bloqueo_demanda, caso_reservado, datos_ficha as datos_reclamos,
                       exigir_no_reservado)
from .registro import aplicar_datos_juicio, arbol_gestion, rama_de, rama_nombre, tipo_a_guardar
from .servicios import TIPO_ACTUALIZACION_DATOS, aplicar_pago, crear_acuerdo, modificar_plan, registrar_gestion
from .utils import a_decimal, a_entero, a_fecha, ahora, auditar, cedula_valida, hoy, limpiar_cedula, limpiar_texto

bp = Blueprint("main", __name__)


def _fecha_param(nombre, defecto=None):
    try:
        return a_fecha(request.values.get(nombre)) or defecto
    except ValueError:
        return defecto


def _ops_visibles():
    return operaciones_visibles(current_user)


def _usuarios_asignables():
    return User.query.filter(User.activo.is_(True), User.recibe_cartera != "ninguna").order_by(User.nombre).all()


# --------------------------------------------------------------------------
# Inicio
# --------------------------------------------------------------------------
@bp.route("/")
@login_required
def inicio():
    h = hoy()
    activas = _ops_visibles().filter(Operacion.estado == "activa")
    ids_visibles = activas.with_entities(Operacion.id)
    resumen = {
        "operaciones": activas.count(),
        "saldo": activas.with_entities(func.coalesce(func.sum(Operacion.saldo_total), 0)).scalar(),
        "judicial": activas.filter(Operacion.tipo_cartera == "judicial").count(),
        "extrajudicial": activas.filter(Operacion.tipo_cartera == "extrajudicial").count(),
        "gestiones_hoy": Gestion.query.filter(Gestion.operacion_id.in_(ids_visibles), Gestion.fecha >= h).count(),
        "acuerdos": Acuerdo.query.filter(Acuerdo.estado == "vigente", Acuerdo.operacion_id.in_(ids_visibles)).count(),
        "sin_asignar": Operacion.query.filter_by(estado="activa", asignado_a_id=None).count()
        if current_user.ve_todo else 0,
    }
    productividad = []
    if current_user.rol in ("admin", "lider", "jefe_agencia"):
        desde = h - timedelta(days=7)
        q = User.query.filter(User.activo.is_(True), User.recibe_cartera != "ninguna")
        if current_user.rol == "jefe_agencia":
            q = q.filter(func.lower(User.agencia) == (current_user.agencia or "").lower())
        for u in q.order_by(User.nombre):
            asignadas = Operacion.query.filter_by(estado="activa", asignado_a_id=u.id)
            productividad.append({
                "usuario": u,
                "operaciones": asignadas.count(),
                "saldo": asignadas.with_entities(func.coalesce(func.sum(Operacion.saldo_total), 0)).scalar(),
                "gestiones": Gestion.query.filter(Gestion.usuario_id == u.id, Gestion.fecha >= desde).count(),
                "sin_gestion": asignadas.filter(or_(Operacion.ultima_gestion.is_(None),
                                                    Operacion.ultima_gestion < desde)).count(),
                "acuerdos": Acuerdo.query.join(Operacion, Acuerdo.operacion_id == Operacion.id)
                .filter(Acuerdo.estado == "vigente", Operacion.asignado_a_id == u.id).count(),
            })
    from .demandas import ESTADOS_DEMANDABLES, puede_demandar

    if puede_demandar(current_user):
        resumen["sin_juicio"] = activas.filter(or_(Operacion.numero_juicio.is_(None), Operacion.numero_juicio == ""),
                                               or_(Operacion.estado_cartera.in_(ESTADOS_DEMANDABLES), Operacion.dias_mora > 180)).count()
    contar_alertas(current_user)
    return render_template("inicio.html", resumen=resumen, productividad=productividad,
                           alertas=g._alertas[:8])


# --------------------------------------------------------------------------
# Búsqueda y ficha del socio
# --------------------------------------------------------------------------
@bp.route("/buscar")
@login_required
def buscar():
    q = (request.args.get("q") or "").strip()
    resultados = []
    if len(q) >= 3:
        patron = f"%{q}%"
        cedula = limpiar_cedula(q)
        condiciones = [Socio.nombre.ilike(patron), Operacion.numero.ilike(patron),
                       Operacion.numero_juicio.ilike(patron), Operacion.garante.ilike(patron)]
        if cedula:
            condiciones += [Socio.cedula.like(f"%{cedula}%"), Operacion.cedula_garante == cedula]
        ops = _ops_visibles().join(Socio).filter(or_(*condiciones))
        socios = {}
        for op in ops.order_by(Socio.nombre).limit(300):
            socios.setdefault(op.socio_id, {"socio": op.socio, "operaciones": []})["operaciones"].append(op)
        resultados = list(socios.values())
        from .alivios import socios_con_alivio

        alivios = socios_con_alivio(socios)
        if request.args.get("exportar"):
            return exportar.excel("busqueda_socios", "Resultados", [
                "Socio", "Cédula", "Operación", "Tipo de cartera", "Estado", "Saldo total", "Días de mora",
                "Responsable", "Acuerdo vigente", "Alivio financiero hasta"], [
                [r["socio"].nombre, r["socio"].cedula, op.numero, op.tipo_nombre, op.estado, op.saldo_total,
                 op.dias_mora or 0, op.asignado_a.nombre if op.asignado_a else "",
                 "Sí" if r["socio"].acuerdo_vigente else "No",
                 al.fecha_fin if (al := alivios.get(r["socio"].id)) else ""] for r in resultados for op in r["operaciones"]])
        if len(resultados) == 1:
            return redirect(url_for("main.ficha", socio_id=resultados[0]["socio"].id))
    elif q:
        flash("Escriba al menos 3 caracteres para buscar.", "info")
    from .alivios import socios_con_alivio

    return render_template("socios/buscar.html", q=q, resultados=resultados,
                           alivios=socios_con_alivio([r["socio"].id for r in resultados]))


def resumen_deuda(operaciones, acuerdos, pagos):
    """Lo que el usuario debe ver primero en la ficha: cuánto debe, cuánto está vencido, cuotas atrasadas,
    calificación de riesgo, juicio y acuerdo."""
    activas = [o for o in operaciones if o.estado == "activa"]
    califs = [o.calificacion_riesgo for o in activas]
    peor = max(califs, key=riesgo.CALIFICACIONES.index) if califs else None
    vigentes = [a for a in acuerdos if a.estado == "vigente"]
    ultimo_pago = pagos[0] if pagos else None
    return {
        "saldo_total": sum((o.saldo_total or 0 for o in activas), Decimal("0")),
        "saldo_vencido": sum((o.saldo_vencido or 0 for o in activas), Decimal("0")),
        "saldo_capital": sum((o.saldo_capital or 0 for o in activas), Decimal("0")),
        "cuotas_atrasadas": sum((o.cuotas_vencidas or 0 for o in activas)),
        "cuotas_acuerdo_vencidas": sum(len(a.cuotas_vencidas) for a in vigentes),
        "dias_mora": max((o.dias_mora or 0 for o in activas), default=0),
        "calificacion": peor, "riesgo_nombre": riesgo.NOMBRES_RIESGO.get(peor, ""),
        "juicios": [o for o in activas if o.numero_juicio or o.tipo_cartera == "judicial"],
        "acuerdos": vigentes, "operaciones": len(activas), "ultimo_pago": ultimo_pago,
    }


@bp.route("/socio/<int:socio_id>")
@login_required
def ficha(socio_id):
    return render_template("socios/ficha.html", **_contexto_ficha(socio_id))


@bp.route("/socio/<int:socio_id>/registrar")
@login_required
def registrar(socio_id):
    """Registro de gestión en pantalla completa (se puede abrir en otra pestaña): todo lo de la ficha
    (gestión, acuerdo, pago, documento, escritos, gastos, alivio) con más espacio para trabajar."""
    return render_template("socios/registro.html", **_contexto_ficha(socio_id))


def _contexto_ficha(socio_id):
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    _registrar_consulta(socio)
    if current_user.ve_todo:
        operaciones = socio.operaciones.order_by(Operacion.estado, Operacion.numero).all()
    else:
        operaciones = operaciones_visibles(current_user, socio.operaciones).order_by(Operacion.estado).all()
    ids = [o.id for o in operaciones]
    # Historial completo del socio para todo el que lo tenga asignado (decisión de José, 20-12-2026): gestiones
    # judiciales y extrajudiciales de cualquier usuario, con fecha, hora y nombre de quien la hizo.
    gestiones = Gestion.query.filter(Gestion.socio_id == socio.id).order_by(Gestion.fecha.desc(), Gestion.id.desc())
    acuerdos = Acuerdo.query.filter(Acuerdo.socio_id == socio.id, Acuerdo.operacion_id.in_(ids)) \
        .order_by(Acuerdo.estado != "vigente", Acuerdo.fecha.desc()).all()
    pagos = Pago.query.filter(Pago.operacion_id.in_(ids)).order_by(Pago.fecha.desc()).all()
    documentos = Documento.query.filter(Documento.socio_id == socio.id).order_by(Documento.fecha.desc())
    if not current_user.ve_todo:
        documentos = documentos.filter(or_(Documento.operacion_id.in_(ids), Documento.operacion_id.is_(None)))
    historial_asig = HistorialAsignacion.query.filter(HistorialAsignacion.operacion_id.in_(ids)) \
        .order_by(HistorialAsignacion.fecha.desc()).all()

    gestiones_lista = gestiones.all()
    documentos_lista = documentos.all()
    # Línea de tiempo única: gestiones + pagos + reclamos, de lo más reciente a lo más antiguo.
    linea = historial.linea_de_tiempo(socio.id, gestiones_lista, pagos)

    from . import gracia
    from .alivios import alivio_actual, alivios_del_socio, ids_con_sustento
    from .models import MEDIOS_SOLICITUD, ORIGENES_ALIVIO, TIPOS_ALIVIO

    alivios = alivios_del_socio(socio.id, None if current_user.ve_todo else ids)
    return dict(
        socio=socio, operaciones=operaciones, linea=linea, historial_meses=historial.agrupar(linea), linea_mes=historial.del_mes(linea), acuerdos=acuerdos,
        meses_informe=historial.meses_con_historial([(g.fecha_contacto or g.fecha) for g in gestiones_lista]),
        n_automaticas=sum(g.automatica for g in gestiones_lista), n_gestiones=len(gestiones_lista),
        alivios=alivios, alivio=alivio_actual(alivios), alivios_sustento=ids_con_sustento([a.id for a in alivios]),
        TIPOS_ALIVIO=TIPOS_ALIVIO, ORIGENES_ALIVIO=ORIGENES_ALIVIO, MEDIOS_SOLICITUD=MEDIOS_SOLICITUD,
        gracias=gracia.de_operaciones(operaciones), avisos_gracia=gracia.ultimos_avisos(operaciones), tipo_origen=gracia.tipo,
        TIPOS_GRACIA=gracia.TIPOS,
        resumen=resumen_deuda(operaciones, acuerdos, pagos), color_calif=riesgo.color,
        evolucion=evolutivo_socio(operaciones, pagos), NOMBRES_RIESGO=riesgo.NOMBRES_RIESGO, explicar_calif=riesgo.explicacion,
        acuerdo_vigente=next((a for a in acuerdos if a.estado == "vigente"), None),
        documentos=documentos_lista, historial_asig=historial_asig, linea_asig=linea_de_responsables(historial_asig),
        causales_reasignacion=causales_reasignacion() if puede_reasignar(current_user) else [],
        puntos_mapa=puntos_del_socio(socio, gestiones_lista, documentos_lista), geo=geo, ESTADOS_FIRMA=ESTADOS_FIRMA,
        **datos_reclamos(socio.id),
        bloqueo_acuerdo=next((m for m in (bloqueo_acuerdo(current_user, o) for o in operaciones if o.estado == "activa")
                              if m), None),
        bloqueo_demanda=next((m for m in (bloqueo_demanda(o) for o in operaciones if o.estado == "activa") if m), None),
        contactos=contactos_mod.lista(socio), contactos_mod=contactos_mod,
        destinos_avisos=contactos_mod.destinos_de_avisos(socio),
        reservado=any(caso_reservado(current_user, o) for o in operaciones if o.estado == "activa"),
        modelos_doc=[m for m in Plantilla.query.filter(Plantilla.activo.is_(True), Plantilla.tipo.notin_(("correo", "whatsapp")))
                     .order_by(Plantilla.tipo, Plantilla.nombre) if any(m.aplica_a(o.tipo_cartera) for o in operaciones)],
        alertas=alertas_de_socio(current_user, socio.id),
        tipos_prejudicial=Catalogo.valores("gestion_prejudicial"), resultados=Catalogo.valores("resultado"),
        etapas=Catalogo.etapas(), TIPOS_PROCESO=TIPOS_PROCESO, INTERLOCUTORES=INTERLOCUTORES, MEDIOS=MEDIOS,
        norma_hoy=avisos_de_hoy(socio, ahora()), fuera_horario=bool(problemas_de_horario(ahora())), medio_de=medio_de, bloqueados=medios_bloqueados(socio), tipos_documento=Catalogo.valores("tipo_documento"),
        usuarios_asignables=_usuarios_asignables() if puede_reasignar(current_user) else [],
        puede_reasignar=puede_reasignar(current_user),
        ultima_gestion=gestiones_lista[0] if gestiones_lista else None,
        plazos=Plazo.query.filter(Plazo.operacion_id.in_(ids or [0])).order_by(Plazo.cumplido, Plazo.vence).all(),
        TIPOS_GASTO=TIPOS_GASTO,
        gastos=GastoJudicial.query.filter(GastoJudicial.operacion_id.in_(ids or [0])).order_by(GastoJudicial.fecha.desc()).all(),
        TIPOS_PLAZO=TIPOS_PLAZO, ESTADOS_PLAZO=ESTADOS_PLAZO, ESCRITOS_SUGERIDOS=ESCRITOS_SUGERIDOS,
        AUDIENCIAS_SUGERIDAS=AUDIENCIAS_SUGERIDAS, en_lista=request.args.get("lista") == "1", ahora_dt=ahora(),
        arbol=arbol_gestion(), RAMAS_GESTION=RAMAS_GESTION,
        demandables=_demandables(operaciones),
        cambios_juicio=CambioJuicio.query.filter(CambioJuicio.operacion_id.in_(ids or [0])).order_by(CambioJuicio.fecha.desc()).all(),
    )


def _demandables(operaciones):
    """Operaciones vencidas o castigadas: para ellas se habilita «Generar demanda» (abogados, empresas, admin y líder)."""
    from .demandas import demandables_de, puede_demandar

    return demandables_de(operaciones) if puede_demandar(current_user) else []


def _operacion_permitida(op_id):
    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        abort(403)
    return op


def _registrar_consulta(socio):
    """Bitácora de accesos (LOPDP): quién abrió la ficha del socio. Una vez cada 10 minutos por usuario.
    También guarda los últimos socios abiertos para volver a ellos desde Inicio."""
    recientes = [r for r in session.get("recientes", []) if r[0] != socio.id]
    session["recientes"] = ([[socio.id, socio.nombre[:60]]] + recientes)[:8]
    detalle = f"{socio.cedula} {socio.nombre}"[:500]
    reciente = Auditoria.query.filter(Auditoria.usuario_id == current_user.id, Auditoria.accion == "Consulta de ficha",
                                      Auditoria.detalle == detalle,
                                      Auditoria.fecha >= ahora() - timedelta(minutes=10)).first()
    if not reciente:
        auditar("Consulta de ficha", detalle)
        db.session.commit()


def _agregar_etapa(nombre, categoria):
    """Un usuario agrega una etapa procesal que no está en la lista (p. ej. «Copias para citar»)."""
    nombre = " ".join((nombre or "").split())[:120]
    if not nombre:
        raise ValueError("Escriba el nombre de la nueva etapa procesal.")
    existente = Catalogo.query.filter(Catalogo.grupo == "estado_procesal",
                                      db.func.lower(Catalogo.valor) == nombre.lower()).first()
    if existente:
        existente.activo = True
        nombre = existente.valor
    else:
        orden = (db.session.query(db.func.max(Catalogo.orden)).filter_by(grupo="estado_procesal").scalar() or 0) + 1
        db.session.add(Catalogo(grupo="estado_procesal", valor=nombre, categoria=categoria, orden=orden,
                                creado_por_id=current_user.id))
        auditar("Etapa procesal agregada", f"{nombre} ({categoria})")
    return nombre


def _coordenada(valor, limite):
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return None
    return v if -limite <= v <= limite else None


@bp.route("/gestion/nueva", methods=["POST"])
@login_required
def nueva_gestion():
    op = _operacion_permitida(request.form.get("operacion_id", type=int))
    if caso_reservado(current_user, op):
        flash("Este socio tiene un reclamo con la cobranza suspendida: solo el administrador puede gestionarlo.", "danger")
        return redirect(url_for("main.ficha", socio_id=op.socio_id))
    # El tipo de gestión elegido en el árbol decide qué se registra: contacto y negociación son gestión de cobranza
    # (también con el socio en juicio); la rama judicial es avance procesal. Si no viene un tipo del árbol, se
    # usa «categoria» (formularios anteriores, celular, API): un mismo envío puede llevar las dos.
    f = request.form
    tipo_elegido = f.get("tipo") or ""
    rama = rama_de(tipo_elegido)
    categorias = [c for c in f.getlist("categoria") if c in ("prejudicial", "judicial")]
    if not categorias:
        categorias = ["judicial"] if rama == "procesal" else ["prejudicial"]
    elif rama == "procesal":
        categorias = ["judicial"]
    observacion = (f.get("observacion") or "").strip()
    obs_procesal = (f.get("observacion_procesal") or "").strip()
    etapa = f.get("estado_procesal") or None
    comunes = dict(fecha_proxima_accion=a_fecha(f.get("fecha_proxima_accion")),
                   proxima_accion=(f.get("proxima_accion") or "").strip() or None,
                   latitud=_coordenada(f.get("latitud"), 90), longitud=_coordenada(f.get("longitud"), 180),
                   origen="movil" if f.get("movil") == "1" else "web")
    registradas = []
    try:
        if "judicial" in categorias:
            # N° de juicio y procedimiento: la primera vez se guardan; cambiarlos exige confirmación y motivo.
            aplicar_datos_juicio(op, f, current_user, motivo=f.get("motivo_cambio_juicio"),
                                 confirmado=f.get("confirmar_cambio_juicio") == "1")
            proceso = op.tipo_proceso
            if etapa == "__nueva__":
                etapa = _agregar_etapa(f.get("nueva_etapa"), proceso if proceso in TIPOS_PROCESO else "comun")
            if not etapa:
                raise ValueError("Seleccione el estado procesal.")
        if "prejudicial" in categorias:
            tipo = tipo_elegido if rama != "procesal" else ""
            if not tipo:
                raise ValueError("Seleccione el tipo de gestión de cobranza.")
            if not observacion and not f.get("resultado"):
                raise ValueError("Indique el resultado o una observación de la gestión de cobranza.")
            norma = revisar_gestion(op.socio, tipo, f, ahora())
            registrar_gestion(
                op, current_user, categoria="prejudicial", tipo=tipo, resultado=f.get("resultado") or None,
                contacto=(f.get("contacto") or "").strip() or None, observacion=observacion,
                monto_promesa=a_decimal(f.get("monto_promesa")), fecha_promesa=a_fecha(f.get("fecha_promesa")),
                **comunes, **norma)
            registradas.append("gestión de cobranza")
        if "judicial" in categorias:
            registrar_gestion(
                op, current_user, categoria="judicial",
                tipo=tipo_a_guardar(tipo_elegido) if rama == "procesal" else "Actuación procesal", estado_procesal=etapa,
                impulso=(f.getlist("impulso") or ["1"])[-1] == "1",
                resultado=None if ("prejudicial" in categorias or rama == "procesal") else (f.get("resultado") or None),
                observacion=obs_procesal or ("" if "prejudicial" in categorias else observacion),
                **(comunes if "prejudicial" not in categorias else {"origen": comunes["origen"]}))
            registradas.append("avance procesal")
        for foto in request.files.getlist("foto"):
            if foto and foto.filename:
                _guardar_documento(foto, op.socio_id, op.id, "Fotografía de visita",
                                   f"{f.get('tipo') or 'Gestión'} · {hoy().strftime('%d/%m/%Y')}",
                                   latitud=comunes["latitud"], longitud=comunes["longitud"])
        # La ubicación de la visita puede quedar como georreferencia del domicilio o del trabajo del socio
        lugar = f.get("georreferenciar")
        if lugar in ("domicilio", "trabajo") and comunes["latitud"] is not None and comunes["longitud"] is not None:
            setattr(op.socio, f"{lugar}_lat", comunes["latitud"])
            setattr(op.socio, f"{lugar}_lng", comunes["longitud"])
            op.socio.fecha_georreferencia = ahora()
            auditar("Georreferencia del socio", f"{op.socio.cedula} {lugar}: {comunes['latitud']}, {comunes['longitud']}")
            registradas.append(f"ubicación del {lugar}")
        db.session.commit()
        flash(("Registrado: " + " y ".join(registradas) + ".").replace("Registrado: g", "Registrado: G")
              .replace("Registrado: a", "Registrado: A"), "success")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("main.ficha", socio_id=op.socio_id, lista=f.get("lista") or None) + "#historial")


@bp.route("/socio/<int:socio_id>/ubicacion", methods=["POST"])
@login_required
def georreferenciar_socio(socio_id):
    """Guarda la ubicación del domicilio o del trabajo: con el GPS del celular, pegando coordenadas o un enlace
    de Google Maps, o la borra."""
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    f = request.form
    lugar = f.get("lugar") if f.get("lugar") in ("domicilio", "trabajo") else "domicilio"
    if f.get("borrar") == "1":
        setattr(socio, f"{lugar}_lat", None)
        setattr(socio, f"{lugar}_lng", None)
        auditar("Georreferencia del socio", f"{socio.cedula} {lugar}: borrada")
        db.session.commit()
        flash(f"Se quitó la ubicación del {lugar}.", "info")
        return redirect(url_for("main.ficha", socio_id=socio.id) + "#ubicaciones")
    coords = None
    lat, lng = _coordenada(f.get("latitud"), 90), _coordenada(f.get("longitud"), 180)
    if lat is not None and lng is not None:
        coords = (lat, lng)
    else:
        coords = geo.leer_coordenadas(f.get("enlace"))
    if not coords:
        flash("No se reconoció la ubicación. Use «Mi ubicación actual» o pegue coordenadas (ej.: -2.9001, -79.0045) "
              "o un enlace de Google Maps que las contenga.", "danger")
        return redirect(url_for("main.ficha", socio_id=socio.id) + "#ubicaciones")
    setattr(socio, f"{lugar}_lat", round(coords[0], 6))
    setattr(socio, f"{lugar}_lng", round(coords[1], 6))
    socio.fecha_georreferencia = ahora()
    auditar("Georreferencia del socio", f"{socio.cedula} {lugar}: {coords[0]:.6f}, {coords[1]:.6f}")
    db.session.commit()
    flash(f"Ubicación del {lugar} guardada.", "success")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#ubicaciones")


CAMPOS_CONTACTO = {"celular": "Celular", "telefono": "Teléfono", "email": "Email", "direccion": "Dirección",
                   "direccion_trabajo": "Dirección de trabajo"}


from . import contactos as contactos_mod  # noqa: E402  (varios teléfonos, correos y direcciones por socio)


@bp.route("/socio/<int:socio_id>/datos", methods=["POST"])
@login_required
def actualizar_datos(socio_id):
    """Registra información nueva del socio como dato principal (el anterior se conserva en la lista de
    contactos) y deja constancia en el historial con la causa."""
    from .contactos import CAMPO_SOCIO, agregar

    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    causa = (request.form.get("causa") or request.form.get("fuente") or "").strip()
    nuevos = [(tipo, (request.form.get(campo) or "").strip()) for tipo, campo in CAMPO_SOCIO.items()]
    nuevos = [(t, v) for t, v in nuevos if v and v != (getattr(socio, CAMPO_SOCIO[t]) or "")]
    if not nuevos:
        flash("No hubo cambios en los datos de contacto.", "info")
        return redirect(url_for("main.ficha", socio_id=socio.id))
    try:
        for tipo, valor in nuevos:
            agregar(socio, tipo, valor, causa, current_user, principal=True, autorizado_avisos=True)
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(url_for("main.ficha", socio_id=socio.id) + "#contactos")
    flash("Datos del socio actualizados y registrados en el historial.", "success")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#historial")


@bp.route("/acuerdo/nuevo", methods=["POST"])
@login_required
def nuevo_acuerdo():
    op = _operacion_permitida(request.form.get("operacion_id", type=int))
    try:
        exigir_no_reservado(op)
        if bloqueo_acuerdo(current_user, op):
            raise ValueError(bloqueo_acuerdo(current_user, op))
        reclamo = None
        if request.form.get("reclamo_id", type=int):
            reclamo = db.get_or_404(Reclamo, request.form.get("reclamo_id", type=int))
            if reclamo.socio_id != op.socio_id:
                abort(400)
        plan = _plan_del_formulario() if request.form.get("modo_plan") == "personalizado" else None
        acuerdo = crear_acuerdo(
            op, current_user, plan=plan, tipo=request.form.get("tipo", "acuerdo"),
            monto_total=request.form.get("monto_total"), cuota_inicial=request.form.get("cuota_inicial"),
            numero_cuotas=request.form.get("numero_cuotas", 1), frecuencia_dias=request.form.get("frecuencia_dias", 30),
            fecha=a_fecha(request.form.get("fecha")), fecha_primera_cuota=a_fecha(request.form.get("fecha_primera_cuota")),
            observacion=request.form.get("observacion", ""),
            deuda_original=request.form.get("deuda_original") or None,
            valor_condonado=request.form.get("valor_condonado") or None,
            motivo_condonacion=request.form.get("motivo_condonacion"),
            formalidad=request.form.get("formalidad"),
        )
        if reclamo:
            acuerdo.reclamo_id = reclamo.id
        archivo = request.files.get("archivo")
        if archivo and archivo.filename:
            _guardar_documento(archivo, op.socio_id, op.id, acuerdo.tipo_nombre, f"{acuerdo.tipo_nombre} firmado",
                               acuerdo_id=acuerdo.id)
        doc = pedir_datos = None
        if request.form.get("modelo_doc", type=int):
            from .documentos import campos_a_pedir, generar_documento
            modelo = db.get_or_404(Plantilla, request.form.get("modelo_doc", type=int))
            if campos_a_pedir(modelo):
                pedir_datos = url_for("modelos.generar", op_id=op.id, modelo_id=modelo.id, acuerdo_id=acuerdo.id)
            else:
                doc = generar_documento(modelo, op, current_user, acuerdo=acuerdo)
        notificar_acuerdo(acuerdo, current_user)
        db.session.flush()
        try:  # aviso al socio de que tiene un acuerdo o compromiso de pago (si es fuera de horario, sale mañana)
            from .avisos_acuerdo import avisar_registro

            avisar_registro(acuerdo)
        except Exception as exc:  # nunca impedir el registro del acuerdo por un aviso
            current_app.logger.error(f"Aviso del acuerdo al socio: {exc}")
        db.session.commit()
        flash(f"{acuerdo.tipo_nombre} registrado con {len(acuerdo.cuotas)} pago(s) programado(s). "
              "El responsable recibirá alertas por correo en cada fecha de pago."
              + (" El documento se generó y quedó guardado en Documentos." if doc else ""), "success")
        if pedir_datos:
            flash(f"{acuerdo.tipo_nombre} registrado. Complete los datos que faltan para generar el documento.", "success")
            return redirect(pedir_datos)
        if doc:
            return redirect(url_for("main.ficha", socio_id=op.socio_id, descargar_doc=doc.id) + "#acuerdos")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("main.ficha", socio_id=op.socio_id) + "#acuerdos")


def _plan_del_formulario():
    """Plan de pagos desde el Excel adjunto o desde la tabla editable del formulario."""
    archivo = request.files.get("plan_excel")
    if archivo and archivo.filename:
        return leer_plan_excel(archivo)
    fechas = request.form.getlist("plan_fecha")
    valores = request.form.getlist("plan_valor")
    descs = request.form.getlist("plan_desc")
    plan = []
    for i, f in enumerate(fechas):
        plan.append((a_fecha(f), valores[i] if i < len(valores) else None, descs[i] if i < len(descs) else "Cuota"))
    return plan


@bp.route("/plan/leer", methods=["POST"])
@login_required
def leer_plan():
    """Lee una tabla de pagos (Excel) y la devuelve para mostrarla en el editor antes de guardar."""
    archivo = request.files.get("archivo")
    if not archivo or not archivo.filename:
        return jsonify(error="Seleccione el archivo Excel con la tabla de pagos."), 400
    try:
        plan = leer_plan_excel(archivo)
        if not plan:
            raise ValueError("La tabla no tiene filas con fecha y valor.")
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(plan=[[f.isoformat(), float(v), d] for f, v, d in plan])


@bp.route("/plan/ejemplo")
@login_required
def ejemplo_plan():
    """Excel de ejemplo para armar o simular una tabla de pagos."""
    from datetime import date
    filas = [[date(2027, 1, 5), 500, "Cuota"], [date(2027, 2, 5), 500, "Cuota"],
             [date(2027, 2, 20), 2000, "Abono extraordinario"], [date(2027, 3, 5), 500, "Cuota"]]
    return exportar.excel("tabla_de_pagos_ejemplo", "Tabla de pagos", ["Fecha", "Valor", "Concepto"], filas)


@bp.route("/acuerdo/<int:acuerdo_id>/plan", methods=["GET", "POST"])
@login_required
def editar_plan(acuerdo_id):
    """Cambia fechas y valores de las cuotas pendientes (p. ej. un abono extra o una cuota distinta)."""
    acuerdo = db.get_or_404(Acuerdo, acuerdo_id)
    _operacion_permitida(acuerdo.operacion_id)
    if caso_reservado(current_user, acuerdo.operacion):
        flash("Este socio tiene un reclamo con la cobranza suspendida: solo el administrador puede gestionarlo.", "danger")
        return redirect(url_for("main.ficha", socio_id=acuerdo.socio_id) + "#acuerdos")
    if acuerdo.estado not in ("vigente", "incumplido"):
        flash("Solo se puede modificar el plan de acuerdos vigentes o incumplidos.", "warning")
        return redirect(url_for("main.ficha", socio_id=acuerdo.socio_id) + "#acuerdos")
    if request.method == "POST":
        try:
            modificar_plan(acuerdo, _plan_del_formulario(), current_user, request.form.get("motivo", "").strip())
            notificar_acuerdo(acuerdo, current_user, modificado=True)
            db.session.commit()
            flash("Plan de pagos actualizado.", "success")
            return redirect(url_for("main.ficha", socio_id=acuerdo.socio_id) + "#acuerdos")
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
    pendientes = [[c.fecha_vencimiento.isoformat(), float(c.pendiente), c.descripcion or "Cuota"]
                  for c in acuerdo.cuotas if (c.monto_pagado or 0) == 0]
    parciales = [c for c in acuerdo.cuotas if 0 < (c.monto_pagado or 0) < (c.monto or 0)]
    for c in parciales:  # el saldo de una cuota pagada en parte pasa al nuevo plan
        pendientes.append([c.fecha_vencimiento.isoformat(), float(c.pendiente), c.descripcion or "Cuota"])
    pendientes.sort()
    return render_template("acuerdos/plan.html", acuerdo=acuerdo, plan_inicial=pendientes,
                           pagadas=[c for c in acuerdo.cuotas if (c.monto_pagado or 0) > 0])


@bp.route("/acuerdo/<int:acuerdo_id>/estado", methods=["POST"])
@login_required
def estado_acuerdo(acuerdo_id):
    acuerdo = db.get_or_404(Acuerdo, acuerdo_id)
    _operacion_permitida(acuerdo.operacion_id)
    if caso_reservado(current_user, acuerdo.operacion):
        flash("Este socio tiene un reclamo con la cobranza suspendida: solo el administrador puede gestionarlo.", "danger")
        return redirect(url_for("main.ficha", socio_id=acuerdo.socio_id) + "#acuerdos")
    nuevo = request.form.get("estado")
    if nuevo not in ("vigente", "cumplido", "incumplido", "anulado"):
        abort(400)
    motivo = (request.form.get("motivo") or "").strip()
    acuerdo.estado = nuevo
    if motivo:
        acuerdo.observacion = ((acuerdo.observacion or "") + f"\n{hoy():%d/%m/%Y} {current_user.nombre}: {motivo}").strip()
    auditar("acuerdo_estado", f"Acuerdo #{acuerdo.id} -> {nuevo}. {motivo}")
    db.session.commit()
    flash(f"El acuerdo quedó como {nuevo}.", "success")
    return redirect(url_for("main.ficha", socio_id=acuerdo.socio_id) + "#acuerdos")


@bp.route("/pago/nuevo", methods=["POST"])
@login_required
def nuevo_pago():
    op = _operacion_permitida(request.form.get("operacion_id", type=int))
    try:
        aplicar_pago(op, request.form.get("monto"), a_fecha(request.form.get("fecha")),
                     (request.form.get("referencia") or "").strip() or None, "manual", current_user)
        db.session.commit()
        flash("Pago registrado y aplicado a las cuotas del acuerdo.", "success")
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("main.ficha", socio_id=op.socio_id) + "#acuerdos")


@bp.route("/operacion/<int:op_id>/reasignar", methods=["POST"])
@rol_requerido("admin", "lider")
def reasignar(op_id):
    op = db.get_or_404(Operacion, op_id)
    nuevo = db.get_or_404(User, request.form.get("usuario_id", type=int))
    causal, motivo, error = causal_del_formulario(request.form)
    if error:
        flash(error, "danger")
        return redirect(request.referrer or url_for("main.ficha", socio_id=op.socio_id))
    asignar(op, nuevo.id, motivo, current_user, causal=causal, forma="manual")
    auditar("reasignacion", f"Operación {op.numero} -> {nuevo.usuario}. Causal: {causal}. {motivo}")
    db.session.commit()
    notificar_reasignacion(nuevo, [op], current_user)
    flash(f"Operación {op.numero} asignada a {nuevo.nombre}.", "success")
    return redirect(request.referrer or url_for("main.ficha", socio_id=op.socio_id))


@bp.route("/cartera/reasignar", methods=["POST"])
@rol_requerido("admin", "lider")
def reasignar_lote():
    nuevo = db.get_or_404(User, request.form.get("usuario_id", type=int))
    ids = request.form.getlist("ids", type=int)
    causal, motivo, error = causal_del_formulario(request.form)
    if error:
        flash(error, "danger")
        return redirect(request.referrer or url_for("main.cartera"))
    ops = Operacion.query.filter(Operacion.id.in_(ids)).all()
    for op in ops:
        asignar(op, nuevo.id, motivo or "Reasignación en lote", current_user, causal=causal, forma="lote")
    auditar("reasignacion_lote", f"{len(ids)} operaciones -> {nuevo.usuario}. Causal: {causal}. {motivo}")
    db.session.commit()
    notificar_reasignacion(nuevo, ops, current_user)
    flash(f"{len(ids)} operación(es) asignadas a {nuevo.nombre}.", "success")
    return redirect(request.referrer or url_for("main.cartera"))


# --------------------------------------------------------------------------
# Documentos
# --------------------------------------------------------------------------
def _guardar_documento(archivo, socio_id, operacion_id, tipo, descripcion, acuerdo_id=None, latitud=None,
                       longitud=None, modo_doc=False, firma_fisica=False, soporte=None):
    """Guarda un archivo subido. Las fotos se enderezan y se reducen; los PDF se revisan por si traen firma
    electrónica."""
    return guardar_bytes(archivo.read(), archivo.filename, socio_id, operacion_id, tipo, descripcion,
                         acuerdo_id=acuerdo_id, latitud=latitud, longitud=longitud, modo_doc=modo_doc,
                         firma_fisica=firma_fisica, soporte=soporte)


def guardar_bytes(datos, nombre_original, socio_id, operacion_id, tipo, descripcion, acuerdo_id=None,
                  latitud=None, longitud=None, modo_doc=False, firma_fisica=False, soporte=None, analisis=None):
    from .firmas import revisar_documento
    from .imagenes import EXT_IMAGEN, analizar, analizar_pdf, optimizar

    nombre = secure_filename(nombre_original or "") or "archivo"
    ext = nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""
    if ext not in current_app.config["ALLOWED_EXTENSIONS"]:
        raise ValueError(f"Tipo de archivo no permitido (.{ext}). Use PDF, imágenes, Word o Excel.")
    # El origen (foto o escaneo) y la tinta se analizan antes de reducir la foto, que borra esos datos
    if analisis is None:
        if ext in EXT_IMAGEN:
            analisis = analizar(datos, soporte if firma_fisica else None)
            if analisis and not firma_fisica:
                analisis = {k: analisis[k] for k in ("captura", "equipo", "fecha_toma")}
        elif ext == "pdf":
            analisis = analizar_pdf(datos)
    if ext in EXT_IMAGEN:
        reducida = optimizar(datos, documento=modo_doc)
        if reducida is not None:
            datos, ext = reducida, "jpg"
            base = (nombre_original or "foto").rsplit(".", 1)[0]
            nombre_original = f"{base}.jpg"
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], str(socio_id))
    os.makedirs(carpeta, exist_ok=True)
    interno = f"{uuid.uuid4().hex}.{ext}"
    ruta = os.path.join(carpeta, interno)
    with open(ruta, "wb") as fh:
        fh.write(datos)
    doc = Documento(socio_id=socio_id, operacion_id=operacion_id, acuerdo_id=acuerdo_id, usuario_id=current_user.id,
                    tipo=tipo, descripcion=descripcion, nombre_original=nombre_original, archivo=interno,
                    tamano=len(datos), latitud=latitud, longitud=longitud, origen=_origen_peticion(),
                    firma_fisica=bool(firma_fisica) or None, soporte=soporte if firma_fisica else None,
                    captura=(analisis or {}).get("captura"),
                    analisis=json.dumps(analisis, ensure_ascii=False) if analisis else None)
    revisar_documento(doc, ruta)
    leer_documento(doc, ruta)
    db.session.add(doc)
    return doc


def leer_documento(doc, ruta=None):
    """Saca el texto del documento (Word, PDF, OCR de fotos y escaneos) para leerlo y buscarlo."""
    from .lector import extraer_texto

    ruta = ruta or os.path.join(current_app.config["UPLOAD_FOLDER"], str(doc.socio_id), doc.archivo)
    doc.texto, doc.texto_metodo = extraer_texto(ruta, doc.extension)
    doc.texto_leido = ahora()


def _origen_peticion():
    """«movil» si la carga viene de un celular o tableta (aplicación instalada o navegador del teléfono)."""
    ua = (request.user_agent.string or "").lower()
    return "movil" if request.form.get("movil") == "1" or any(x in ua for x in ("mobi", "android", "iphone", "ipad")) \
        else "web"


def _filtrar_documentos():
    """Documentos que el usuario puede ver, con los filtros de la pantalla «Documentos cargados»."""
    ops = _ops_visibles()
    q = Documento.query.join(Socio, Documento.socio_id == Socio.id)
    if not current_user.ve_todo:
        ids = ops.with_entities(Operacion.id)
        socios = ops.with_entities(Operacion.socio_id)
        q = q.filter(or_(Documento.operacion_id.in_(ids),
                         db.and_(Documento.operacion_id.is_(None), Documento.socio_id.in_(socios))))
    f = request.args
    desde, hasta = _fecha_param("desde", None), _fecha_param("hasta", None)
    if desde:
        q = q.filter(Documento.fecha >= desde)
    if hasta:
        q = q.filter(Documento.fecha < hasta + timedelta(days=1))
    if f.get("usuario", type=int):
        q = q.filter(Documento.usuario_id == f.get("usuario", type=int))
    if f.get("origen") in ("movil", "web", "generado"):
        q = q.filter(Documento.origen == f["origen"])
    if f.get("firma") == "con":
        q = q.filter(Documento.firma_estado.in_(("valida", "integra", "invalida")))
    elif f.get("firma") in ("valida", "integra", "invalida"):
        q = q.filter(Documento.firma_estado == f["firma"])
    if f.get("gps") == "1":
        q = q.filter(Documento.latitud.isnot(None))
    if f.get("soporte") == "cualquiera":
        q = q.filter(Documento.firma_fisica.is_(True))
    elif f.get("soporte") == "revisar":
        q = q.filter(Documento.firma_fisica.is_(True), Documento.analisis.like('%"alerta": "%'))
    elif f.get("soporte"):
        q = q.filter(Documento.firma_fisica.is_(True), Documento.soporte == f["soporte"])
    texto = (f.get("q") or "").strip()
    if texto:
        patron = f"%{texto}%"
        q = q.filter(or_(Socio.cedula.ilike(patron), Socio.nombre.ilike(patron), Documento.nombre_original.ilike(patron),
                         Documento.descripcion.ilike(patron)))
    contenido = (f.get("contenido") or "").strip()
    if contenido:
        for palabra in contenido.split()[:6]:  # todas las palabras, en cualquier orden
            q = q.filter(Documento.texto.ilike(f"%{palabra}%"))
    return q


@bp.route("/documentos-cargados")
@login_required
def documentos_cargados():
    """Todos los documentos y fotos cargados (desde el celular o la web), por causal y por fecha de carga."""
    q = _filtrar_documentos()
    causales = q.with_entities(func.coalesce(Documento.tipo, "Sin clasificar"), func.count(Documento.id)) \
        .group_by(func.coalesce(Documento.tipo, "Sin clasificar")).order_by(func.count(Documento.id).desc()).all()
    causal = request.args.get("causal")
    if causal:
        q = q.filter(Documento.tipo.is_(None)) if causal == "Sin clasificar" else q.filter(Documento.tipo == causal)
    pagina = q.options(joinedload(Documento.usuario), joinedload(Documento.operacion), contains_eager(Documento.socio)) \
        .order_by(Documento.fecha.desc(), Documento.id.desc()) \
        .paginate(per_page=current_app.config["ITEMS_POR_PAGINA"], error_out=False)
    usuarios = User.query.filter(User.activo.is_(True)).order_by(User.nombre).all() \
        if current_user.rol in ("admin", "lider", "jefe_agencia") else []
    return render_template("documentos/lista.html", pagina=pagina, causales=causales, causal=causal,
                           total=sum(n for _, n in causales), usuarios=usuarios, ESTADOS_FIRMA=ESTADOS_FIRMA)


@bp.route("/documentos-cargados/exportar")
@login_required
def exportar_documentos():
    from .imagenes import CAPTURAS, SOPORTES

    q = _filtrar_documentos()
    if request.args.get("causal"):
        c = request.args["causal"]
        q = q.filter(Documento.tipo.is_(None)) if c == "Sin clasificar" else q.filter(Documento.tipo == c)
    base = (current_app.config.get("URL_PUBLICA") or request.host_url.rstrip("/") + (request.script_root or ""))
    filas = [[d.fecha, d.tipo or "Sin clasificar", d.socio.cedula, d.socio.nombre,
              d.operacion.numero if d.operacion else "", (d.operacion.numero_juicio or "") if d.operacion else "",
              d.nombre_original, d.descripcion, {"movil": "Celular", "web": "Web", "generado": "Generado"}.get(d.origen, ""),
              d.usuario.nombre if d.usuario else "", ESTADOS_FIRMA.get(d.firma_estado, ("",))[0] if d.firma_estado else "",
              SOPORTES.get(d.soporte, "") if d.firma_fisica else "",
              CAPTURAS.get(d.captura, "") if d.captura else "", d.analisis_firma.get("indicio") or "",
              d.analisis_firma.get("alerta") or "",
              d.latitud, d.longitud, f"{base}/documento/{d.id}"]
             for d in q.options(joinedload(Documento.usuario), joinedload(Documento.operacion), contains_eager(Documento.socio))
             .order_by(Documento.tipo, Documento.fecha.desc()).limit(200000)]
    return exportar.excel("documentos_cargados", "Documentos", [
        "Fecha de carga", "Causal / tipo", "Cédula", "Socio", "Operación", "Juicio", "Archivo", "Descripción",
        "Cargado desde", "Cargado por", "Firma electrónica", "Firma física (soporte declarado)", "Captura",
        "Indicio de la tinta", "Alerta", "Latitud", "Longitud", "Enlace"], filas)


@bp.route("/documento/nuevo", methods=["POST"])
@login_required
def nuevo_documento():
    from .imagenes import EXT_IMAGEN, unir_en_pdf

    socio = db.get_or_404(Socio, request.form.get("socio_id", type=int))
    if not puede_ver_socio(current_user, socio):
        abort(403)
    f = request.form
    op_id = f.get("operacion_id", type=int)
    if op_id:
        _operacion_permitida(op_id)
    archivos = [a for a in request.files.getlist("archivo") if a and a.filename]
    lat, lng = _coordenada(f.get("latitud"), 90), _coordenada(f.get("longitud"), 180)
    modo_doc = f.get("modo_documento") == "1"
    tipo, descripcion = f.get("tipo"), f.get("descripcion")
    from .imagenes import SOPORTES, analizar, combinar

    firma_fisica = f.get("firma_fisica") == "1"
    soporte = f.get("soporte") if f.get("soporte") in SOPORTES else None
    try:
        if not archivos:
            raise ValueError("Seleccione al menos un archivo o tome una foto.")
        fotos = [a for a in archivos if a.filename.rsplit(".", 1)[-1].lower() in EXT_IMAGEN]
        otros = [a for a in archivos if a not in fotos]
        guardados = []
        if firma_fisica and not soporte:
            raise ValueError("Indique si el documento con firma física es original, copia simple o copia certificada.")
        if f.get("unir_pdf") == "1" and len(fotos) > 1:
            contenidos = [a.read() for a in fotos]
            analisis = combinar([analizar(x, soporte if firma_fisica else None) for x in contenidos],
                                soporte if firma_fisica else None)
            if analisis and not firma_fisica:
                analisis = {k: analisis[k] for k in ("captura", "equipo", "fecha_toma")}
            pdf = unir_en_pdf(contenidos, documento=modo_doc)
            if pdf is None:
                raise ValueError("No se pudieron leer las fotos.")
            nombre = secure_filename(f"{tipo or 'Documento'} {hoy().strftime('%Y-%m-%d')}.pdf") or "documento.pdf"
            guardados.append(guardar_bytes(pdf, nombre, socio.id, op_id, tipo,
                                           f"{descripcion} ({len(fotos)} páginas)" if descripcion else f"{len(fotos)} páginas", latitud=lat, longitud=lng,
                                           firma_fisica=firma_fisica, soporte=soporte, analisis=analisis))
            fotos = []
        for archivo in fotos + otros:
            guardados.append(_guardar_documento(archivo, socio.id, op_id, tipo, descripcion, latitud=lat,
                                                longitud=lng, modo_doc=modo_doc, firma_fisica=firma_fisica,
                                                soporte=soporte))
        db.session.commit()
        msg = f"{len(guardados)} documento(s) cargado(s)."
        firmados = [d for d in guardados if d.firma_estado and d.firma_estado != "sin_firma"]
        for d in firmados:
            msg += f" {d.nombre_original}: {d.firmas.get('resumen', '')}"
        alertas = [f"{d.nombre_original}: {d.analisis_firma['alerta']}" for d in guardados
                   if d.firma_fisica and d.analisis_firma.get("alerta")]
        msg += "".join(" " + a for a in alertas)
        flash(msg, "danger" if any(d.firma_estado == "invalida" for d in firmados)
              else ("warning" if alertas else "success"))
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    return redirect(url_for("main.ficha", socio_id=socio.id) + "#documentos")


@bp.route("/documento/<int:doc_id>/firma", methods=["POST"])
@login_required
def revisar_firma_documento(doc_id):
    """Vuelve a validar la firma electrónica de un PDF ya cargado (p. ej. tras agregar una entidad de confianza)."""
    from .firmas import revisar_documento

    doc = _documento_permitido(doc_id)
    res = revisar_documento(doc, os.path.join(current_app.config["UPLOAD_FOLDER"], str(doc.socio_id), doc.archivo))
    db.session.commit()
    flash(res["resumen"] if res else "Solo se revisan firmas de documentos PDF.",
          "danger" if res and res["estado"] == "invalida" else "info")
    return redirect(url_for("main.ficha", socio_id=doc.socio_id) + "#documentos")


def _documento_permitido(doc_id):
    doc = db.get_or_404(Documento, doc_id)
    if doc.operacion_id:
        _operacion_permitida(doc.operacion_id)
    elif not puede_ver_socio(current_user, db.session.get(Socio, doc.socio_id)):
        abort(403)
    return doc


@bp.route("/documento/<int:doc_id>/leer")
@login_required
def leer(doc_id):
    """Ver el documento dentro del CRM (Word, PDF, imagen, Excel o texto) y su texto, sin descargarlo."""
    from . import lector

    doc = _documento_permitido(doc_id)
    ruta = os.path.join(current_app.config["UPLOAD_FOLDER"], str(doc.socio_id), doc.archivo)
    if not os.path.exists(ruta):
        abort(404)
    vista = lector.tipo_vista(doc.extension)
    contenido_html = lector.word_html(ruta, doc.extension) if vista == "word" else None
    filas = lector.excel_filas(ruta, doc.extension) if vista == "excel" else None
    if doc.texto_leido is None:  # documentos cargados antes de esta función
        leer_documento(doc, ruta)
        db.session.commit()
    auditar("documento_leido", f"Documento #{doc.id} {doc.nombre_original}", current_user)
    db.session.commit()
    return render_template("documentos/leer.html", doc=doc, vista=vista, contenido_html=contenido_html, filas=filas,
                           buscar=request.args.get("buscar", ""), METODOS=lector.METODOS,
                           ocr=lector.ocr_disponible())


@bp.route("/documento/<int:doc_id>/releer", methods=["POST"])
@login_required
def releer(doc_id):
    doc = _documento_permitido(doc_id)
    leer_documento(doc)
    db.session.commit()
    flash("Documento leído de nuevo." if doc.texto else "No se encontró texto en el documento.",
          "success" if doc.texto else "warning")
    return redirect(url_for("main.leer", doc_id=doc.id))


@bp.route("/documento/<int:doc_id>")
@login_required
def ver_documento(doc_id):
    doc = _documento_permitido(doc_id)
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], str(doc.socio_id))
    return send_from_directory(carpeta, doc.archivo, download_name=doc.nombre_original,
                               as_attachment=request.args.get("descargar") == "1")


# --------------------------------------------------------------------------
# Cartera
# --------------------------------------------------------------------------
def _filtrar_cartera():
    q = _ops_visibles().join(Socio)
    f = request.args
    estado = f.get("estado", "activa")
    if estado:
        q = q.filter(Operacion.estado == estado)
    if f.get("tipo"):
        q = q.filter(Operacion.tipo_cartera == f["tipo"])
    if f.get("asignado") == "ninguno":
        q = q.filter(Operacion.asignado_a_id.is_(None))
    elif f.get("asignado", type=int):
        q = q.filter(Operacion.asignado_a_id == f.get("asignado", type=int))
    if f.get("agencia"):
        q = q.filter(Operacion.agencia == f["agencia"])
    if f.get("mora_min", type=int) is not None:
        q = q.filter(Operacion.dias_mora >= f.get("mora_min", type=int))
    if f.get("mora_max", type=int) is not None:
        q = q.filter(Operacion.dias_mora <= f.get("mora_max", type=int))
    if f.get("estado_procesal"):
        q = q.filter(Operacion.estado_procesal == f["estado_procesal"])
    if f.get("sin_gestion"):
        limite = hoy() - timedelta(days=current_app.config["DIAS_SIN_GESTION"])
        q = q.filter(or_(Operacion.ultima_gestion.is_(None), Operacion.ultima_gestion < limite))
    if f.get("q"):
        patron = f"%{f['q'].strip()}%"
        q = q.filter(or_(Socio.cedula.like(patron), Socio.nombre.ilike(patron), Operacion.numero.ilike(patron)))
    # Comparación con la carga anterior: ¿pagó (bajó el saldo), empeoró o sigue igual?
    variacion = f.get("variacion")
    if variacion == "bajo":
        q = q.filter(Operacion.saldo_total < Operacion.saldo_anterior)
    elif variacion == "subio":
        q = q.filter(Operacion.saldo_total > Operacion.saldo_anterior)
    elif variacion == "igual":
        q = q.filter(Operacion.saldo_total == Operacion.saldo_anterior)
    elif variacion == "mas_mora":
        q = q.filter(Operacion.dias_mora > Operacion.dias_mora_anterior)
    if f.get("nuevas"):
        ultima = db.session.query(func.max(Carga.fecha)).scalar()
        if ultima:
            q = q.filter(Operacion.fecha_asignacion >= ultima - timedelta(minutes=1))
    if f.get("acuerdo") in ("con", "sin"):
        con = db.session.query(Acuerdo.operacion_id).filter(Acuerdo.estado == "vigente")
        q = q.filter(Operacion.id.in_(con) if f["acuerdo"] == "con" else ~Operacion.id.in_(con))
    orden = {
        "mora": Operacion.dias_mora.desc(), "saldo": Operacion.saldo_total.desc(), "nombre": Socio.nombre,
        "gestion": Operacion.ultima_gestion.asc().nullsfirst(),
        "variacion": (Operacion.saldo_total - Operacion.saldo_anterior).asc(),
    }.get(f.get("orden"), Operacion.dias_mora.desc())
    return q.order_by(orden, Operacion.id)


@bp.route("/cartera")
@login_required
def cartera():
    q = _filtrar_cartera()
    pagina = (q).paginate(per_page=current_app.config["ITEMS_POR_PAGINA"], error_out=False)
    agencias = [a for (a,) in db.session.query(Operacion.agencia).distinct().order_by(Operacion.agencia) if a]
    totales = q.order_by(None).with_entities(func.count(Operacion.id), func.coalesce(func.sum(Operacion.saldo_total), 0)).one()
    return render_template(
        "cartera/lista.html", pagina=pagina, agencias=agencias, totales=totales,
        usuarios=_usuarios_asignables() if current_user.rol in ("admin", "lider", "jefe_agencia") else [],
        estados_procesales=Catalogo.valores("estado_procesal"), puede_reasignar=puede_reasignar(current_user),
        causales_reasignacion=causales_reasignacion() if puede_reasignar(current_user) else [],
    )


@bp.route("/cartera/exportar")
@login_required
def exportar_cartera():
    filas = []
    con_acuerdo = {sid for (sid,) in db.session.query(Acuerdo.socio_id).filter(Acuerdo.estado == "vigente")}
    consulta = _filtrar_cartera().options(contains_eager(Operacion.socio), joinedload(Operacion.asignado_a))
    for op in consulta.limit(100000):
        s = op.socio
        filas.append([
            s.cedula, s.nombre, op.numero, op.tipo_nombre, op.producto, op.agencia, op.monto_original,
            op.saldo_capital, op.saldo_interes, op.saldo_mora, op.saldo_otros, op.saldo_vencido, op.saldo_total,
            op.saldo_anterior, op.variacion_saldo, op.dias_mora,
            op.dias_mora_anterior, op.estado, op.numero_juicio,
            TIPOS_PROCESO.get(op.tipo_proceso, op.tipo_proceso or "").split(" (")[0], op.juzgado, op.estado_procesal, op.asignado_a.nombre if op.asignado_a else "",
            op.asignado_a.rol_nombre if op.asignado_a else "", op.fecha_asignacion, op.ultima_gestion,
            "Sí" if s.id in con_acuerdo else "No", s.celular, s.telefono, s.email, s.direccion,
        ])
    return exportar.excel("cartera", "Cartera", [
        "Cédula", "Nombre", "Operación", "Tipo cartera", "Producto", "Agencia", "Monto original", "Saldo capital",
        "Interés", "Interés de mora", "Otros", "Saldo vencido", "Saldo total", "Saldo carga anterior", "Variación saldo",
        "Días mora", "Días mora carga anterior", "Estado", "N° juicio", "Procedimiento", "Juzgado", "Estado procesal",
        "Responsable", "Rol responsable", "Fecha asignación", "Última gestión", "Acuerdo vigente", "Celular",
        "Teléfono", "Email", "Dirección",
    ], filas)


# --------------------------------------------------------------------------
# Cargas de cartera
# --------------------------------------------------------------------------
@bp.route("/cargas", methods=["GET", "POST"])
@login_required
def cargas():
    if not puede_cargar_cartera(current_user):
        abort(403)
    if request.method == "POST":
        archivo = request.files.get("archivo")
        tipo = request.form.get("tipo_cartera")
        retirar = request.form.get("modo", "completa") == "completa"
        historica = request.form.get("modo") == "historica"
        sin_asignar = request.form.get("usuario_destino") == "pendiente"
        destino_id = None if sin_asignar else request.form.get("usuario_destino", type=int)
        try:
            if not archivo or not archivo.filename:
                raise CargaError("Seleccione el archivo del core.")
            if not archivo.filename.lower().endswith(EXTENSIONES):
                raise CargaError("Formato no aceptado. Use Excel (.xlsx o .xls), texto (.csv o .txt), .dbf, .xml o .json.")
            nombre_perfil = request.form.get("perfil") or ""
            conf = perfil_core(nombre_perfil)
            if nombre_perfil and conf is None:
                raise CargaError("El perfil del core elegido ya no existe.")
            if tipo not in TIPOS_CARTERA:
                raise CargaError("Seleccione el tipo de cartera.")
            solo_usuario = None
            if destino_id:
                solo_usuario = db.session.get(User, destino_id)
                if not solo_usuario or not solo_usuario.activo:
                    raise CargaError("El usuario elegido no existe o está inactivo.")
            filas = leer_excel(archivo, archivo.filename, conf)
            if historica:
                if current_user.rol != "admin":
                    raise CargaError("Solo la administración puede subir cortes históricos.")
                from .historico import fecha_de_nombre, procesar_historica
                try:
                    fecha_corte = a_fecha(request.form.get("fecha_corte")) or fecha_de_nombre(archivo.filename)
                except ValueError:
                    fecha_corte = None
                carga = procesar_historica(filas, tipo, current_user, fecha_corte, archivo.filename)
                flash(f"Carga histórica guardada como foto del {carga.fecha:%d/%m/%Y}: {carga.continuan} operaciones. "
                      "No se cambió la cartera actual.", "success")
                return redirect(url_for("main.detalle_carga", carga_id=carga.id))
            conflictos = dobles_asignaciones(filas, tipo, solo_usuario)
            if conflictos:
                # Nada se aplica hasta que la administración decida qué hacer con cada socio.
                archivo.stream.seek(0)
                token = _guardar_carga_pendiente(archivo, tipo, retirar, destino_id, sin_asignar, nombre_perfil)
                return render_template("cartera/confirmar_dobles.html", conflictos=conflictos, token=token,
                                       tipo=tipo, archivo=archivo.filename, solo_usuario=solo_usuario,
                                       DECISIONES=DECISIONES_DOBLE, total=len(filas))
            carga = procesar_carga(filas, tipo, current_user, "excel", archivo.filename, retirar=retirar,
                                   solo_usuario=solo_usuario, sin_asignar=sin_asignar)
            if carga.sin_asignar:
                flash(f"Carga aplicada. {carga.sin_asignar} operación(es) quedaron sin responsable: elija cómo asignarlos.",
                      "warning")
                return redirect(url_for("asignacion.inicio", carga=carga.id, tipo=tipo))
            flash("Carga aplicada correctamente.", "success")
            return redirect(url_for("main.detalle_carga", carga_id=carga.id))
        except CargaError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
    historial = Carga.query.order_by(Carga.fecha.desc()).limit(50).all()
    receptores = {t: User.query.filter(User.activo.is_(True), User.recibe_cartera.in_([t, "ambas"]),
                                       User.peso_asignacion > 0).count() for t in TIPOS_CARTERA}
    from .corte_diario import ultimo_estado
    from .intercambio import conf

    return render_template("cartera/cargas.html", historial=historial, receptores=receptores,
                           usuarios=_usuarios_asignables(), perfiles=sorted(perfiles_core()), conf=conf,
                           corte=ultimo_estado())


def _carpeta_pendientes():
    carpeta = os.path.join(current_app.config["UPLOAD_FOLDER"], "_cargas_pendientes")
    os.makedirs(carpeta, exist_ok=True)
    limite = datetime.now().timestamp() - 86400  # las cargas no confirmadas se borran al día siguiente
    for nombre in os.listdir(carpeta):
        ruta = os.path.join(carpeta, nombre)
        if os.path.getmtime(ruta) < limite:
            os.remove(ruta)
    return carpeta


def _guardar_carga_pendiente(archivo, tipo, retirar, destino_id, sin_asignar=False, perfil=""):
    token = secrets.token_hex(16)
    carpeta = _carpeta_pendientes()
    archivo.save(os.path.join(carpeta, f"{token}.xlsx"))  # se guarda con nombre fijo; el formato va en "archivo"
    with open(os.path.join(carpeta, f"{token}.json"), "w", encoding="utf-8") as f:
        json.dump({"tipo": tipo, "retirar": retirar, "destino_id": destino_id, "archivo": archivo.filename,
                   "usuario_id": current_user.id, "sin_asignar": sin_asignar, "perfil": perfil}, f)
    return token


@bp.route("/cargas/confirmar/<token>", methods=["POST"])
@login_required
def confirmar_carga(token):
    if not puede_cargar_cartera(current_user) or not re.fullmatch(r"[0-9a-f]{32}", token):
        abort(403)
    carpeta = _carpeta_pendientes()
    ruta_xlsx, ruta_json = os.path.join(carpeta, f"{token}.xlsx"), os.path.join(carpeta, f"{token}.json")
    if not os.path.exists(ruta_json):
        flash("Esa carga ya se aplicó, se canceló o venció. Súbala de nuevo.", "warning")
        return redirect(url_for("main.cargas"))
    with open(ruta_json, encoding="utf-8") as f:
        meta = json.load(f)
    if meta["usuario_id"] != current_user.id:
        abort(403)

    def borrar():
        for ruta in (ruta_xlsx, ruta_json):
            if os.path.exists(ruta):
                os.remove(ruta)

    if request.form.get("accion") == "cancelar":
        borrar()
        flash("Carga cancelada. No se aplicó ningún cambio.", "info")
        return redirect(url_for("main.cargas"))
    solo_usuario = db.session.get(User, meta["destino_id"]) if meta["destino_id"] else None
    try:
        filas = leer_excel(ruta_xlsx, meta["archivo"], perfil_core(meta.get("perfil")))
        conflictos = dobles_asignaciones(filas, meta["tipo"], solo_usuario)
        decisiones = {c["cedula"]: request.form.get(f"d_{c['cedula']}") for c in conflictos}
        faltan = [c for c in conflictos if decisiones[c["cedula"]] not in DECISIONES_DOBLE]
        if faltan or not request.form.get("consciente"):
            flash("Elija qué hacer con cada socio y marque la casilla de confirmación." if faltan else
                  "Marque la casilla de confirmación para aplicar la carga.", "danger")
            return render_template("cartera/confirmar_dobles.html", conflictos=conflictos, token=token,
                                   tipo=meta["tipo"], archivo=meta["archivo"], solo_usuario=solo_usuario,
                                   DECISIONES=DECISIONES_DOBLE, total=len(filas), elegidas=decisiones)
        carga = procesar_carga(filas, meta["tipo"], current_user, "excel", meta["archivo"], retirar=meta["retirar"],
                               solo_usuario=solo_usuario, decisiones=decisiones,
                               sin_asignar=meta.get("sin_asignar", False))
    except CargaError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(url_for("main.cargas"))
    borrar()
    flash("Carga aplicada con sus decisiones sobre las dobles asignaciones.", "success")
    if carga.sin_asignar:
        return redirect(url_for("asignacion.inicio", carga=carga.id, tipo=carga.tipo_cartera))
    return redirect(url_for("main.detalle_carga", carga_id=carga.id))


@bp.route("/operacion/<int:op_id>/corresponsable/quitar", methods=["POST"])
@rol_requerido("admin", "lider")
def quitar_corresponsable(op_id):
    op = db.get_or_404(Operacion, op_id)
    if op.corresponsable:
        nombre = op.corresponsable.nombre
        auditar("doble_asignacion", f"Operación {op.numero}: se quitó a {nombre} como corresponsable")
        op.corresponsable_id = None
        db.session.commit()
        flash(f"{nombre} ya no es corresponsable de la operación {op.numero}.", "success")
    return redirect(url_for("main.ficha", socio_id=op.socio_id))


@bp.route("/cargas/plantilla")
@login_required
def plantilla():
    return exportar.plantilla_cartera()


@bp.route("/cargas/<int:carga_id>")
@login_required
def detalle_carga(carga_id):
    if not puede_cargar_cartera(current_user):
        abort(403)
    carga = db.get_or_404(Carga, carga_id)
    resultado = request.args.get("resultado")
    q = carga.detalles
    if resultado:
        q = q.filter(CargaDetalle.resultado == resultado)
    pagina = (q.order_by(CargaDetalle.resultado, CargaDetalle.fila)).paginate(per_page=100, error_out=False)
    por_usuario = (
        db.session.query(User.nombre, func.count(CargaDetalle.id))
        .join(User, CargaDetalle.asignado_a_id == User.id)
        .filter(CargaDetalle.carga_id == carga.id, CargaDetalle.resultado.in_(["nuevo", "reingreso", "cambio_tipo"]))
        .group_by(User.nombre).order_by(User.nombre).all()
    )
    return render_template("cartera/detalle_carga.html", carga=carga, pagina=pagina, resultado=resultado,
                           RESULTADOS=RESULTADOS, por_usuario=por_usuario)


@bp.route("/cargas/<int:carga_id>/exportar")
@login_required
def exportar_carga(carga_id):
    if not puede_cargar_cartera(current_user):
        abort(403)
    carga = db.get_or_404(Carga, carga_id)
    filas = [[d.fila, d.numero_operacion, d.cedula, d.nombre, RESULTADOS.get(d.resultado, d.resultado),
              d.asignado_a.nombre if d.asignado_a else "", d.mensaje]
             for d in carga.detalles.order_by(CargaDetalle.resultado, CargaDetalle.fila)]
    return exportar.excel(f"carga_{carga.id}", "Resultado carga",
                          ["Fila", "Operación", "Cédula", "Nombre", "Resultado", "Asignado a", "Mensaje"], filas)


# --------------------------------------------------------------------------
# Gestiones (seguimiento diario) y acuerdos
# --------------------------------------------------------------------------
def _filtrar_gestiones():
    h = hoy()
    desde = _fecha_param("desde", h - timedelta(days=7))
    hasta = _fecha_param("hasta", h)
    ids = _ops_visibles().with_entities(Operacion.id)
    q = Gestion.query.filter(Gestion.operacion_id.in_(ids), Gestion.fecha >= desde,
                             Gestion.fecha < hasta + timedelta(days=1))
    f = request.args
    if f.get("usuario", type=int):
        q = q.filter(Gestion.usuario_id == f.get("usuario", type=int))
    if f.get("categoria"):
        q = q.filter(Gestion.categoria == f["categoria"])
    if f.get("tipo"):
        q = q.filter(Gestion.tipo == f["tipo"])
    if f.get("resultado"):
        q = q.filter(Gestion.resultado == f["resultado"])
    if f.get("quien") == "automatica":
        q = q.filter(Gestion.automatica)
    elif f.get("quien") == "persona":
        q = q.filter(~Gestion.automatica)
    # Socio por cédula o nombre: todas las palabras, en cualquier orden («juan perez» encuentra PEREZ JUAN)
    for palabra in (f.get("q") or "").split():
        q = q.filter(Gestion.socio.has(or_(Socio.nombre.icontains(palabra, autoescape=True),
                                           Socio.cedula.icontains(palabra, autoescape=True))))
    return q.order_by(Gestion.fecha.desc()), desde, hasta


@bp.route("/gestiones")
@login_required
def gestiones():
    q, desde, hasta = _filtrar_gestiones()
    pagina = (q).paginate(per_page=current_app.config["ITEMS_POR_PAGINA"], error_out=False)
    usuarios = User.query.filter(User.activo.is_(True)).order_by(User.nombre).all() \
        if current_user.rol in ("admin", "lider", "jefe_agencia") else []
    h = hoy()
    fin_anterior = h.replace(day=1) - timedelta(days=1)
    rapidos = [("Hoy", h, h), ("Este mes", h.replace(day=1), h), ("Mes anterior", fin_anterior.replace(day=1), fin_anterior),
               ("Todo", date(2000, 1, 1), h)]
    return render_template("gestiones/lista.html", pagina=pagina, desde=desde, hasta=hasta, usuarios=usuarios,
                           rapidos=rapidos, otros={k: v for k, v in request.args.items() if k not in ("desde", "hasta", "page")},
                           tipos=[t for t in Catalogo.valores("gestion_prejudicial") if rama_de(t) != "procesal"] + ["Actuación procesal"],
                           resultados=Catalogo.valores("resultado"))


@bp.route("/gestiones/exportar")
@login_required
def exportar_gestiones():
    q, _, _ = _filtrar_gestiones()
    filas = [[g.socio.cedula, g.operacion.numero if g.operacion else "", g.fecha, g.socio.nombre,
              g.operacion.tipo_nombre if g.operacion else "", g.operacion.numero_juicio if g.operacion else "",
              "Judicial" if g.categoria == "judicial" else "Cobranza", rama_nombre(g), g.tipo, g.resultado,
              g.estado_procesal, g.contacto, g.observacion, g.monto_promesa, g.fecha_promesa,
              g.fecha_proxima_accion, g.proxima_accion, g.usuario.nombre, g.usuario.rol_nombre, g.realizada_por]
             for g in q.options(joinedload(Gestion.socio), joinedload(Gestion.operacion), joinedload(Gestion.usuario))
             .limit(200000)]
    return exportar.excel("gestiones", "Gestiones", [
        "Cédula", "Operación", "Fecha y hora", "Socio", "Tipo cartera", "N° juicio", "Categoría", "Rama", "Tipo gestión", "Resultado",
        "Estado procesal", "Contacto", "Observación", "Monto promesa", "Fecha promesa", "Próxima acción (fecha)",
        "Próxima acción", "Registrado por", "Rol", "Realizada por",
    ], filas)


def _filtrar_acuerdos():
    ids = _ops_visibles().with_entities(Operacion.id)
    q = Acuerdo.query.filter(Acuerdo.operacion_id.in_(ids))
    estado = request.args.get("estado", "vigente")
    if estado:
        q = q.filter(Acuerdo.estado == estado)
    if request.args.get("tipo"):
        q = q.filter(Acuerdo.tipo == request.args["tipo"])
    return q.order_by(Acuerdo.fecha.desc())


@bp.route("/acuerdos")
@login_required
def acuerdos():
    from .alivios import alivios_de_acuerdos, ids_con_sustento, resumen

    if request.args.get("tipo") == "alivio":  # alivios financieros dentro de Acuerdos
        pagina = alivios_de_acuerdos(current_user, request.args.get("estado", "vigente")) \
            .paginate(per_page=current_app.config["ITEMS_POR_PAGINA"], error_out=False)
    else:
        pagina = (_filtrar_acuerdos()).paginate(per_page=current_app.config["ITEMS_POR_PAGINA"], error_out=False)
    from .alivios import alivios_visibles

    todos = alivios_visibles(current_user).all()
    return render_template("acuerdos/lista.html", pagina=pagina,
                           R_alivios=resumen(todos, ids_con_sustento([x.id for x in todos])),
                           con_sustento=ids_con_sustento([x.id for x in pagina.items])
                           if request.args.get("tipo") == "alivio" else set())


@bp.route("/acuerdos/exportar")
@login_required
def exportar_acuerdos():
    if request.args.get("tipo") == "alivio":
        from .alivios import ENCABEZADOS, _filas_export, alivios_de_acuerdos, ids_con_sustento

        alivios = alivios_de_acuerdos(current_user, request.args.get("estado", "vigente")).all()
        return exportar.excel("alivios_financieros", "Alivios", ENCABEZADOS,
                              _filas_export(alivios, ids_con_sustento([x.id for x in alivios])))
    filas = []
    for a in _filtrar_acuerdos().limit(100000):
        prox = a.proxima_cuota
        filas.append([a.fecha, a.tipo_nombre, a.socio.cedula, a.socio.nombre, a.operacion.numero, a.monto_total,
                      a.cuota_inicial, a.numero_cuotas, a.total_pagado, a.saldo, len(a.cuotas_vencidas),
                      prox.fecha_vencimiento if prox else None, prox.monto if prox else None, a.estado,
                      a.usuario.nombre, a.observacion, a.deuda_original, a.valor_condonado, a.motivo_condonacion,
                      (f"{a.reclamo.tipo_nombre}: {a.reclamo.causa_nombre}") if a.reclamo else ""])
    return exportar.excel("acuerdos", "Acuerdos", [
        "Fecha", "Tipo", "Cédula", "Socio", "Operación", "Monto total", "Cuota inicial", "N° cuotas", "Pagado",
        "Saldo", "Cuotas vencidas", "Próxima cuota", "Valor próxima cuota", "Estado", "Registrado por", "Observación",
        "Deuda reconocida", "Valor condonado", "Motivo condonación", "Derivado de reclamo",
    ], filas)


@bp.route("/acuerdos/cuotas/exportar")
@login_required
def exportar_cuotas():
    ids = _filtrar_acuerdos().with_entities(Acuerdo.id)
    cuotas = CuotaAcuerdo.query.filter(CuotaAcuerdo.acuerdo_id.in_(ids)).order_by(CuotaAcuerdo.fecha_vencimiento)
    filas = [[c.acuerdo.socio.cedula, c.acuerdo.socio.nombre, c.acuerdo.operacion.numero, c.acuerdo.tipo_nombre,
              c.numero, c.fecha_vencimiento, c.monto, c.monto_pagado, c.fecha_pago,
              "Pagada" if c.pagada else ("Vencida" if c.fecha_vencimiento < hoy() else "Pendiente")]
             for c in cuotas.limit(200000)]
    return exportar.excel("cuotas", "Cuotas", ["Cédula", "Socio", "Operación", "Tipo", "Cuota", "Vence", "Valor",
                                                "Pagado", "Fecha pago", "Estado"], filas)


# --------------------------------------------------------------------------
# Registro individual de socios (casos que no están en la base)
# --------------------------------------------------------------------------
CAMPOS_FORM_SOCIO = ("celular", "telefono", "email", "direccion", "direccion_trabajo", "agencia")
CAMPOS_FORM_OP_TEXTO = ("producto", "garante", "cedula_garante", "numero_juicio", "juzgado", "estado_procesal")
CAMPOS_FORM_OP_DINERO = ("monto_original", "saldo_capital", "saldo_vencido", "saldo_total")


def _numero_provisional(cedula):
    n = Operacion.query.filter(Operacion.numero.like(f"PROV-{cedula}-%")).count() + 1
    return f"PROV-{cedula}-{n}"


def _datos_operacion_form(op, f):
    for campo in CAMPOS_FORM_OP_TEXTO:
        valor = limpiar_texto(f.get(campo))
        if valor:
            setattr(op, campo, valor)
    for campo in CAMPOS_FORM_OP_DINERO:
        if f.get(campo) not in (None, ""):
            setattr(op, campo, a_decimal(f.get(campo)))
    if f.get("dias_mora") not in (None, ""):
        op.dias_mora = a_entero(f.get("dias_mora"))
    if f.get("fecha_concesion"):
        op.fecha_concesion = a_fecha(f.get("fecha_concesion"))
    if not op.saldo_total and op.saldo_capital:
        op.saldo_total = op.saldo_capital


@bp.route("/socio/nuevo", methods=["GET", "POST"])
@login_required
def nuevo_socio():
    """Registra un socio y su caso a mano. Solo la cédula y los nombres son obligatorios."""
    f = request.form
    if request.method == "POST":
        cedula = limpiar_cedula(f.get("cedula"))
        nombre = (limpiar_texto(f.get("nombre")) or "").upper()
        try:
            if not cedula or not nombre:
                raise ValueError("La cédula y los nombres son obligatorios.")
            if not f.get("documento_extranjero") and not cedula_valida(cedula):
                raise ValueError(f"La cédula {cedula} no es válida. Revísela o marque «Pasaporte o documento extranjero».")
            existente = Socio.query.filter_by(cedula=cedula).first()
            if existente and not puede_ver_socio(current_user, existente):
                resp = {o.asignado_a.nombre for o in existente.operaciones if o.asignado_a and o.estado == "activa"}
                raise ValueError(f"El socio con cédula {cedula} ya está en el CRM"
                                 + (f", asignado a {', '.join(sorted(resp))}" if resp else "")
                                 + ". Pida al administrador o líder que le asigne el socio/cliente.")
            if existente:
                flash(f"El socio con cédula {cedula} ya existe. Se abrió su ficha.", "info")
                return redirect(url_for("main.ficha", socio_id=existente.id))
            numero = limpiar_texto(f.get("numero_operacion"))
            if numero and Operacion.query.filter_by(numero=numero).first():
                raise ValueError(f"La operación {numero} ya existe en el CRM con otro socio.")
            socio = Socio(cedula=cedula, nombre=nombre, origen="manual", fecha_actualizacion_datos=ahora())
            for campo in CAMPOS_FORM_SOCIO:
                setattr(socio, campo, limpiar_texto(f.get(campo)))
            db.session.add(socio)
            tipo = f.get("tipo_cartera") if f.get("tipo_cartera") in TIPOS_CARTERA else "extrajudicial"
            op = Operacion(numero=numero or _numero_provisional(cedula), provisional=not numero, socio=socio,
                           tipo_cartera=tipo, estado="activa", origen="manual", agencia=socio.agencia,
                           saldo_total=0, saldo_capital=None, saldo_vencido=None, monto_original=None, dias_mora=0)
            _datos_operacion_form(op, f)
            db.session.add(op)
            db.session.flush()
            # Responsable: el que lo registra (si maneja cartera) o el que elija la administración
            destino = f.get("responsable", type=int) if puede_reasignar(current_user) else None
            if not destino and current_user.recibe_cartera != "ninguna":
                destino = current_user.id
            if not destino:  # lo registró la administración sin elegir: reparto automático
                from .importer import Repartidor
                destino = Repartidor(tipo).elegir(op.agencia)
            if destino:
                asignar(op, destino, "Registro manual del socio", current_user, forma="registro")
            registrar_gestion(op, current_user, categoria="prejudicial", tipo=TIPO_ACTUALIZACION_DATOS,
                              resultado="Información nueva",
                              observacion="Socio registrado a mano"
                                          + (" con número de operación provisional" if not numero else "")
                                          + ". Cuando llegue en una carga del core se completarán los datos faltantes.")
            auditar("Registro manual", f"Socio {cedula} - {nombre}, operación {op.numero}")
            db.session.commit()
            flash("Socio registrado. Ya puede registrar la gestión o el acuerdo de pago.", "success")
            return redirect(url_for("main.ficha", socio_id=socio.id))
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
    return render_template("socios/nuevo.html", socio=None, op=None, f=f if request.method == "POST" else request.args,
                           usuarios=_usuarios_asignables() if puede_reasignar(current_user) else [])


@bp.route("/socio/<int:socio_id>/completar", methods=["GET", "POST"])
@login_required
def completar_socio(socio_id):
    """Completa los datos de un socio o caso registrado a mano (el acuerdo de pago no cambia)."""
    socio = db.get_or_404(Socio, socio_id)
    if not puede_ver_socio(current_user, socio):
        abort(403)
    ops = [o for o in socio.operaciones if o.origen == "manual" and puede_ver_operacion(current_user, o)]
    op = ops[0] if ops else None
    f = request.form
    if request.method == "POST":
        try:
            nombre = (limpiar_texto(f.get("nombre")) or "").upper()
            if not nombre:
                raise ValueError("Los nombres son obligatorios.")
            cambios = []
            if nombre != socio.nombre:
                cambios.append(f"Nombre: {socio.nombre} → {nombre}")
                socio.nombre = nombre
            for campo in CAMPOS_FORM_SOCIO:
                valor = limpiar_texto(f.get(campo))
                if valor and valor != getattr(socio, campo):
                    cambios.append(f"{campo.replace('_', ' ').capitalize()}: {getattr(socio, campo) or '(vacío)'} → {valor}")
                    setattr(socio, campo, valor)
            if op:
                numero = limpiar_texto(f.get("numero_operacion"))
                if numero and numero != op.numero:
                    if Operacion.query.filter_by(numero=numero).first():
                        raise ValueError(f"La operación {numero} ya existe en el CRM.")
                    cambios.append(f"Operación: {op.numero} → {numero}")
                    op.numero, op.provisional = numero, False
                _datos_operacion_form(op, f)
            socio.fecha_actualizacion_datos = ahora()
            if cambios and op:
                registrar_gestion(op, current_user, categoria="prejudicial", tipo=TIPO_ACTUALIZACION_DATOS,
                                  resultado="Información nueva", observacion="\n".join(cambios))
            db.session.commit()
            flash("Datos completados. El acuerdo de pago no cambió.", "success")
            return redirect(url_for("main.ficha", socio_id=socio.id))
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
    return render_template("socios/nuevo.html", socio=socio, op=op, f=f, usuarios=[])
