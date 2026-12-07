"""Catálogos iniciales y datos de demostración."""
import random
from datetime import timedelta

from .models import Catalogo, User, db
from .utils import hoy

CATALOGOS = {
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
    "estado_procesal": [
        "Preparación de demanda", "Demanda presentada", "Demanda calificada", "Citación en curso",
        "Citado", "Contestación / excepciones", "Audiencia única convocada", "Audiencia realizada",
        "Sentencia", "Mandamiento de ejecución", "Embargo", "Avalúo", "Remate", "Adjudicación",
        "Suspendido por acuerdo", "Terminado por pago", "Archivado",
    ],
    "tipo_documento": [
        "Demanda", "Providencia / auto", "Razón de citación", "Sentencia", "Acuerdo de pago firmado",
        "Acta transaccional", "Comprobante de pago", "Pagaré", "Notificación", "Fotografía de visita",
        "Cédula", "Otro",
    ],
}


def cargar_catalogos():
    """Crea los valores iniciales solo si el grupo está vacío (no pisa los cambios del administrador)."""
    db.create_all()
    for grupo, valores in CATALOGOS.items():
        if Catalogo.query.filter_by(grupo=grupo).count() == 0:
            for i, v in enumerate(valores):
                db.session.add(Catalogo(grupo=grupo, valor=v, orden=i))
    db.session.commit()


def cargar_demo():
    """Usuarios y cartera ficticia para probar. Clave de todos los usuarios demo: demo12345"""
    from .importer import procesar_carga

    if User.query.filter_by(usuario="supervisor1").first():
        return "Los datos de demostración ya existen."
    agencias = ["Matriz", "Norte", "Sur"]
    usuarios = [
        ("supervisor1", "Supervisor Demo", "supervisor", None, "ninguna"),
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
                 debe_cambiar_clave=False)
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
    return (f"Demo lista: {len(usuarios)} usuarios (clave demo12345), "
            f"{c1.nuevos} operaciones extrajudiciales y {c2.nuevos} judiciales.")
