"""Catálogos iniciales y datos de demostración."""
import random
from datetime import timedelta

from .models import CAUSALES_REASIGNACION, Catalogo, User, db
from .utils import hoy

CATALOGOS = {
    "tipo_reclamo": [],  # se llena con CAUSAS_RECLAMO en cargar_catalogos
    "gestion_prejudicial": [
        "Llamada telefónica", "Mensaje de WhatsApp", "Mensaje de texto (SMS)", "Correo electrónico",
        "Visita domiciliaria", "Visita al lugar de trabajo", "Notificación escrita", "Atención en oficina",
        "Contacto con garante",
    ],
    "resultado": [
        "Promesa de pago", "Contactado - sin compromiso", "Contactado - se niega a pagar", "Pagó / regularizó",
        "Acepta acuerdo de pago", "No contesta", "Número equivocado o inexistente", "Mensaje con tercero",
        "Dirección no ubicada", "Socio fallecido", "Otro",
    ],
    "tipo_documento": [
        "Demanda", "Providencia / auto", "Razón de citación", "Sentencia", "Acuerdo de pago firmado",
        "Acta transaccional", "Comprobante de pago", "Pagaré", "Notificación", "Fotografía de visita",
        "Cédula", "Reclamo / resolución SEPS", "Solicitud de alivio financiero", "Otro",
    ],
    "causal_reasignacion": CAUSALES_REASIGNACION,
}


# Estados procesales por tipo de proceso, según el COGEP (Código Orgánico General de Procesos).
# (valor, tipo de proceso, base legal). "comun" = aparece en todas las causas; "Práctica" = no está en el
# COGEP pero el juzgado lo exige en la práctica. Los usuarios y el administrador pueden agregar más.
ETAPAS_COGEP = [
    ("Preparación de demanda", "comun", "Práctica"),
    ("Demanda presentada", "comun", "Arts. 142-143"),
    ("Demanda por completar o aclarar", "comun", "Art. 146 (3 días para completar)"),
    ("Demanda calificada / admitida", "comun", "Art. 146"),
    ("Medidas cautelares / providencias preventivas ordenadas", "comun", "Art. 351 en ejecutivo; en otros procesos, según el juzgador"),
    ("Copias para citar", "comun", "Práctica: el juzgado las pide para la citación"),
    ("Citación en trámite", "comun", ""),
    ("Citación por la prensa", "comun", ""),
    ("Citado", "comun", ""),
    ("Contestación a la demanda", "comun", "Art. 151"),
    ("Sentencia", "comun", "Arts. 93-95"),
    ("Apelación", "comun", ""),
    ("Casación", "comun", "No procede en el procedimiento ejecutivo"),
    ("Suspendido por acuerdo / transacción", "comun", ""),
    ("Terminado por pago", "comun", ""),
    ("Desistimiento", "comun", ""),
    ("Abandono", "comun", ""),
    ("Archivado", "comun", ""),
    # Ejecutivo
    ("Término para pagar u oponerse", "ejecutivo", "Art. 351"),
    ("Sentencia sin audiencia por falta de oposición", "ejecutivo", "Art. 352"),
    ("Oposición presentada (excepciones del art. 353)", "ejecutivo", "Arts. 351 y 353"),
    ("Audiencia única convocada", "ejecutivo", "Art. 354 (dentro de 20 días)"),
    ("Audiencia única realizada", "ejecutivo", "Art. 354"),
    ("Apelación sin efecto suspensivo", "ejecutivo", "Art. 354"),
    # Monitorio
    ("Mandamiento de pago (requerimiento)", "monitorio", "Art. 358"),
    ("Término de 15 días para pagar u oponerse", "monitorio", "Art. 358"),
    ("Auto interlocutorio con fuerza de cosa juzgada (sin oposición)", "monitorio", "Art. 358"),
    ("Oposición presentada", "monitorio", "Art. 359"),
    ("Audiencia única convocada", "monitorio", "Art. 359"),
    ("Audiencia única realizada", "monitorio", "Art. 359"),
    ("Fórmula de pago acordada", "monitorio", "Art. 361"),
    # Ordinario
    ("Reconvención", "ordinario", "Art. 291"),
    ("Audiencia preliminar convocada", "ordinario", "Art. 292 (entre 10 y 20 días)"),
    ("Audiencia preliminar realizada", "ordinario", "Art. 294"),
    ("Audiencia de juicio convocada", "ordinario", "Art. 297 (dentro de 30 días)"),
    ("Audiencia de juicio realizada", "ordinario", "Art. 297"),
    # Sumario
    ("Audiencia única convocada", "sumario", ""),
    ("Audiencia única realizada", "sumario", ""),
    # Ejecución (sentencias, actas transaccionales, otros títulos de ejecución)
    ("Solicitud de ejecución y perito liquidador", "ejecucion", "Arts. 363 y 371"),
    ("Liquidación de capital e intereses", "ejecucion", "Art. 371"),
    ("Mandamiento de ejecución notificado", "ejecucion", "Art. 372"),
    ("Término de 5 días para pagar, oponerse o proponer fórmula de pago", "ejecucion", "Art. 372"),
    ("Embargo ordenado", "ejecucion", "Art. 372"),
    ("Embargo practicado", "ejecucion", "Arts. 389-390 (efectos del embargo)"),
    ("Audiencia de ejecución", "ejecucion", "Art. 372"),
    ("Avalúo pericial", "ejecucion", ""),
    ("Señalamiento de remate", "ejecucion", ""),
    ("Remate electrónico (presentación de posturas)", "ejecucion", "Arts. 398-401"),
    ("Audiencia de calificación de posturas", "ejecucion", "Arts. 399 y 403"),
    ("Adjudicación", "ejecucion", "Art. 402"),
    ("Retasa / remate desierto", "ejecucion", ""),
    ("Insolvencia / concurso de acreedores", "ejecucion", "Art. 392"),
]


ETAPAS_ANTERIORES = {
    "Demanda calificada", "Citación en curso", "Contestación / excepciones", "Audiencia realizada",
    "Mandamiento de ejecución", "Embargo", "Avalúo", "Remate", "Suspendido por acuerdo", "Audiencia única convocada",
}


def cargar_etapas_procesales():
    """Agrega las etapas del COGEP que falten y clasifica las antiguas sin tipo como comunes.
    No borra ni cambia las que agregaron los usuarios o el administrador."""
    existentes = {(c.valor.lower(), c.categoria): c for c in Catalogo.query.filter_by(grupo="estado_procesal")}
    for c in list(existentes.values()):
        if c.categoria is None:
            c.categoria = "comun"
            existentes[(c.valor.lower(), "comun")] = c
    orden = 0
    for valor, categoria, nota in ETAPAS_COGEP:
        orden += 1
        c = existentes.get((valor.lower(), categoria))
        if c is None and categoria != "comun" and (valor.lower(), "comun") in existentes \
                and existentes[(valor.lower(), "comun")].creado_por_id is None:
            c = existentes.pop((valor.lower(), "comun"))  # etapa antigua que ahora es de un proceso
            c.categoria = categoria
        if c is None:
            c = Catalogo(grupo="estado_procesal", valor=valor, categoria=categoria)
            db.session.add(c)
            existentes[(valor.lower(), categoria)] = c
        c.nota = c.nota or nota or None
        if c.creado_por_id is None:
            c.orden = orden
            c.fijo, c.activo = True, True  # etapa establecida (COGEP): no se cambia ni se desactiva
    # Las etapas de la lista anterior (genérica) que ya no corresponden se desactivan una sola vez:
    # siguen en el historial y el administrador puede volver a activarlas.
    nombres = {v.lower() for v, _, _ in ETAPAS_COGEP}
    for c in Catalogo.query.filter_by(grupo="estado_procesal", creado_por_id=None, nota=None):
        if c.valor in ETAPAS_ANTERIORES and c.valor.lower() not in nombres:
            c.activo = False
            c.nota = "Lista anterior: reemplazada por las etapas del COGEP"
    db.session.commit()


# Árbol de gestión de fábrica: rama → tipos → resultados propios del tipo. Los resultados de CATALOGOS["resultado"]
# son los de la rama «contacto». Todo lo de fábrica queda fijo (no se cambia ni se desactiva).
ARBOL_GESTION = {
    "contacto": {t: [] for t in CATALOGOS["gestion_prejudicial"]},
    "negociacion": {
        "Compromiso de pago (verbal)": ["Compromiso de pago", "No acepta compromiso"],
        "Acuerdo de pago": ["Acuerdo de pago firmado", "Acuerdo en análisis / por aprobar", "No acepta acuerdo"],
        "Acta transaccional": ["Acta transaccional firmada", "Acta en revisión", "No acepta transacción"],
        "Mediación": ["Solicitud de mediación presentada", "Audiencia de mediación señalada", "Acta de acuerdo total",
                      "Acta de acuerdo parcial", "Acta de imposibilidad de acuerdo", "No comparece"],
        "Conciliación": ["Audiencia de conciliación señalada", "Conciliación total", "Conciliación parcial",
                         "Sin conciliación", "No comparece"],
    },
    "procesal": {"Avance procesal": []},
}


def cargar_arbol_gestion():
    """Clasifica los tipos y resultados antiguos en la rama «contacto» y agrega lo que falte del árbol de fábrica.
    No borra ni cambia lo que agregó el administrador."""
    for c in Catalogo.query.filter(Catalogo.grupo.in_(("gestion_prejudicial", "resultado")), Catalogo.categoria.is_(None)):
        c.categoria = "contacto"
    tipos = {c.valor.lower(): c for c in Catalogo.query.filter_by(grupo="gestion_prejudicial")}
    resultados = {(c.valor.lower(), c.categoria): c for c in Catalogo.query.filter_by(grupo="resultado")}
    orden = 0
    for rama, tipos_rama in ARBOL_GESTION.items():
        for tipo, propios in tipos_rama.items():
            orden += 1
            t = tipos.get(tipo.lower())
            if t is None:
                t = Catalogo(grupo="gestion_prejudicial", valor=tipo, categoria=rama, orden=orden)
                db.session.add(t)
                tipos[tipo.lower()] = t
            t.fijo, t.activo = True, True
            for i, r in enumerate(propios):
                c = resultados.get((r.lower(), tipo))
                if c is None:
                    c = Catalogo(grupo="resultado", valor=r, categoria=tipo, orden=100 + orden * 10 + i)
                    db.session.add(c)
                    resultados[(r.lower(), tipo)] = c
                c.fijo, c.activo = True, True
    for r in CATALOGOS["resultado"]:
        c = resultados.get((r.lower(), "contacto"))
        if c is not None:
            c.fijo, c.activo = True, True
    db.session.commit()


def cargar_catalogos():
    """Crea los valores iniciales solo si el grupo está vacío (no pisa los cambios del administrador)."""
    db.create_all()
    from .models import CAUSAS_RECLAMO

    for grupo, valores in CATALOGOS.items():
        valores = valores or (CAUSAS_RECLAMO if grupo == "tipo_reclamo" else [])
        if Catalogo.query.filter_by(grupo=grupo).count() == 0:
            for i, v in enumerate(valores):
                db.session.add(Catalogo(grupo=grupo, valor=v, orden=i, fijo=grupo == "tipo_reclamo"))
    db.session.commit()
    cargar_etapas_procesales()
    cargar_arbol_gestion()
    from .documentos import cargar_modelos_base

    cargar_modelos_base()


DOMINIO_DEMO = "cooperativa.example"  # dominio reservado: nunca llega a un buzón real


def cargar_demo():
    """Usuarios y cartera ficticia para probar. Clave de todos los usuarios demo: demo12345"""
    from .importer import procesar_carga

    if User.query.filter_by(usuario="lider1").first():
        return "Los datos de demostración ya existen."
    agencias = ["Matriz", "Norte", "Sur"]
    usuarios = [
        ("lider1", "Líder Demo", "lider", None, "ninguna"),
        ("jefe.norte", "Jefe Agencia Norte", "jefe_agencia", "Norte", "ninguna"),
        ("abogado1", "Ab. Carlos Pérez", "abogado", None, "judicial"),
        ("abogado2", "Ab. María Torres", "abogado", None, "judicial"),
        ("empresa1", "Cobranzas Andinas S.A.", "empresa", None, "extrajudicial"),
        ("gestor1", "Luis Gestor", "gestor", "Matriz", "extrajudicial"),
        ("oficial.norte", "Ana Oficial Norte", "oficial", "Norte", "extrajudicial"),
        ("oficial.sur", "Pedro Oficial Sur", "oficial", "Sur", "extrajudicial"),
    ]
    for login, nombre, rol, agencia, recibe in usuarios:
        u = User(usuario=login, nombre=nombre, rol=rol, agencia=agencia, recibe_cartera=recibe,
                 debe_cambiar_clave=False, email=f"{login}@{DOMINIO_DEMO}")
        u.set_password("demo12345")
        db.session.add(u)
    db.session.commit()

    random.seed(7)
    nombres = ["ANDRADE LOPEZ JUAN", "BENAVIDES RUANO MARIA", "CHAMORRO PAZ LUIS", "DELGADO MORA ANA",
               "ENRIQUEZ CUASPUD JOSE", "FUEL GUERRERO ROSA", "GOMEZ TAPIA PEDRO", "HERRERA VACA LUCIA",
               "IMBAQUINGO POTOSI MARCO", "JARAMILLO ROSERO ELENA", "LANDAZURI PANTOJA DIEGO", "MEJIA REVELO SARA"]
    filas_ext, filas_jud = [], []
    for i, nombre in enumerate(nombres):
        cedula = f"04{i:02d}{random.randint(100000, 999999)}"
        fila = {
            "cedula": cedula, "nombre": nombre, "numero_operacion": f"OP-{1000 + i}",
            "producto": random.choice(["Consumo", "Microcrédito", "Vivienda"]),
            "agencia": random.choice(agencias), "monto_original": random.randint(2000, 20000),
            "saldo_capital": random.randint(500, 15000), "dias_mora": random.randint(5, 400),
            "celular": f"09{random.randint(10000000, 99999999)}", "direccion": "Calle Bolívar y Sucre",
            "fecha_vencimiento": hoy() + timedelta(days=random.randint(-300, 600)),
        }
        if fila["dias_mora"] > 180:
            fila["numero_juicio"] = f"04333-2026-{100 + i:05d}"
            fila["juzgado"] = "Unidad Judicial Civil de Tulcán"
            filas_jud.append(fila)
        else:
            filas_ext.append(fila)
    admin = User.query.filter_by(rol="admin").first()
    c1 = procesar_carga(filas_ext, "extrajudicial", admin, origen="demo", archivo="demo")
    c2 = procesar_carga(filas_jud, "judicial", admin, origen="demo", archivo="demo")
    _actividad_demo(filas_ext, filas_jud)
    return (f"Demo lista: {len(usuarios)} usuarios (clave demo12345), "
            f"{c1.nuevos} operaciones extrajudiciales y {c2.nuevos} judiciales.")


def _actividad_demo(filas_ext, filas_jud):
    """Gestiones, acuerdos, pagos y una segunda carga para que el tablero tenga datos."""
    from datetime import datetime

    from .importer import procesar_carga
    from .models import Operacion
    from .servicios import aplicar_pago, crear_acuerdo, registrar_gestion

    tipos = CATALOGOS["gestion_prejudicial"][:6]
    resultados = ["Promesa de pago", "No contesta", "Contactado - sin compromiso", "Mensaje con tercero",
                  "Acepta acuerdo de pago", "Número equivocado o inexistente"]
    etapas = [e[0] for e in ETAPAS_COGEP if e[1] in ("comun", "ejecutivo")]
    for i, op in enumerate(Operacion.query.order_by(Operacion.id)):
        usuario = op.asignado_a
        if not usuario:
            continue
        for k in range(random.randint(1, 4)):
            cuando = datetime.combine(hoy() - timedelta(days=random.randint(0, 20)), datetime.min.time()) \
                + timedelta(hours=random.randint(8, 17))
            if op.tipo_cartera == "judicial":
                op.tipo_proceso = op.tipo_proceso or "ejecutivo"
                registrar_gestion(op, usuario, categoria="judicial", tipo="Actuación procesal",
                                  estado_procesal=etapas[min(len(etapas) - 1, random.randint(1, 9))], fecha=cuando,
                                  observacion="Avance del proceso registrado por el abogado.")
            else:
                res = random.choice(resultados)
                registrar_gestion(op, usuario, categoria="prejudicial", tipo=random.choice(tipos), resultado=res,
                                  fecha=cuando, observacion="Gestión de ejemplo.",
                                  monto_promesa=50 * random.randint(1, 6) if res == "Promesa de pago" else None,
                                  fecha_promesa=hoy() + timedelta(days=random.randint(-10, 10))
                                  if res == "Promesa de pago" else None)
        if i % 4 == 0:
            tipo = "acta" if op.tipo_cartera == "judicial" else "acuerdo"
            crear_acuerdo(op, usuario, tipo, float(op.saldo_total) * 0.8, 100, 6, 30, hoy() - timedelta(days=45), None)
            db.session.flush()
            aplicar_pago(op, 150, hoy() - timedelta(days=10), f"DEMO-{op.id}", "manual", usuario)
    db.session.commit()
    # Segunda carga extrajudicial: algunos bajan su saldo y uno sale de la cartera.
    nuevas = []
    for j, f in enumerate(filas_ext[:-1]):
        g = dict(f)
        g["saldo_capital"] = max(0, int(f["saldo_capital"] * (0.7 if j % 2 == 0 else 1.05)))
        g["dias_mora"] = f["dias_mora"] + (0 if j % 2 == 0 else 30)
        nuevas.append(g)
    from .models import User
    procesar_carga(nuevas, "extrajudicial", User.query.filter_by(rol="admin").first(), origen="demo",
                   archivo="demo segunda carga")
    cargar_gastos_demo()


def cargar_gastos_demo():
    """Gastos judiciales ficticios en los juicios de la demostración (solo si aún no hay ninguno)."""
    from .models import GastoJudicial, Operacion

    if GastoJudicial.query.first():
        return 0
    rnd = random.Random(11)
    ejemplos = [("peritaje", "Peritaje (avalúo del bien)", 180, 450), ("peritaje", "Peritaje (liquidación)", 120, 250),
                ("descerrajamiento", "Descerrajamiento para embargo", 80, 200), ("copias", "Copias certificadas del proceso", 5, 30),
                ("depositario", "Depositario judicial (custodia de bienes)", 100, 400), ("citacion", "Citación al demandado", 10, 40),
                ("publicacion", "Publicación por la prensa", 60, 180), ("certificados", "Certificado del Registro de la Propiedad", 10, 25),
                ("diligencias", "Movilización a diligencia de embargo", 15, 60)]
    n = 0
    for op in Operacion.query.filter(Operacion.tipo_cartera == "judicial").order_by(Operacion.id):
        for tipo, concepto, minimo, maximo in rnd.sample(ejemplos, rnd.randint(2, 5)):
            pendiente = rnd.random() < 0.15
            db.session.add(GastoJudicial(operacion_id=op.id, tipo=tipo, concepto=concepto, reembolsable=False,
                                         valor=rnd.randint(minimo * 100, maximo * 100) / 100,
                                         fecha=hoy() - timedelta(days=rnd.randint(0, 330)), pagado=not pendiente,
                                         fecha_limite=hoy() + timedelta(days=rnd.randint(-2, 20)) if pendiente else None,
                                         usuario_id=op.asignado_a_id))
            n += 1
    db.session.commit()
    return n


def cargar_gracia_demo():
    """Créditos ficticios en meses de gracia (solo si aún no hay ninguno): uno de cada tipo, con distinto avance.
    Completa también el correo institucional ficticio de los usuarios de ejemplo."""
    from .gracia import sumar_meses
    from .importer import procesar_carga
    from .models import Configuracion, Operacion

    if Operacion.query.filter(Operacion.gracia_meses > 0).first():
        return 0
    demo = ("lider1", "jefe.norte", "abogado1", "abogado2", "empresa1", "gestor1", "oficial.norte", "oficial.sur")
    for u in User.query.filter(User.usuario.in_(demo)):
        u.email = u.email or f"{u.usuario}@{DOMINIO_DEMO}"
    casos = [  # nombre, origen, novación, meses de gracia, meses y días transcurridos, solo capital, agencia
        ("NARVAEZ CEVALLOS IRMA", "NOVACION", "SI", 6, 0, 0, False, "Matriz"),
        ("OBANDO REINA CESAR", "RENOVADA", "", 12, 3, 0, False, "Norte"),
        ("PORTILLA CHAVEZ NELLY", "RENOVADA", "", 6, 6, 0, False, "Sur"),
        ("QUIROZ BOLAÑOS HUGO", "REFINANCIAMIENTO", "", 6, 2, 0, True, "Norte"),
        ("ROSERO MAFLA SONIA", "RESTRUCTURACION", "", 9, 5, 12, False, "Matriz"),
        ("SANTACRUZ YEPEZ IVAN", "RENOVADA", "SI", 4, 1, 20, True, "Sur"),
        ("TORO ERAZO GLADYS", "NUEVA", "", 3, 1, 0, False, "Matriz"),
    ]
    rnd = random.Random(24)
    filas = []
    for k, (nombre, origen, novacion, meses, pasados, dias, capital, agencia) in enumerate(casos):
        concesion = sumar_meses(hoy(), -pasados) - timedelta(days=dias)
        primera = sumar_meses(concesion, meses + 1)
        monto = rnd.randint(30, 150) * 100
        filas.append({
            "cedula": f"04{50 + k}{rnd.randint(100000, 999999)}", "nombre": nombre, "numero_operacion": f"OP-{2000 + k}",
            "producto": "Microcrédito", "agencia": agencia, "monto_original": monto, "saldo_capital": monto, "dias_mora": 0,
            "celular": f"09{rnd.randint(10000000, 99999999)}", "email": f"socio{k + 1}@socios.example",
            "fecha_concesion": concesion, "fecha_vencimiento": sumar_meses(primera, 24), "origen_operacion": origen,
            "novacion": novacion, "gracia_meses": meses, "fecha_proximo_pago_capital": primera,
            "fecha_proximo_pago": sumar_meses(concesion, pasados + 1) if capital else primera,
            "valor_cuota": round(monto * 0.012, 2) if capital else round(monto / 20, 2)})
    admin = User.query.filter_by(rol="admin").first()
    c = procesar_carga(filas, "extrajudicial", admin, origen="demo", archivo="demo meses de gracia", retirar=False)
    # En la demostración todo se simula: los avisos quedan activos para ver cómo funcionan.
    db.session.merge(Configuracion(clave="notif_gracia_activa", valor="1"))
    db.session.commit()
    return c.nuevos
