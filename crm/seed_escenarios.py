"""Socios ficticios con todos los escenarios de «Mi lista de hoy» (solo para la versión de prueba).

Cada socio lleva en su historial la nota «Escenario de prueba N.º …» con lo que representa y lo que la lista debe
indicar. Se cargan una sola vez; las fechas se calculan desde el día de la carga. Tabla: docs/ESCENARIOS_DE_PRUEBA.md
"""
import os
from datetime import datetime, time, timedelta

from flask import current_app

from .abandono import sumar_meses
from .models import (Acuerdo, AcuerdoReclamo, AlivioFinanciero, CuotaAcuerdo, CuotaReclamo, Documento, Gestion,
                     HistorialAsignacion, Operacion, Pago, Plazo, Reclamo, User, db)
from .utils import ahora, hoy

PRIMERA = 3001  # números de operación OP-3001 en adelante
EXTRA = ("gestor1", "empresa1", "oficial.norte", "oficial.sur")
JUDICIAL = ("abogado1", "abogado2")
AGENCIA = {"gestor1": "Matriz", "empresa1": "Matriz", "oficial.norte": "Norte", "oficial.sur": "Sur",
           "abogado1": "Matriz", "abogado2": "Norte"}


def _en(dias):
    return hoy() + timedelta(days=dias)


def _gestion(op, u, dias, resultado="Contactado - sin compromiso", tipo="Llamada telefónica", **datos):
    """Gestión de hace `dias` días (0 = hoy)."""
    fecha = ahora() if dias == 0 else datetime.combine(_en(-dias), time(10))
    datos.setdefault("observacion", "Gestión de ejemplo.")
    datos.setdefault("categoria", "prejudicial")
    datos.setdefault("medio", "llamada")
    db.session.add(Gestion(operacion_id=op.id, socio_id=op.socio_id, usuario_id=u.id, fecha=fecha, tipo=tipo,
                           resultado=resultado, **datos))
    if not op.ultima_gestion or fecha > op.ultima_gestion:
        op.ultima_gestion = fecha


def _avance(op, u, fecha, etapa="Citación en curso"):
    momento = datetime.combine(fecha, time(10))
    db.session.add(Gestion(operacion_id=op.id, socio_id=op.socio_id, usuario_id=u.id, fecha=momento, tipo="Avance procesal",
                           categoria="judicial", estado_procesal=etapa, impulso=True,
                           observacion="Avance del proceso registrado por el abogado."))
    op.estado_procesal, op.fecha_estado_procesal, op.ultima_gestion = etapa, fecha, momento


def _promesa(op, u, hecha, vence, monto):
    _gestion(op, u, hecha, "Promesa de pago", monto_promesa=monto, fecha_promesa=_en(vence))


def _pago(op, dias, monto, u):
    db.session.add(Pago(operacion_id=op.id, socio_id=op.socio_id, fecha=_en(-dias), monto=monto, usuario_id=u.id,
                        responsable_id=op.asignado_a_id, dias_mora=op.dias_mora, referencia=f"ESC-{op.id}-{dias}"))


def _acuerdo(op, u, primera, n=6, valor=150, pagadas=0, tipo="acuerdo", formalidad="formal", estado="vigente",
             deuda=None, condonado=None, motivo=None):
    """Acuerdo o acta con `n` cuotas mensuales; la primera vence en `primera` días (negativo = ya pasó)."""
    a = Acuerdo(tipo=tipo, operacion_id=op.id, socio_id=op.socio_id, usuario_id=u.id, fecha=_en(min(primera, 0) - 20),
                monto_total=n * valor, cuota_inicial=0, numero_cuotas=n, frecuencia_dias=30,
                fecha_primera_cuota=_en(primera), estado=estado, formalidad=formalidad, deuda_original=deuda or op.saldo_total,
                valor_condonado=condonado, motivo_condonacion=motivo)
    for i in range(n):
        f = _en(primera + 30 * i)
        a.cuotas.append(CuotaAcuerdo(numero=i + 1, descripcion="Cuota", fecha_vencimiento=f, monto=valor,
                                     monto_pagado=valor if i < pagadas else 0, fecha_pago=f if i < pagadas else None))
    db.session.add(a)


def _reclamo(op, admin, causa, estado="en_tramite", regla="precaucion", texto="", **datos):
    r = Reclamo(socio_id=op.socio_id, operacion_id=op.id, tipo="reclamo", causa=causa, origen="Oficina",
                numero_tramite=f"REC-{op.numero[3:]}", fecha=_en(-60), estado=estado, regla=regla, instrucciones=texto,
                motivo=datos.pop("motivo", causa + "."), usuario_id=admin.id, **datos)
    db.session.add(r)
    db.session.flush()
    return r


def _acta_reclamo(op, admin, primera, pagadas=0, estado="vigente"):
    """El acta que pidió José: deuda 7.350, se condonan 2.550 (interés 1.900 y mora 650), capital fijado en 4.800,
    entrada de 600 y 12 cuotas de 350."""
    r = _reclamo(op, admin, "Novación sin firma o sin consentimiento", "con_acuerdo", "segun_establecido",
                 "Cobrar solo las cuotas del acta transaccional. No cobrar el saldo del sistema.",
                 motivo="El socio indica que no firmó la novación. Se suscribió un acta transaccional.")
    a = AcuerdoReclamo(reclamo_id=r.id, socio_id=op.socio_id, fecha=_en(primera - 20), tipo="acta_transaccional",
                       descripcion="Deuda según el sistema: $ 7.350. Se condonan $ 2.550 (interés $ 1.900 y mora $ 650). "
                                   "Capital fijado: $ 4.800. Forma de pago: entrada de $ 600 y 12 cuotas mensuales de "
                                   "$ 350. Si no paga dos cuotas seguidas, se exige el saldo del acta.",
                       monto_acordado=4800, monto_condonado=2550, saldo_crm=op.saldo_total, estado=estado,
                       usuario_id=admin.id)
    db.session.add(a)
    db.session.flush()
    valores = [(primera - 20, 600, "Entrada")] + [(primera + 30 * i, 350, None) for i in range(12)]
    for i, (dias, valor, texto) in enumerate(valores):
        pagada = i <= pagadas
        db.session.add(CuotaReclamo(acuerdo_id=a.id, numero=i, fecha=_en(dias), monto=valor, descripcion=texto,
                                    monto_pagado=valor if pagada else 0, fecha_pago=_en(dias) if pagada else None))


def _plazo(op, u, dias, tipo, texto):
    db.session.add(Plazo(operacion_id=op.id, tipo=tipo, descripcion=texto, dias_aviso=3, usuario_id=u.id,
                         vence=datetime.combine(_en(dias), time(9, 30)), lugar="Sala 3" if tipo == "audiencia" else None))


def _alivio(op, u, fin, prox, sustento=True):
    a = AlivioFinanciero(socio_id=op.socio_id, operacion_id=op.id, tipo="diferimiento_nino", origen="socio",
                         fecha_solicitud=_en(fin - 95), fecha_aceptacion=_en(fin - 92), fecha_inicio=_en(fin - 90),
                         fecha_fin=_en(fin), cuotas_diferidas=3, fecha_proximo_pago=_en(prox), valor_proxima_cuota=180,
                         gestor_id=u.id, usuario_id=u.id)
    db.session.add(a)
    db.session.flush()
    if sustento:
        carpeta = current_app.config["UPLOAD_FOLDER"]
        os.makedirs(carpeta, exist_ok=True)
        nombre = f"escenario_alivio_{op.id}.txt"
        with open(os.path.join(carpeta, nombre), "w", encoding="utf-8") as f:
            f.write("Solicitud ficticia de alivio financiero, solo para la prueba.")
        db.session.add(Documento(socio_id=op.socio_id, operacion_id=op.id, alivio_id=a.id, usuario_id=u.id,
                                 tipo="Alivio financiero", descripcion="Solicitud ficticia", nombre_original="solicitud.txt",
                                 archivo=nombre, tamano=60, origen="web"))


def _sola(op, u, admin):
    pass


NOV_FIRMA = "Novación sin firma o sin consentimiento"
SIN_COBRO = "No llamar, escribir ni visitar al socio hasta que se resuelva el reclamo."


def _suspender(op, admin, causa=NOV_FIRMA, motivo="El socio indica que no autorizó la novación y pide que no lo gestionen."):
    _reclamo(op, admin, causa, "en_tramite", "suspendida", SIN_COBRO, motivo=motivo)


def _gracia(op):
    op.origen_operacion, op.novacion, op.gracia_meses = "novacion", True, 6
    op.gracia_primera_cuota = op.fecha_proximo_pago_capital = op.fecha_proximo_pago = _en(5)


def _reasignar(op, u, admin):
    anterior = User.query.filter(User.usuario.in_(EXTRA), User.id != u.id).first()
    db.session.add(HistorialAsignacion(operacion_id=op.id, anterior_id=anterior.id, nuevo_id=u.id, forma="manual",
                                       causal="Terminación del contrato", motivo="Terminación del contrato",
                                       realizado_por_id=admin.id, saldo=op.saldo_total))
    op.fecha_asignacion = ahora()


def _automatica(op, u, _a):
    _gestion(op, u, 0, "Notificación simulada (prueba)", "Aviso por SMS", origen="automatico", medio="mensaje",
             observacion=Gestion.FRASE_AUTOMATICA)


# (grupo, socio, qué representa, dónde sale, qué debe indicar, días de mora, datos de la operación, preparación)
# Datos: jud = con juicio; cap = capital; sin = días desde la última gestión (None = nunca); otra = segunda operación.
M, P, R, J, A = ("Mora y provisión", "Promesas y acuerdos", "Reclamos", "Judicial", "Alivios, gracia y trabajo del usuario")
PRE, TEM, RES, VEN, CAS, FIJ, FUE, HEC = ("preventiva", "vigente", "resolucion", "vencida", "castigada", "fija", "fuera",
                                         "hechos")
ESCENARIOS = [
    (M, "ABAD RUALES NORMA", "Al día, con cuota en 3 días", PRE, "Recordar fecha y valor", 0, {"prox": 3}, _sola),
    (M, "ACOSTA VERA PABLO", "12 días de mora; en 4 días pasa de A2 a A3", TEM, "Cobrar antes del cambio", 12, {}, _sola),
    (M, "AGUIRRE MONTALVO INES", "27 días de mora; en 4 días pasa de A3 a B1", TEM, "Cobrar antes del cambio", 27, {}, _sola),
    (M, "ALARCON SEVILLA RAUL", "118 días de mora y saldo alto; en 3 días pasa de D a E", RES, "Cobrar antes del cambio", 118,
     {"cap": 14500}, _sola),
    (M, "ALMEIDA GRIJALVA NANCY", "95 días de mora y 20 días sin gestión", RES, "Contactar al socio", 95, {"sin": 20}, _sola),
    (M, "ARCOS VILLOTA OSCAR", "176 días de mora; en 5 días pasa a vencida", RES, "Cobrar antes del cambio", 176, {}, _sola),
    (M, "AYALA BURBANO TERESA", "240 días de mora, sin juicio y nunca gestionada", VEN, "Contactar al socio", 240,
     {"sin": None}, _sola),
    (M, "BASTIDAS ORTIZ WILSON", "Castigada; en 4 meses cumple 5 años del vencimiento", CAS, "Evaluar la demanda", 900,
     {"estado": "CASTIGADA", "vence": -56}, _sola),
    (M, "BOLAÑOS CADENA LORENA", "Garantía hipotecaria, 62 días de mora: provisión sobre el 60 % del saldo", RES,
     "Cobrar antes del cambio", 62, {"garantia": "HIPOTECARIA"}, _sola),
    (M, "CAICEDO LUNA FREDDY", "Garantía autoliquidable que cubre todo, 62 días de mora: sin provisión", RES,
     "Cobrar antes del cambio", 62, {"garantia": "AUTOLIQUIDABLE"}, _sola),
    (M, "CALDERON ERAZO MIRIAM", "Refinanciada; la tercera cuota seguida vence mañana", RES, "Recordar la cuota", 62,
     {"origen": "REFINANCIAMIENTO"}, lambda o, u, a: _acuerdo(o, u, -59, n=3, pagadas=2)),
    (M, "CARRERA NOBOA HECTOR", "Dos operaciones: una al día y otra con 60 días de mora (una sola fila)", RES,
     "Cobrar antes del cambio", 60, {"otra": 0}, _sola),
    (M, "CASTRO MIÑO OLGA", "Sin teléfono ni correo, 95 días de mora", RES, "Actualizar datos o visitar", 95,
     {"contacto": False}, _sola),
    (M, "CEVALLOS IBARRA MANUEL", "Socio fallecido", FUE, "No contactar; revisar seguro y herederos con el administrador", 95, {},
     lambda o, u, a: _gestion(o, u, 2, "Socio fallecido")),

    (P, "CHILES PUETATE ROCIO", "Primera promesa incumplida, 62 días de mora", RES, "Reclamar la promesa", 62, {},
     lambda o, u, a: _promesa(o, u, 6, -2, 100)),
    (P, "CORAL NARVAEZ EDISON", "Segunda promesa incumplida, 62 días de mora", RES, "Pasar a un acuerdo firmado", 62, {},
     lambda o, u, a: (_promesa(o, u, 25, -18, 100), _promesa(o, u, 6, -2, 100))),
    (P, "CUASTUMAL REINA BLANCA", "Prometió $ 100 y pagó $ 40, 62 días de mora", RES, "Pedir los $ 60.00 restantes", 62, {},
     lambda o, u, a: (_promesa(o, u, 6, -2, 100), _pago(o, 2, 40, u))),
    (P, "DAVILA PONCE GERMAN", "Promesa cumplida completa, 62 días de mora", RES, "Cobrar antes del cambio", 62, {},
     lambda o, u, a: (_promesa(o, u, 6, -2, 100), _pago(o, 2, 100, u))),
    (P, "DE LA CRUZ TULCAN ALBA", "Compromiso verbal incumplido, 62 días de mora", RES, "Formalizar por escrito", 62, {},
     lambda o, u, a: _acuerdo(o, u, -4, n=2, valor=100, formalidad="verbal")),
    (P, "ERAZO FLORES MILTON", "Acuerdo firmado con 1 cuota vencida, 95 días de mora", RES, "Exigir la cuota", 95, {},
     lambda o, u, a: _acuerdo(o, u, -8)),
    (P, "ESPINOZA LARA CARMEN", "Acuerdo firmado con 2 cuotas vencidas, 214 días de mora", VEN,
     "Exigir el acuerdo o renegociar", 214, {}, lambda o, u, a: _acuerdo(o, u, -40)),
    (P, "ESTRADA VACA RUBEN", "Acuerdo marcado como incumplido, 214 días de mora", VEN, "Exigir el acuerdo o renegociar", 214,
     {}, lambda o, u, a: _acuerdo(o, u, -100, estado="incumplido")),
    (P, "FIERRO JATIVA MARTHA", "Castigada, con acuerdo y 2 cuotas vencidas", CAS, "Exigir el acuerdo o renegociar", 800,
     {"estado": "CASTIGADA"}, lambda o, u, a: _acuerdo(o, u, -40)),
    (P, "FLORES CHUGA RAMIRO", "Acuerdo al día con cuota mañana, 95 días de mora", RES, "Recordar la cuota", 95, {},
     lambda o, u, a: _acuerdo(o, u, -29, pagadas=1)),
    (P, "FUERTES ORBE SILVIA", "Acuerdo al día, próxima cuota en 25 días", FUE, "Nada que cobrar hoy", 95, {},
     lambda o, u, a: _acuerdo(o, u, -5, pagadas=1)),
    (P, "GARZON PULE VICTOR", "Acta transaccional sin reclamo, con condonación y 1 cuota vencida", VEN, "Exigir la cuota", 214,
     {}, lambda o, u, a: _acuerdo(o, u, -8, tipo="acta", condonado=800, motivo="Condonación de interés de mora")),
    (P, "GODOY ALMEIDA ROSARIO", "Acta cumplida por completo, con condonación", FUE,
     "No cobrar lo condonado; pedir que se aplique en el sistema", 214, {"cap": 900},
     lambda o, u, a: _acuerdo(o, u, -100, n=3, valor=300, pagadas=3, tipo="acta", estado="cumplido", deuda=1900,
                              condonado=1000, motivo="Condonación de interés de mora")),

    (R, "GRIJALVA TERAN MARCELO", "Novación no autorizada, con pedido de no gestión: cobranza suspendida", FUE,
     "No llamar, escribir ni visitar", 95, {"origen": "NOVACION"}, lambda o, u, a: _suspender(o, a)),
    (R, "GUERRON VACA PIEDAD", "El mismo reclamo, con audiencia pendiente en el juicio", FIJ,
     "Preparar y asistir; no contactar al socio", 260, {"jud": 1, "origen": "NOVACION"},
     lambda o, u, a: (_suspender(o, a), _plazo(o, u, 2, "audiencia", "Audiencia única"))),
    (R, "HARO BENITEZ JORGE", "Novación sin firma, con acta: capital fijado, condonación y cuotas al día", FUE,
     "Nada que cobrar hoy", 95, {"acta": 1}, lambda o, u, a: _acta_reclamo(o, a, -10, pagadas=1)),
    (R, "HERNANDEZ PABON LIGIA", "La misma acta, con cuota mañana", RES, "Recordar solo la cuota pactada", 95, {"acta": 1},
     lambda o, u, a: _acta_reclamo(o, a, -29, pagadas=1)),
    (R, "HURTADO CORDOVA ANGEL", "La misma acta, con 1 cuota vencida", RES,
     "Cobrar solo la cuota pactada, no el saldo del sistema", 95, {"acta": 1}, lambda o, u, a: _acta_reclamo(o, a, -8)),
    (R, "IBARRA TAPIA GLORIA", "La misma acta, cumplida por completo", FUE,
     "No cobrar lo condonado; pedir que se aplique en el sistema", 400, {"acta": 1},
     lambda o, u, a: _acta_reclamo(o, a, -360, pagadas=12, estado="cumplido")),
    (R, "JACOME VELA SEGUNDO", "Reclamo en trámite, con precaución, 62 días de mora", RES, "Leer el aviso del reclamo y gestionar", 62, {},
     lambda o, u, a: _reclamo(o, a, "Cobro indebido o doble cobro", texto="Revisar los pagos del socio antes de cobrar.")),
    (R, "JURADO MONTENEGRO ELSA", "La autoridad ordenó volver a las condiciones originales", FUE,
     "Leer y respetar lo establecido", 95, {"origen": "NOVACION"},
     lambda o, u, a: _reclamo(o, a, NOV_FIRMA, regla="segun_establecido", plazo_cumplimiento=_en(10),
                              texto="La autoridad ordenó volver a la tabla original. Cumplir hasta la fecha indicada.",
                              resolucion="Dejar sin efecto la novación y volver a las condiciones originales.")),
    (R, "LARA QUELAL FAUSTO", "Reclamo atendido con resolución", FUE, "No se recomienda gestionar", 95, {},
     lambda o, u, a: _reclamo(o, a, "Error en saldo, tasa o liquidación", "atendido_con_resolucion",
                              comentario_cierre="Se reliquidó el crédito.")),
    (R, "LEON PASPUEL AIDA", "Reclamo atendido sin resolución", FUE, "No se recomienda gestionar", 95, {},
     lambda o, u, a: _reclamo(o, a, "Débito no autorizado", "atendido_sin_resolucion",
                              comentario_cierre="El socio desistió por acuerdo con la agencia.")),
    (R, "LOMAS CHULDE BYRON", "Reclamo improcedente, 95 días de mora", RES, "Proponer un acuerdo de pago", 95, {},
     lambda o, u, a: _reclamo(o, a, "Falsificación de firma", "improcedente", cerrado=True,
                              comentario_cierre="La firma corresponde al socio.")),
    (R, "MAFLA ENRIQUEZ DIANA", "Reclamo sobre una de sus dos operaciones; la otra con 62 días de mora", RES,
     "Cobrar antes del cambio", 62, {"otra": 95},
     lambda o, u, a: _suspender(Operacion.query.filter_by(numero=o.numero + "-B").one(), a)),
    (R, "MEDINA ROSAS CRISTIAN", "Suplantación de identidad: dice que no pidió el crédito", FUE,
     "No llamar, escribir ni visitar", 95, {},
     lambda o, u, a: _suspender(o, a, "Suplantación de identidad", "El socio indica que no solicitó el crédito.")),

    (J, "MONTENEGRO PAZ HILDA", "Audiencia mañana", FIJ, "Preparar y asistir", 300, {"jud": 5},
     lambda o, u, a: _plazo(o, u, 1, "audiencia", "Audiencia única")),
    (J, "MORILLO CANO ALEX", "Escrito vencido y sin revisar", FIJ, "Indicar si se cumplió o justificar", 300, {"jud": 5},
     lambda o, u, a: _plazo(o, u, -2, "escrito", "Pago de copias para citar")),
    (J, "MUÑOZ REVELO JANETH", "5 meses y 12 días sin avance procesal", FIJ, "Impulsar el juicio", 420,
     {"jud": lambda: sumar_meses(hoy(), -5) - timedelta(days=12)}, _sola),
    (J, "NARANJO TIPAZ CESAR", "3 meses sin avance procesal", VEN, "Impulsar el juicio", 380,
     {"jud": lambda: sumar_meses(hoy(), -3)}, _sola),
    (J, "ORTEGA VILLARREAL ANITA", "Con sentencia, en ejecución: no aplica el abandono", VEN,
     "Revisar los bienes y la ejecución", 500, {"jud": 4, "etapa": "Embargo ordenado"}, _sola),
    (J, "PASTAZ GUAMA LUIS", "Acta de mediación incumplida, con 1 cuota vencida", VEN, "Exigir la cuota", 300, {"jud": 4},
     lambda o, u, a: _acuerdo(o, u, -8, tipo="acta")),
    (J, "PAVON SALAS ESTHER", "Castigada, con juicio en ejecución", CAS, "Revisar los bienes y la ejecución", 1100,
     {"jud": 4, "estado": "CASTIGADA", "etapa": "Mandamiento de ejecución notificado"}, _sola),

    (A, "POZO YANDUN MARIO", "Alivio financiero vigente, con sustento", FUE, "Sin cobranza de mora", 40, {},
     lambda o, u, a: _alivio(o, u, 50, 55)),
    (A, "PUPIALES ROSERO ELVA", "Alivio que termina en 5 días, con cuota ese día", PRE, "Recordar la próxima cuota", 0, {},
     lambda o, u, a: _alivio(o, u, 5, 5)),
    (A, "QUELAL MORA PATRICIO", "Alivio registrado sin documento", FUE, "Conseguir el sustento; sin cobranza de mora", 40, {},
     lambda o, u, a: _alivio(o, u, 50, 55, sustento=False)),
    (A, "REVELO ARTEAGA SUSANA", "Novación en gracia, primera cuota en 5 días", PRE, "Recordar fecha y valor", 0, {},
     lambda o, u, a: _gracia(o)),
    (A, "RUANO CHAMORRO IVAN", "Pidió que lo llamen hoy a las 10:00", FIJ, "Hacer lo agendado a la hora acordada", 62,
     {"sin": None}, lambda o, u, a: _gestion(o, u, 2, fecha_proxima_accion=_en(0), proxima_accion="Llamar a las 10:00")),
    (A, "SALAZAR BRAVO MONICA", "Hoy solo recibió avisos automáticos, 95 días de mora", RES,
     "Proponer un acuerdo de pago", 95, {}, _automatica),
    (A, "TERAN IMBAQUINGO LUIS", "Gestionado hoy por una persona", HEC, "Proponer un acuerdo de pago", 95, {},
     lambda o, u, a: _gestion(o, u, 0)),
    (A, "VACA PORTILLA JENNY", "Reasignado hoy, 95 días de mora", RES, "Proponer un acuerdo de pago", 95, {},
     _reasignar),
]


def cargar_escenarios_demo():
    """Carga los socios ficticios de cada escenario (solo si aún no están). Devuelve cuántos socios nuevos."""
    from .importer import procesar_carga

    usuarios = {u.usuario: u for u in User.query.filter(User.usuario.in_(EXTRA + JUDICIAL), User.activo.is_(True))}
    admin = User.query.filter_by(rol="admin").first()
    if Operacion.query.filter_by(numero=f"OP-{PRIMERA}").first() or len(usuarios) < len(EXTRA + JUDICIAL) or not admin:
        return 0
    filas, plan = {"extrajudicial": [], "judicial": []}, []
    for i, (_g, nombre, texto, _donde, indica, mora, d, preparar) in enumerate(ESCENARIOS):
        lista = JUDICIAL if d.get("jud") else EXTRA
        login = lista[i % len(lista)]
        capital = d.get("cap") or (4800 if d.get("acta") else 2400 + (i * 1370) % 7600)
        total = 7350 if d.get("acta") else round(capital * (1 + mora * 0.0006), 2)
        vence = sumar_meses(hoy(), d["vence"]) if "vence" in d else _en(-30 if mora > 180 else 500)
        fila = {"cedula": f"0490{100000 + i * 137}", "nombre": nombre, "numero_operacion": f"OP-{PRIMERA + i}",
                "producto": "Microcrédito" if i % 2 else "Consumo", "agencia": AGENCIA[login], "asignar_a": login,
                "monto_original": round(capital * 1.4, -2), "saldo_capital": capital, "saldo_total": total,
                "dias_mora": mora, "valor_cuota": 180, "fecha_concesion": _en(-900), "fecha_vencimiento": vence,
                "fecha_proximo_pago": _en(d.get("prox", 20)) if not mora else None, "ciudad": "Tulcán",
                "direccion": "Calle Sucre y Bolívar", "origen_operacion": d.get("origen", ""),
                "estado_cartera": d.get("estado", ""), "tipo_garantia": d.get("garantia", "")}
        if d.get("contacto", True):
            fila["celular"], fila["email"] = f"0990{100000 + i * 211}", f"socio{PRIMERA + i}@socios.example"
        if d.get("jud"):
            fila.update(numero_juicio=f"04333-2026-{900 + i:05d}", juzgado="Unidad Judicial Civil de Tulcán",
                        tipo_proceso="ejecutivo")
        grupo = filas["judicial" if d.get("jud") else "extrajudicial"]
        grupo.append(fila)
        if "otra" in d:
            grupo.append({**fila, "numero_operacion": f"OP-{PRIMERA + i}-B", "dias_mora": d["otra"], "saldo_capital": 1500,
                          "saldo_total": 1500, "fecha_proximo_pago": _en(20) if not d["otra"] else None})
        plan.append((i + 1, usuarios[login], texto, indica, d, preparar))
    for tipo, grupo in filas.items():
        procesar_carga(grupo, tipo, admin, origen="demo", archivo="demo escenarios de Mi lista de hoy", retirar=False)
    for n, u, texto, indica, d, preparar in plan:
        op = Operacion.query.filter_by(numero=f"OP-{PRIMERA + n - 1}").one()
        jud = d.get("jud")
        if jud:
            _avance(op, u, jud() if callable(jud) else _en(-jud), d.get("etapa", "Citación en curso"))
        elif d.get("sin", 3) is not None:
            _gestion(op, u, d.get("sin", 3))
        preparar(op, u, admin)
        # La nota va como cambio de datos: se ve en el historial y no cuenta como gestión de cobranza.
        db.session.add(Gestion(operacion_id=op.id, socio_id=op.socio_id, usuario_id=admin.id, categoria="prejudicial",
                               tipo="Actualización de datos", fecha=datetime.combine(_en(-30), time(8)),
                               observacion=f"Escenario de prueba N.º {n}: {texto}. La lista debe indicar: {indica}."))
    db.session.commit()
    return len(plan)
