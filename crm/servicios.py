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
    gestion = Gestion(operacion_id=operacion.id, socio_id=operacion.socio_id, usuario_id=usuario.id, **datos)
    gestion.fecha = gestion.fecha or ahora()
    db.session.add(gestion)
    operacion.ultima_gestion = gestion.fecha
    if gestion.categoria == "judicial" and gestion.estado_procesal:
        operacion.estado_procesal = gestion.estado_procesal
        operacion.fecha_estado_procesal = gestion.fecha.date()
    return gestion


def crear_acuerdo(operacion, usuario, tipo, monto_total, cuota_inicial, numero_cuotas, frecuencia_dias,
                  fecha, fecha_primera_cuota, observacion=""):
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
    if numero_cuotas == 0 and cuota_inicial != monto_total:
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
    )
    if cuota_inicial > 0:
        acuerdo.cuotas.append(CuotaAcuerdo(numero=0, fecha_vencimiento=fecha, monto=cuota_inicial))
    if numero_cuotas:
        resto = monto_total - cuota_inicial
        valor = (resto / numero_cuotas).quantize(Decimal("0.01"))
        for n in range(1, numero_cuotas + 1):
            monto = valor if n < numero_cuotas else resto - valor * (numero_cuotas - 1)
            acuerdo.cuotas.append(CuotaAcuerdo(
                numero=n, fecha_vencimiento=fecha_primera_cuota + timedelta(days=frecuencia_dias * (n - 1)), monto=monto,
            ))
    db.session.add(acuerdo)
    db.session.flush()
    registrar_gestion(
        operacion, usuario,
        categoria="judicial" if operacion.tipo_cartera == "judicial" else "prejudicial",
        tipo="Registro de " + acuerdo.tipo_nombre.lower(), resultado="Acepta acuerdo de pago",
        observacion=f"{acuerdo.tipo_nombre} por {monto_total} en {numero_cuotas} cuota(s)"
                    + (f" con entrada de {cuota_inicial}" if cuota_inicial else "") + ".",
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
                usuario_id=usuario.id if usuario else None)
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
