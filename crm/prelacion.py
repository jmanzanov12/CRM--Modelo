"""Mi lista de hoy: a quién gestionar primero, ponderado en porcentajes.

Orden de la lista (un socio = una fila):
  1. Fecha fija: audiencias, escritos, abandono del juicio, gastos por pagar y contactos agendados. No se pondera.
  2. Cada estado de la cartera (en resolución, temprana, vencida, castigada, preventiva), de mayor a menor prioridad.
     La prioridad suma cinco criterios; el porcentaje de cada uno depende del estado y lo cambia el administrador.
  3. Gestionados hoy por una persona (los avisos automáticos no cuentan).
  4. Fuera de la lista: socios que hoy no se deben gestionar (reclamos, alivios, acuerdos al día…), con el motivo.

La provisión se calcula con los días de mora y el capital (crm/riesgo.py). Los datos se leen en bloque: la lista de un
administrador puede recorrer decenas de miles de operaciones.
"""
import json
from collections import defaultdict
from datetime import datetime, time, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload, selectinload

from . import normas, riesgo
from .abandono import (cuando_txt, diario_desde, etapas_de_ejecucion, juicios_sin_impulso, plazos_por_avisar,
                       sin_sentencia, sumar_meses)
from .auth import operaciones_visibles
from .models import (Acuerdo, AcuerdoReclamo, AlivioFinanciero, Carga, CargaDetalle, Configuracion, ContactoSocio,
                     Documento, GastoJudicial, Gestion, HistorialAsignacion, Operacion, Pago, Plazo, Reclamo, db)
from .reclamos import acuerdo_condonado, anterior_al_reclamo, reclamos_abiertos
from .utils import dinero, fecha_txt, hoy

CRITERIOS = {"provision": "Provisión", "incumplimiento": "Incumplimientos", "mora": "Días de mora",
             "por_cumplir": "Por cumplirse", "sin_gestion": "Sin gestión"}
ORDEN_ESTADOS = ("resolucion", "vigente", "vencida", "castigada", "preventiva")
PORCENTAJES = {
    "resolucion": {"provision": 40, "incumplimiento": 30, "mora": 15, "por_cumplir": 5, "sin_gestion": 10},
    "vigente": {"provision": 30, "incumplimiento": 30, "mora": 20, "por_cumplir": 10, "sin_gestion": 10},
    "vencida": {"provision": 30, "incumplimiento": 40, "mora": 10, "por_cumplir": 5, "sin_gestion": 15},
    "castigada": {"provision": 30, "incumplimiento": 45, "mora": 10, "por_cumplir": 5, "sin_gestion": 10},
    "preventiva": {"provision": 30, "incumplimiento": 20, "mora": 0, "por_cumplir": 40, "sin_gestion": 10},
}
CLAVE_PORCENTAJES, CLAVE_PROVISION = "mi_lista_porcentajes", "tabla_provision"
DIAS_CERCA = 7  # una cuota, promesa o fin de alivio entra en la lista desde una semana antes
EFECTIVOS = ("Promesa de pago", "Contactado - sin compromiso", "Contactado - se niega a pagar", "Pagó / regularizó",
             "Acepta acuerdo de pago")


# --------------------------------------------------------------------------
# Porcentajes que edita el administrador
# --------------------------------------------------------------------------
def _json(clave):
    c = db.session.get(Configuracion, clave)
    try:
        dato = json.loads(c.valor) if c and c.valor else {}
    except ValueError:
        dato = {}
    return dato if isinstance(dato, dict) else {}


def porcentajes():
    guardado = _json(CLAVE_PORCENTAJES)
    return {e: {**v, **{k: x for k, x in (guardado.get(e) or {}).items() if k in v}} for e, v in PORCENTAJES.items()}


def tabla_provision():
    """La norma vigente con los cambios de la entidad. Si hay una norma publicada, la entidad solo puede provisionar más,
    nunca menos; lo guardado igual a la tabla inicial no es un cambio (antes se guardaba la tabla completa)."""
    norma = normas.vigente("provision")
    guardado = _json(CLAVE_PROVISION)
    propios = {k: v for k, v in guardado.items() if k in riesgo.TABLA_PROVISION}
    if not guardado.get("solo_cambios"):
        propios = {k: v for k, v in propios.items() if v != riesgo.TABLA_PROVISION[k]}
    if not norma:
        return {**riesgo.TABLA_PROVISION, **propios}
    tabla, minimo = {}, 0
    for c in riesgo.CALIFICACIONES:
        minimo = max(minimo, norma["valor"][c], propios.get(c, 0))
        tabla[c] = minimo
    return tabla


def _numero(texto, nombre):
    try:
        v = float(str(texto or "0").replace("%", "").replace(",", ".").strip())
    except ValueError:
        raise ValueError(f"«{nombre}»: escriba un número.")
    if not 0 <= v <= 100:
        raise ValueError(f"«{nombre}»: el porcentaje va de 0 a 100.")
    return int(v) if v == int(v) else v


def guardar(form):
    """Valida y guarda los porcentajes. Cada estado debe sumar 100 % y la provisión no puede bajar al empeorar."""
    nuevos = {}
    for e in ORDEN_ESTADOS:
        nombre = riesgo.NOMBRES_ESTADO[e]
        nuevos[e] = {k: _numero(form.get(f"{e}_{k}"), f"{nombre}: {n}") for k, n in CRITERIOS.items()}
        suma = sum(nuevos[e].values())
        if abs(suma - 100) > 0.001:
            raise ValueError(f"«{nombre}» suma {suma:g} %: debe sumar 100 %.")
    tabla = {c: _numero(form.get(f"provision_{c}"), f"Provisión {c}") for c in riesgo.CALIFICACIONES}
    if list(tabla.values()) != sorted(tabla.values()):
        raise ValueError("La provisión no puede bajar cuando la calificación empeora.")
    norma = normas.valor("provision", riesgo.TABLA_PROVISION)
    if normas.vigente("provision"):
        bajos = [c for c in riesgo.CALIFICACIONES if tabla[c] < norma[c]]
        if bajos:
            raise ValueError(f"La provisión de {', '.join(bajos)} no puede ser menor que la norma vigente.")
    cambios = {c: v for c, v in tabla.items() if v != norma[c]}  # solo lo propio: así un cambio de norma sí llega
    db.session.merge(Configuracion(clave=CLAVE_PORCENTAJES, valor=json.dumps(nuevos)))
    db.session.merge(Configuracion(clave=CLAVE_PROVISION, valor=json.dumps({**cambios, "solo_cambios": True})))
    return nuevos, tabla


# --------------------------------------------------------------------------
# Lectura en bloque
# --------------------------------------------------------------------------
def _persona():
    """Gestiones hechas por una persona (no los avisos automáticos ni los cambios de datos)."""
    return ~Gestion.automatica, Gestion.tipo != "Actualización de datos"


def _agrupar(filas, clave):
    d = defaultdict(list)
    for f in filas:
        d[clave(f)].append(f)
    return d


class _Datos:
    """Todo lo que necesita la ponderación, leído una sola vez para las operaciones visibles del usuario."""

    def __init__(self, usuario, responsable_id=None):
        self.hoy = h = hoy()
        cerca = h + timedelta(days=DIAS_CERCA)
        visibles = operaciones_visibles(usuario, Operacion.query).filter(Operacion.estado == "activa")
        if responsable_id:
            visibles = visibles.filter(or_(Operacion.asignado_a_id == responsable_id,
                                           Operacion.corresponsable_id == responsable_id))
        self.visibles = visibles
        self.total = visibles.count()
        con_reclamo = select(Reclamo.socio_id).where(Reclamo.cerrado.isnot(True))
        q = visibles.filter(or_(
            Operacion.dias_mora > 0, func.coalesce(Operacion.estado_cartera, "") != "",
            Operacion.tipo_cartera == "judicial",
            Operacion.fecha_proximo_pago.between(h, cerca), Operacion.gracia_primera_cuota.between(h, cerca),
            Operacion.id.in_(select(Acuerdo.operacion_id).where(Acuerdo.estado != "anulado",
                                                                Acuerdo.operacion_id.isnot(None))),
            Operacion.id.in_(select(Gestion.operacion_id).where(
                or_(Gestion.fecha_promesa.isnot(None), Gestion.fecha_proxima_accion <= h),
                Gestion.operacion_id.isnot(None))),
            Operacion.id.in_(select(Plazo.operacion_id).where(Plazo.cumplido.is_(False))),
            Operacion.id.in_(select(AlivioFinanciero.operacion_id).where(AlivioFinanciero.anulado.isnot(True),
                                                                         AlivioFinanciero.fecha_fin >= h)),
            Operacion.socio_id.in_(con_reclamo)))
        self.ops = q.options(joinedload(Operacion.socio), joinedload(Operacion.asignado_a)).order_by(Operacion.id).all()
        ids = q.with_entities(Operacion.id).order_by(None).scalar_subquery()
        socios = q.with_entities(Operacion.socio_id).order_by(None).scalar_subquery()

        # Última gestión de una persona: por socio (para «sin gestión» y «gestionado hoy»)
        self.ultima = dict(db.session.query(Gestion.socio_id, func.max(Gestion.fecha)).filter(
            Gestion.socio_id.in_(socios), *_persona()).group_by(Gestion.socio_id).all())
        self.avance = dict(db.session.query(Gestion.operacion_id, func.max(Gestion.fecha)).filter(
            Gestion.operacion_id.in_(ids), Gestion.categoria == "judicial",
            or_(Gestion.impulso.is_(None), Gestion.impulso.is_(True))).group_by(Gestion.operacion_id).all())
        self.agendadas = _agrupar(Gestion.query.filter(
            Gestion.operacion_id.in_(ids), Gestion.fecha_proxima_accion <= h, *_persona()).all(),
            lambda g: g.operacion_id)
        self.promesas = _agrupar(Gestion.query.filter(
            Gestion.operacion_id.in_(ids), Gestion.fecha_promesa.isnot(None), *_persona())
            .order_by(Gestion.fecha, Gestion.id).all(), lambda g: g.operacion_id)
        con_promesa = select(Gestion.operacion_id).where(Gestion.fecha_promesa.isnot(None),
                                                         Gestion.operacion_id.in_(ids))
        self.pagos = _agrupar(db.session.query(Pago.operacion_id, Pago.fecha, Pago.monto).filter(
            Pago.operacion_id.in_(con_promesa)).all(), lambda p: p[0])
        self.bajas = _agrupar(db.session.query(
            CargaDetalle.operacion_id, Carga.fecha, CargaDetalle.saldo_anterior - CargaDetalle.saldo_total)
            .join(Carga, Carga.id == CargaDetalle.carga_id).filter(
            CargaDetalle.operacion_id.in_(con_promesa), CargaDetalle.saldo_anterior > CargaDetalle.saldo_total).all(),
            lambda b: b[0])
        self.acuerdos = {a.operacion_id: a for a in Acuerdo.query.filter(
            Acuerdo.operacion_id.in_(ids), Acuerdo.estado != "anulado").options(selectinload(Acuerdo.cuotas))
            .order_by(Acuerdo.id)}  # queda el último de cada operación
        self.alivios = {a.operacion_id: a for a in AlivioFinanciero.query.filter(
            AlivioFinanciero.operacion_id.in_(ids), AlivioFinanciero.anulado.isnot(True),
            AlivioFinanciero.fecha_inicio <= h, AlivioFinanciero.fecha_fin >= h).order_by(AlivioFinanciero.id)}
        self.con_sustento = {x for (x,) in db.session.query(Documento.alivio_id).filter(
            Documento.alivio_id.in_([a.id for a in self.alivios.values()]))} if self.alivios else set()
        ids_socios = {sid for (sid,) in q.with_entities(Operacion.socio_id)
                      .filter(Operacion.socio_id.in_(con_reclamo)).distinct()}
        self.reclamos = reclamos_abiertos(ids_socios)
        self.condonados = _agrupar([r for r in (Reclamo.query.filter(
            Reclamo.socio_id.in_(ids_socios), Reclamo.cerrado.isnot(True)).all() if ids_socios else [])
            if r.condonacion_por_aplicar], lambda r: r.socio_id)
        ids_reclamos = [r.id for lista in self.reclamos.values() for r in lista]
        self.acuerdos_reclamo = {a.reclamo_id: a for a in AcuerdoReclamo.query.filter(
            AcuerdoReclamo.reclamo_id.in_(ids_reclamos), AcuerdoReclamo.estado != "anulado")
            .options(selectinload(AcuerdoReclamo.cuotas)).order_by(AcuerdoReclamo.id)} if ids_reclamos else {}
        fallecidos = dict(db.session.query(Gestion.socio_id, func.max(Gestion.fecha)).filter(
            Gestion.socio_id.in_(socios), Gestion.resultado == "Socio fallecido").group_by(Gestion.socio_id).all())
        vivos = dict(db.session.query(Gestion.socio_id, func.max(Gestion.fecha)).filter(
            Gestion.socio_id.in_(list(fallecidos)), Gestion.resultado.in_(EFECTIVOS), *_persona())
            .group_by(Gestion.socio_id).all()) if fallecidos else {}
        self.fallecidos = {s for s, f in fallecidos.items() if not vivos.get(s) or vivos[s] <= f}
        sin_dato = [o.socio_id for o in self.ops if not (o.socio.celular or o.socio.telefono or o.socio.email)]
        tienen = {s for (s,) in db.session.query(ContactoSocio.socio_id).filter(
            ContactoSocio.activo.is_(True), ContactoSocio.tipo.in_(("celular", "telefono", "correo")),
            ContactoSocio.socio_id.in_(socios)).distinct()} if sin_dato else set()
        self.sin_contacto = set(sin_dato) - tienen
        self.reasignadas = dict(db.session.query(HistorialAsignacion.operacion_id, func.max(HistorialAsignacion.fecha))
                                .filter(HistorialAsignacion.operacion_id.in_(ids), HistorialAsignacion.anterior_id.isnot(None),
                                        HistorialAsignacion.nuevo_id.isnot(None),
                                        HistorialAsignacion.fecha >= datetime.combine(h - timedelta(days=3), time.min))
                                .group_by(HistorialAsignacion.operacion_id).all())
        self.ejecucion = etapas_de_ejecucion()
        self.fijas = self._fechas_fijas(ids, visibles)

    def _fechas_fijas(self, ids, visibles):
        """{operacion_id: [(fecha, motivo, qué hacer, judicial)]}"""
        h, fijas = self.hoy, defaultdict(list)
        for p in plazos_por_avisar(h, Plazo.query.filter(Plazo.operacion_id.in_(ids))):
            paso = p.vence.date() < h
            hacer = "Indicar si se cumplió o justificar" if paso else (
                "Preparar y asistir" if p.tipo == "audiencia" else "Ingresar el escrito" if p.tipo == "escrito"
                else "Atender antes de que venza")
            hora = f", {p.vence:%H:%M}" if not paso and p.tipo == "audiencia" else ""
            titulo = p.descripcion if p.descripcion.lower().startswith("audiencia") else p.titulo
            fijas[p.operacion_id].append((p.vence.date(), f"{titulo}. {cuando_txt(p, h)}{hora}", hacer, True))
        for op, ultimo, _meses, limite in juicios_sin_impulso(visibles, h, diario_desde()):
            faltan = (limite - h).days
            texto = f"Riesgo de abandono: faltan {faltan} días ({fecha_txt(limite)})" if faltan > 0 \
                else f"Plazo de abandono cumplido el {fecha_txt(limite)}"
            fijas[op.id].append((limite if faltan > 0 else h, f"{texto}. Último avance: {fecha_txt(ultimo)}",
                                 "Impulsar el juicio", True))
        for g in GastoJudicial.query.filter(GastoJudicial.operacion_id.in_(ids), GastoJudicial.pagado.is_(False),
                                            GastoJudicial.fecha_limite <= h + timedelta(days=3)):
            fijas[g.operacion_id].append((g.fecha_limite, f"Gasto judicial por pagar: {g.concepto}, "
                                          f"{dinero(g.valor)}, hasta el {fecha_txt(g.fecha_limite)}",
                                          "Pagar o pedir el pago (nunca se cobra al socio)", True))
        for op_id, lista in self.agendadas.items():
            g = max(lista, key=lambda x: (x.fecha, x.id))
            if g.fecha < self.ultima.get(g.socio_id, g.fecha):
                continue  # después de agendarla ya hubo otra gestión
            atraso = (h - g.fecha_proxima_accion).days
            cuando = "hoy" if not atraso else f"desde el {fecha_txt(g.fecha_proxima_accion)}"
            fijas[op_id].append((g.fecha_proxima_accion, f"Agendado para {cuando}: {g.proxima_accion or 'contactar'}"
                                 if not atraso else f"Agendado y pendiente {cuando}: {g.proxima_accion or 'contactar'}",
                                 "Hacer lo agendado a la hora acordada", False))
        for lista in fijas.values():
            lista.sort(key=lambda x: x[0])
        return fijas


# --------------------------------------------------------------------------
# Grados de cada criterio (0 a 100)
# --------------------------------------------------------------------------
def _grado_cercania(dias):
    return 100 if dias <= 1 else 60 if dias <= 3 else 20 if dias <= DIAS_CERCA else 0


def _en_dias(dias):
    return "hoy" if dias <= 0 else "mañana" if dias == 1 else f"en {dias} días"


def _cuotas(n):
    return "1 cuota vencida" if n == 1 else f"{n} cuotas vencidas"


def _pagado(datos, op_id, desde, hasta=None):
    """Lo pagado en un periodo: los pagos registrados o la baja del saldo en las cargas, lo que sea mayor."""
    pagos = sum(m or 0 for _, f, m in datos.pagos.get(op_id, ()) if f and f >= desde.date()
                and (hasta is None or f < hasta.date()))
    bajas = sum(m or 0 for _, f, m in datos.bajas.get(op_id, ()) if f and f > desde and (hasta is None or f <= hasta))
    return max(pagos, bajas)


def _promesas(datos, op, desde):
    """(grado, texto, qué hacer, próxima promesa pendiente) de las promesas de pago posteriores a `desde`."""
    lista = [g for g in datos.promesas.get(op.id, ()) if desde is None or g.fecha.date() > desde]
    pendiente, rotas, parcial = None, 0, None
    for i in range(len(lista) - 1, -1, -1):
        g, sig = lista[i], lista[i + 1] if i + 1 < len(lista) else None
        if sig is not None and sig.fecha.date() <= g.fecha_promesa:
            continue  # la cambió por otra antes de que venciera
        pagado = _pagado(datos, op.id, g.fecha, sig.fecha if sig else None)
        monto = g.monto_promesa or 0
        cumplida = pagado >= monto if monto else pagado > 0
        if g.fecha_promesa >= datos.hoy:
            if not cumplida:
                pendiente = g
            continue
        if cumplida:
            break
        if pagado > 0 and not rotas:
            parcial = (g, pagado)
            break
        rotas += 1
        if rotas == 1:
            ultima = g
    if rotas:
        valor = f" de {dinero(ultima.monto_promesa)}" if ultima.monto_promesa else ""
        if rotas == 1:
            return 40, f"Promesa incumplida{valor} ({fecha_txt(ultima.fecha_promesa)})", "Reclamar la promesa", pendiente
        return 60, f"{rotas} promesas incumplidas; la última{valor} ({fecha_txt(ultima.fecha_promesa)})", \
            "Pasar a un acuerdo firmado", pendiente
    if parcial:
        g, pagado = parcial
        falta = dinero(g.monto_promesa - pagado)
        return 20, f"Prometió {dinero(g.monto_promesa)} y pagó {dinero(pagado)}", f"Pedir los {falta} restantes", pendiente
    return 0, None, None, pendiente


def _mora(datos, op, estado):
    """(grado, texto) de los días de mora: cuánto falta para que el crédito cambie a un nivel peor."""
    if estado in ("vigente", "resolucion"):
        cambio = riesgo.dias_para_cambiar(op)
        if not cambio or cambio[0] > 15:
            return 0, None
        d, destino = cambio
        return (100 if d <= 3 else 60 if d <= 7 else 20), f"{_en_dias(d).capitalize()} pasa a {destino}"
    if estado in ("vencida", "castigada") and op.fecha_vencimiento and not op.numero_juicio:
        limite = sumar_meses(op.fecha_vencimiento, 60)
        if limite >= datos.hoy:
            for meses, grado in ((6, 100), (12, 60)):
                if limite <= sumar_meses(datos.hoy, meses):
                    return grado, f"Cumple 5 años del vencimiento el {fecha_txt(limite)}: revisar la vía judicial"
    return 0, None


def _sin_gestion(datos, op):
    ultima, texto = datos.ultima.get(op.socio_id), "sin gestión"
    if op.tipo_cartera == "judicial" and op.numero_juicio:
        avance = datos.avance.get(op.id)
        ultima = avance or (datetime.combine(op.fecha_estado_procesal, time.min) if op.fecha_estado_procesal else ultima)
        texto = "sin avance procesal"
    if not ultima:
        return 100, "Nunca gestionado"
    dias = (datos.hoy - ultima.date()).days
    grado = 100 if dias >= 30 else 60 if dias >= 15 else 20 if dias >= 7 else 0
    return grado, f"{dias} días {texto}" if grado else None


# --------------------------------------------------------------------------
# Evaluación de una operación
# --------------------------------------------------------------------------
def _fuera(op, motivo, hacer, leer=False, no_contactar=False):
    return {"op": op, "fuera": True, "motivo": motivo, "hacer": hacer, "leer": leer, "no_contactar": no_contactar}


def _evaluar(datos, op):
    """Dónde va la operación: {'fuera': True, …}, {'fuera': False, grados…} o None si está al día y sin nada cerca."""
    h = datos.hoy
    if op.socio_id in datos.fallecidos:
        return _fuera(op, "Socio fallecido", "No contactar; revisar seguro y herederos con el administrador",
                      True, True)
    reclamos = [r for r in datos.reclamos.get(op.socio_id, ()) if r.afecta(op.id)]
    reclamo = reclamos[0] if reclamos else None
    regla = reclamo.regla_efectiva if reclamo else None
    if regla == "suspendida":
        return _fuera(op, f"Reclamo ({reclamo.causa_nombre}): cobranza suspendida", "No llamar, escribir ni visitar",
                      True, True)
    if regla == "no_recomendado":
        return _fuera(op, f"Reclamo {reclamo.estado_nombre.lower()} ({reclamo.causa_nombre})",
                      "No se recomienda gestionar", True)
    if any(r.afecta(op.id) and anterior_al_reclamo(op, r) for r in datos.condonados.get(op.socio_id, ())):
        return _fuera(op, "Cumplió el acuerdo del reclamo, con condonación",
                      "No cobrar lo condonado; pedir que se aplique en el sistema", True)

    estado = riesgo.estado_de_operacion(op)
    mora = op.dias_mora or 0
    motivos, haceres, avisos, fechas = [], [], [], []
    grado = {"incumplimiento": 0}
    pactado = False  # se cobra por lo pactado (acuerdo al día, reclamo, alivio): los días de mora no cuentan

    if regla == "segun_establecido":
        pactado = True
        a = datos.acuerdos_reclamo.get(reclamo.id)
        nombre = a.tipo_nombre if a else "Lo establecido"
        vencidas = a.cuotas_vencidas if a else []
        if vencidas or (a and a.estado == "incumplido"):
            grado["incumplimiento"] = 100 if len(vencidas) != 1 or a.estado == "incumplido" else 80
            debe = sum(c.pendiente for c in vencidas)
            motivos.append(f"{nombre} del reclamo con " + (f"{_cuotas(len(vencidas))}: {dinero(debe)}" if vencidas
                                                            else "incumplimiento registrado"))
            haceres.append("Cobrar solo la cuota pactada, no el saldo del sistema")
        else:
            prox = a.proxima_cuota if a else None
            if not prox or (prox.fecha - h).days > DIAS_CERCA:
                cuando = f"; próxima cuota el {fecha_txt(prox.fecha)}" if prox else ""
                plazo = f"; cumplir hasta el {fecha_txt(reclamo.plazo_cumplimiento)}" \
                    if reclamo.plazo_cumplimiento and not reclamo.fecha_cumplimiento else ""
                return _fuera(op, f"Reclamo ({reclamo.causa_nombre}): {nombre.lower()}, al día{cuando}{plazo}"
                              if a else f"Reclamo ({reclamo.causa_nombre}): solo según lo establecido{plazo}",
                              "Nada que cobrar hoy" if prox else "Leer y respetar lo establecido", True)
            fechas.append((prox.fecha, f"Cuota pactada en el reclamo: {dinero(prox.pendiente)}",
                           "Recordar solo la cuota pactada"))
    else:
        if regla:
            avisos.append(f"Reclamo en trámite ({reclamo.causa_nombre}): leer lo establecido antes de gestionar")
            haceres.append("Leer el aviso del reclamo y gestionar")
        acuerdo, desde = datos.acuerdos.get(op.id), None
        if acuerdo:
            desde = acuerdo.fecha
            vencidas, prox = acuerdo.cuotas_vencidas, acuerdo.proxima_cuota
            verbal = acuerdo.formalidad_efectiva == "verbal"
            nombre = "Compromiso verbal" if verbal else acuerdo.tipo_nombre
            if acuerdo.estado == "cumplido":
                if acuerdo_condonado(acuerdo):
                    return _fuera(op, f"{nombre} cumplida, con condonación" if acuerdo.tipo == "acta" else
                                  f"{nombre} cumplido, con condonación",
                                  "No cobrar lo condonado; pedir que se aplique en el sistema", True)
                if acuerdo.tipo == "acta":
                    return _fuera(op, "Acta transaccional cumplida", "Pedir que se cierre la operación")
            elif vencidas or (acuerdo.estado == "incumplido" and prox):
                grado["incumplimiento"] = 40 if verbal else 80 if len(vencidas) == 1 and acuerdo.estado == "vigente" else 100
                debe = sum(c.pendiente for c in vencidas)
                motivos.append(f"{nombre} con {_cuotas(len(vencidas))}: {dinero(debe)}" if vencidas
                               else f"{nombre} marcado como incumplido")
                haceres.append("Formalizar por escrito" if verbal else "Exigir la cuota" if len(vencidas) == 1
                               and acuerdo.estado == "vigente" else "Exigir el acuerdo o renegociar")
            elif prox and acuerdo.estado == "vigente":
                if (prox.fecha_vencimiento - h).days > DIAS_CERCA:
                    return _fuera(op, f"{nombre} al día; próxima cuota el {fecha_txt(prox.fecha_vencimiento)}",
                                  "Nada que cobrar hoy") if mora else None
                pactado = True
                fechas.append((prox.fecha_vencimiento, f"Cuota del acuerdo: {dinero(prox.pendiente)}", "Recordar la cuota"))
        g, texto, hacer, pendiente = _promesas(datos, op, desde)
        if g:
            grado["incumplimiento"] = max(grado["incumplimiento"], g)
            motivos.append(texto)
            haceres.append(hacer)
        if pendiente:
            valor = f" de {dinero(pendiente.monto_promesa)}" if pendiente.monto_promesa else ""
            fechas.append((pendiente.fecha_promesa, f"Promesa de pago{valor}", "Recordar la promesa"))

    alivio = datos.alivios.get(op.id)
    if alivio and not regla == "segun_establecido":
        pactado = True
        prox = alivio.fecha_proximo_pago or alivio.fecha_fin
        sustento = alivio.id in datos.con_sustento
        if not h <= prox <= h + timedelta(days=DIAS_CERCA):
            return _fuera(op, f"{alivio.tipo_corto} vigente hasta el {fecha_txt(alivio.fecha_fin)}"
                          + ("" if sustento else ", sin documento de sustento"),
                          "Sin cobranza de mora" if sustento else "Conseguir el sustento; sin cobranza de mora")
        fechas.append((prox, f"Termina el alivio; próxima cuota {dinero(alivio.valor_proxima_cuota or op.valor_cuota or 0)}",
                       "Recordar la próxima cuota"))
        if not sustento:
            avisos.append("Alivio sin documento de sustento")
    if not mora and not pactado:
        if op.gracia_primera_cuota and op.gracia_primera_cuota >= h:
            fechas.append((op.gracia_primera_cuota, f"Termina la gracia: primera cuota {dinero(op.valor_cuota or 0)}",
                           "Recordar fecha y valor"))
        elif op.fecha_proximo_pago and op.fecha_proximo_pago >= h:
            fechas.append((op.fecha_proximo_pago, f"Cuota {dinero(op.valor_cuota or 0)}", "Recordar fecha y valor"))

    fechas = sorted((f for f in fechas if (f[0] - h).days <= DIAS_CERCA), key=lambda f: f[0])
    grado["por_cumplir"] = _grado_cercania((fechas[0][0] - h).days) if fechas else 0
    if fechas:
        f, texto, hacer = fechas[0]
        motivos.append(f"{texto}, {_en_dias((f - h).days)}")
        haceres.append(hacer)
    if estado == "preventiva" and not grado["incumplimiento"] and not fechas:
        return None  # al día y sin cuota próxima: no hay nada que hacer hoy

    grado["mora"], texto = (0, None) if pactado else _mora(datos, op, estado)
    if texto:
        motivos.append(texto)
        haceres.append("Cobrar antes del cambio" if estado in ("vigente", "resolucion") else "Evaluar la demanda")
    grado["sin_gestion"], texto = _sin_gestion(datos, op)
    if texto:
        motivos.append(texto)
        haceres.append("Impulsar el juicio" if "procesal" in texto else "Contactar al socio")
    if mora:
        motivos.append(f"{mora} días de mora")
    if op.socio_id in datos.sin_contacto:
        avisos.append("Sin teléfono ni correo")
        haceres.insert(0, "Actualizar datos o visitar")
    if op.origen_operacion in ("refinanciamiento", "reestructuracion") and fechas:
        avisos.append("Refinanciada o reestructurada: pagar tres cuotas seguidas mejora la calificación")
    if op.id in datos.reasignadas:
        avisos.append(f"Reasignado el {fecha_txt(datos.reasignadas[op.id].date())}: revisar el historial antes de contactar")
    if not haceres:
        haceres.append("Proponer un acuerdo de pago" if not op.numero_juicio else "Impulsar el juicio"
                       if sin_sentencia(op, (), datos.ejecucion) else "Revisar los bienes y la ejecución")
    return {"op": op, "fuera": False, "estado": estado, "grado": grado, "motivo": "; ".join(motivos),
            "hacer": haceres[0], "avisos": avisos}


def _provision(filas, tabla):
    """Provisión de hoy y si no paga, y su grado por tercios dentro de la cartera del mismo responsable y estado."""
    grupos = defaultdict(list)
    for f in filas:
        op, f["calif"] = f["op"], riesgo.de_operacion(f["op"])
        f["calif_prox"] = riesgo.siguiente(f["calif"])
        if f["estado"] == "castigada":  # ya está provisionada al 100 %: cuenta el valor por recuperar
            f["prov_hoy"] = f["prov_prox"] = None
            f["juego"] = float(op.saldo_total or op.saldo_capital or 0)
        else:
            f["prov_hoy"] = riesgo.provision(op, f["calif"], tabla)
            f["prov_prox"] = riesgo.provision(op, f["calif_prox"], tabla)
            f["juego"] = max(f["prov_prox"] - riesgo.provision(op, "A1", tabla), 0)
        f["grado"]["provision"] = 0
        if f["juego"] > 0:
            grupos[(op.asignado_a_id, f["estado"])].append(f)
    for grupo in grupos.values():
        grupo.sort(key=lambda f: -f["juego"])
        n, anterior = len(grupo), None
        for i, f in enumerate(grupo):
            if anterior is not None and f["juego"] == anterior["juego"]:
                f["grado"]["provision"] = anterior["grado"]["provision"]
            else:
                f["grado"]["provision"] = 100 if i * 3 < n else 60 if i * 3 < 2 * n else 20
            anterior = f


def lista(usuario, responsable_id=None):
    """La lista de hoy del usuario: {'fija', 'estados': [(estado, filas)], 'hechos', 'fuera', 'al_dia'}."""
    datos, pct = _Datos(usuario, responsable_id), porcentajes()
    evaluadas = [(op, _evaluar(datos, op)) for op in datos.ops]
    ponderadas = [e for _, e in evaluadas if e and not e["fuera"]]
    _provision(ponderadas, tabla_provision())
    for e in ponderadas:
        e["partes"] = {k: round(pct[e["estado"]][k] * e["grado"][k] / 100, 1) for k in CRITERIOS}
        e["total"] = round(sum(e["partes"].values()), 1)

    por_socio = defaultdict(list)
    for op, e in evaluadas:
        por_socio[op.socio_id].append((op, e))
    fija, hechos, fuera, estados = [], [], [], {e: [] for e in ORDEN_ESTADOS}
    al_dia = datos.total - len(datos.ops)
    inicio = datetime.combine(datos.hoy, time.min)
    for socio_id, lista_ops in por_socio.items():
        hecho = bool(datos.ultima.get(socio_id) and datos.ultima[socio_id] >= inicio)
        fechas = sorted((f + (op,) for op, _ in lista_ops for f in datos.fijas.get(op.id, ())), key=lambda f: f[0])
        buenas = sorted((e for _, e in lista_ops if e and not e["fuera"]), key=lambda e: -e["total"])
        malas = [e for _, e in lista_ops if e and e["fuera"]]
        al_dia += sum(1 for _, e in lista_ops if e is None)
        principal = buenas[0] if buenas else malas[0] if malas else None
        if not fechas and not principal:
            continue
        op = fechas[0][4] if fechas else principal["op"]
        fila = {"socio": op.socio, "op": op, "hecho": hecho, "avisos": [], "partes": None, "total": None,
                "estado": riesgo.estado_de_operacion(op), "fechas": fechas}
        if principal:
            fila.update({k: v for k, v in principal.items() if k not in ("op", "fuera")})
            fila["op_ponderada"] = principal["op"]
            fila["avisos"] = list(principal.get("avisos", ()))
        for e in buenas[1:]:
            fila["avisos"].append(f"También la operación {e['op'].numero}: {e['motivo']}")
        for e in malas if buenas else malas[1:]:
            fila["avisos"].append(f"Operación {e['op'].numero}: {e['motivo']}. {e['hacer']}")
        if fechas:
            fila["ponderacion_txt"] = f"{riesgo.NOMBRES_ESTADO[fila['estado']]}, {fila['total']:g} %" if buenas else None
            if principal:
                fila["avisos"].insert(0, principal["motivo"] + ("" if buenas else f". {principal['hacer']}"))
            fila["motivo"], fila["hacer"] = "; ".join(f[1] for f in fechas), fechas[0][2]
            if any(e.get("no_contactar") for e in malas):
                fila["hacer"] += "; no contactar al socio" if fechas[0][3] else ". Antes, leer el aviso del reclamo"
            if any(f[3] for f in fechas) or not hecho:
                fija.append({**fila, "bloque": "fija"})
                continue
        if not buenas:
            fuera.append({**fila, "bloque": "fuera"})
        elif hecho:
            hechos.append({**fila, "bloque": "hechos"})
        else:
            estados[fila["estado"]].append({**fila, "bloque": fila["estado"]})
    fija.sort(key=lambda f: (f["hecho"], f["fechas"][0][0], f["socio"].nombre))
    for filas in (*estados.values(), hechos):
        filas.sort(key=lambda f: (-f["total"], -f["juego"], f["socio"].nombre))
    fuera.sort(key=lambda f: (not f.get("leer"), f["socio"].nombre))
    return {"fija": fija, "estados": [(e, estados[e]) for e in ORDEN_ESTADOS], "hechos": hechos, "fuera": fuera,
            "al_dia": al_dia, "porcentajes": pct}


def por_gestionar(resultado):
    """Las filas en el orden en que se trabajan: fecha fija y luego cada estado, sin lo ya gestionado hoy."""
    return [f for f in resultado["fija"] if not f["hecho"]] + [f for _, filas in resultado["estados"] for f in filas]
