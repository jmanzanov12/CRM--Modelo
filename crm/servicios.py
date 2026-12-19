"""Reglas de negocio reutilizables (las usan las pantallas y la API)."""
from datetime import timedelta
from decimal import Decimal

from .models import Acuerdo, CuotaAcuerdo, Gestion, Pago, db
from .utils import a_decimal, ahora, auditar, hoy

TIPO_ACTUALIZACION_DATOS = "Actualización de datos"
# Resultados que cuentan como contacto efectivo con el socio (indicador de contactabilidad).
PALABRAS_CONTACTO = ("Promesa", "Contactado", "Pagó", "Acepta")


def registrar_gestion(operacion, usuario, **datos):
    """Guarda una gestión y actualiza la operación (última gestión y estado procesal)."""
    from .cumplimiento import medio_de

    gestion = Gestion(operacion_id=operacion.id, socio_id=operacion.socio_id, usuario_id=usuario.id, **datos)
    gestion.fecha = gestion.fecha or ahora()
    if gestion.categoria != "judicial" and not gestion.medio:
        gestion.medio = medio_de(gestion.tipo)
    db.session.add(gestion)
    operacion.ultima_gestion = gestion.fecha
    if gestion.categoria == "judicial" and gestion.estado_procesal:
        operacion.estado_procesal = gestion.estado_procesal
        operacion.fecha_estado_procesal = gestion.fecha.date()
    return gestion


def normalizar_plan(plan):
    """Valida un plan de pagos [(fecha, valor, descripción), ...] y lo ordena por fecha."""
    limpio = []
    for i, item in enumerate(plan, start=1):
        fecha, valor = item[0], a_decimal(item[1])
        descripcion = (item[2] if len(item) > 2 else None) or "Cuota"
        if fecha is None and (valor is None or valor == 0):
            continue  # fila vacía
        if fecha is None:
            raise ValueError(f"Falta la fecha en la fila {i} del plan de pagos.")
        if valor is None or valor <= 0:
            raise ValueError(f"El valor de la fila {i} del plan de pagos debe ser mayor que cero.")
        limpio.append((fecha, valor, descripcion.strip()[:80]))
    if not limpio:
        raise ValueError("El plan de pagos no tiene cuotas.")
    if len(limpio) > 500:
        raise ValueError("El plan de pagos no puede tener más de 500 cuotas.")
    return sorted(limpio, key=lambda x: x[0])


def _numerar(acuerdo):
    n = 0  # solo las cuotas normales se numeran; entradas y abonos extraordinarios quedan con 0
    for c in sorted(acuerdo.cuotas, key=lambda c: (c.fecha_vencimiento, c.id or 0)):
        if c.descripcion in ("Entrada", "Abono extraordinario") or (c.descripcion is None and c.numero == 0):
            c.numero = 0
        else:
            n += 1
            c.numero = n
    acuerdo.cuotas.sort(key=lambda c: (c.fecha_vencimiento, c.numero))


def crear_acuerdo(operacion, usuario, tipo, monto_total, cuota_inicial, numero_cuotas, frecuencia_dias,
                  fecha, fecha_primera_cuota, observacion="", plan=None, deuda_original=None,
                  valor_condonado=None, motivo_condonacion=None, formalidad=None):
    """Crea un acuerdo o acta. Con `plan` (lista de (fecha, valor, descripción)) las cuotas son libres:
    pueden tener distinto valor y fechas, incluidos abonos extraordinarios."""
    if plan:
        plan = normalizar_plan(plan)
        monto_total = sum(v for _, v, _ in plan)
        cuota_inicial = sum((v for _, v, d in plan if d == "Entrada"), Decimal("0"))
        numero_cuotas = sum(1 for _, _, d in plan if d != "Entrada")
        fecha_primera_cuota = next((f for f, _, d in plan if d != "Entrada"), plan[0][0])
        frecuencia_dias = frecuencia_dias or 30
    monto_total = a_decimal(monto_total)
    cuota_inicial = a_decimal(cuota_inicial) or Decimal("0")
    numero_cuotas = int(numero_cuotas or 0)
    frecuencia_dias = int(frecuencia_dias or 30)
    if not monto_total or monto_total <= 0:
        raise ValueError("El monto total debe ser mayor que cero.")
    if cuota_inicial < 0 or cuota_inicial > monto_total:
        raise ValueError("La cuota inicial no puede ser negativa ni mayor que el total.")
    if numero_cuotas < 0 or numero_cuotas > 360:
        raise ValueError("El número de cuotas debe estar entre 0 y 360.")
    if not plan and numero_cuotas == 0 and cuota_inicial != monto_total:
        raise ValueError("Sin cuotas, la cuota inicial debe ser igual al total (pago único).")
    fecha = fecha or hoy()
    fecha_primera_cuota = fecha_primera_cuota or (fecha + timedelta(days=frecuencia_dias))

    # Un acuerdo vigente anterior de la misma operación queda reemplazado.
    for previo in Acuerdo.query.filter_by(operacion_id=operacion.id, estado="vigente"):
        previo.estado = "anulado"
        previo.observacion = ((previo.observacion or "") + f"\nReemplazado por un nuevo acuerdo el {fecha:%d/%m/%Y}.").strip()

    acuerdo = Acuerdo(
        tipo=tipo, operacion_id=operacion.id, socio_id=operacion.socio_id, usuario_id=usuario.id, fecha=fecha,
        monto_total=monto_total, cuota_inicial=cuota_inicial, numero_cuotas=numero_cuotas,
        frecuencia_dias=frecuencia_dias, fecha_primera_cuota=fecha_primera_cuota, observacion=observacion,
        formalidad="formal" if tipo == "acta" else (formalidad if formalidad in ("formal", "verbal") else "formal"),
    )
    # Deuda reconocida y condonación: si no se indica la deuda, se toma el saldo actual de la operación.
    deuda = a_decimal(deuda_original)
    if deuda is None:
        deuda = a_decimal(operacion.saldo_total) or None
    condonado = a_decimal(valor_condonado)
    if condonado is None and deuda is not None:
        condonado = max(deuda - monto_total, Decimal("0"))
    if condonado is not None and condonado < 0:
        raise ValueError("El valor condonado no puede ser negativo.")
    acuerdo.deuda_original, acuerdo.valor_condonado = deuda, condonado or None
    acuerdo.motivo_condonacion = (motivo_condonacion or "").strip()[:300] or None
    if plan:
        for f, v, d in plan:
            acuerdo.cuotas.append(CuotaAcuerdo(fecha_vencimiento=f, monto=v, descripcion=d))
        _numerar(acuerdo)
    elif cuota_inicial > 0:
        acuerdo.cuotas.append(CuotaAcuerdo(numero=0, fecha_vencimiento=fecha, monto=cuota_inicial,
                                           descripcion="Entrada"))
    if numero_cuotas and not plan:
        resto = monto_total - cuota_inicial
        valor = (resto / numero_cuotas).quantize(Decimal("0.01"))
        for n in range(1, numero_cuotas + 1):
            monto = valor if n < numero_cuotas else resto - valor * (numero_cuotas - 1)
            acuerdo.cuotas.append(CuotaAcuerdo(
                numero=n, fecha_vencimiento=fecha_primera_cuota + timedelta(days=frecuencia_dias * (n - 1)), monto=monto,
                descripcion="Cuota",
            ))
    db.session.add(acuerdo)
    db.session.flush()
    registrar_gestion(
        operacion, usuario,
        categoria="judicial" if operacion.tipo_cartera == "judicial" else "prejudicial",
        tipo="Registro de " + acuerdo.tipo_nombre.lower(), resultado="Acepta acuerdo de pago",
        observacion=f"{acuerdo.tipo_nombre} por {monto_total} en {numero_cuotas} cuota(s)"
                    + (f" con entrada de {cuota_inicial}" if cuota_inicial else "")
                    + (" (plan de pagos personalizado)" if plan else "") + ".",
    )
    auditar("acuerdo_creado", f"Acuerdo #{acuerdo.id} operación {operacion.numero} por {monto_total}", usuario)
    return acuerdo


def aplicar_pago(operacion, monto, fecha=None, referencia=None, origen="manual", usuario=None):
    """Registra un pago y lo aplica a las cuotas pendientes del acuerdo vigente (en orden)."""
    monto = a_decimal(monto)
    if not monto or monto <= 0:
        raise ValueError("El monto del pago debe ser mayor que cero.")
    fecha = fecha or hoy()
    if referencia and Pago.query.filter_by(operacion_id=operacion.id, referencia=referencia, origen=origen).first():
        raise ValueError(f"Ya existe un pago con la referencia {referencia} para esta operación.")
    acuerdo = Acuerdo.query.filter_by(operacion_id=operacion.id, estado="vigente").order_by(Acuerdo.id.desc()).first()
    pago = Pago(operacion_id=operacion.id, socio_id=operacion.socio_id, acuerdo_id=acuerdo.id if acuerdo else None,
                fecha=fecha, monto=monto, origen=origen, referencia=referencia,
                usuario_id=usuario.id if usuario else None, responsable_id=operacion.asignado_a_id,
                calificacion=operacion.calificacion_riesgo, dias_mora=operacion.dias_mora)
    db.session.add(pago)
    if acuerdo:
        restante = monto
        for cuota in acuerdo.cuotas:
            if restante <= 0:
                break
            falta = (cuota.monto or 0) - (cuota.monto_pagado or 0)
            if falta <= 0:
                continue
            abono = min(falta, restante)
            cuota.monto_pagado = (cuota.monto_pagado or 0) + abono
            restante -= abono
            if cuota.pagada:
                cuota.fecha_pago = fecha
        if all(c.pagada for c in acuerdo.cuotas):
            acuerdo.estado = "cumplido"
    auditar("pago", f"Pago {monto} operación {operacion.numero} ({origen})", usuario)
    return pago


def modificar_plan(acuerdo, plan, usuario, motivo=""):
    """Reemplaza las cuotas aún no pagadas de un acuerdo por un nuevo plan. Las cuotas con pagos se conservan."""
    plan = normalizar_plan(plan)
    conservadas = [c for c in acuerdo.cuotas if (c.monto_pagado or 0) > 0]
    # El plan anterior queda escrito en el historial de gestión (el historial nunca se pierde).
    plan_anterior = "; ".join(f"{c.fecha_vencimiento:%d/%m/%Y} {c.monto}" for c in acuerdo.cuotas
                              if c not in conservadas and c.fecha_vencimiento)
    for c in list(acuerdo.cuotas):
        if c not in conservadas:
            acuerdo.cuotas.remove(c)
    # Una cuota pagada en parte se cierra por lo pagado; el saldo va en el nuevo plan.
    for c in conservadas:
        c.monto = c.monto_pagado
    for f, v, d in plan:
        acuerdo.cuotas.append(CuotaAcuerdo(fecha_vencimiento=f, monto=v, descripcion=d))
    _numerar(acuerdo)
    anterior = acuerdo.monto_total
    acuerdo.monto_total = sum((c.monto or 0) for c in acuerdo.cuotas)
    acuerdo.numero_cuotas = len(acuerdo.cuotas)
    acuerdo.estado = "vigente"
    registrar_gestion(
        acuerdo.operacion, usuario,
        categoria="judicial" if acuerdo.operacion.tipo_cartera == "judicial" else "prejudicial",
        tipo="Modificación del plan de pagos", resultado="Acepta acuerdo de pago",
        observacion=f"{acuerdo.tipo_nombre}: total {anterior} → {acuerdo.monto_total}, "
                    f"{len(plan)} cuota(s) pendientes nuevas." + (f" Motivo: {motivo}" if motivo else "")
                    + (f" Plan anterior reemplazado: {plan_anterior}." if plan_anterior else ""),
    )
    auditar("plan_modificado", f"Acuerdo #{acuerdo.id}: {len(plan)} cuotas nuevas. {motivo}", usuario)
    return acuerdo
