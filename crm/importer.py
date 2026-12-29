"""Carga de cartera y asignación automática.

Se usa igual desde la pantalla (Excel) y desde la API (core financiero).

Reglas de cada carga (por tipo de cartera: judicial o extrajudicial):
  * NUEVO       – la operación no existía: se crea y se asigna automáticamente.
  * CONTINÚA    – ya estaba activa: conserva su responsable y se actualizan saldos.
  * REINGRESO   – había salido en una carga anterior y vuelve: regresa a su
                  responsable anterior si sigue activo; si no, se reasigna.
  * CAMBIO TIPO – estaba en la otra cartera (p. ej. pasa de extrajudicial a
                  judicial): se reasigna a quien recibe ese tipo de cartera.
  * RETIRADO    – estaba activa en ese tipo de cartera y ya no viene en el
                  archivo (pagó, castigo, etc.): se marca como retirada. Su
                  historial se conserva.

Asignación automática de nuevos:
  1. Si el Excel trae la columna `asignar_a` (usuario), se respeta.
  2. Si el socio ya tiene otra operación activa del mismo tipo con un
     responsable, se asigna al mismo (un solo responsable por socio).
  3. Se reparte de forma equilibrada entre los usuarios activos que reciben ese
     tipo de cartera según su peso. Quien tiene agencia (oficiales) solo recibe
     de su agencia; quien no tiene agencia (abogados, empresas) recibe de todas.
     Peso 2 recibe el doble que peso 1.
"""
from collections import defaultdict

from openpyxl import load_workbook
from sqlalchemy import func

from . import gracia, riesgo
from .models import tipo_proceso_de, Carga, CargaDetalle, HistorialAsignacion, Operacion, Socio, User, db
from .utils import a_decimal, a_entero, a_fecha, ahora, auditar, limpiar_cedula, limpiar_texto, normalizar

# Columna estándar -> nombres alternativos aceptados en el Excel del core.
# Para aceptar un encabezado nuevo, basta con agregarlo a la lista.
COLUMNAS = {
    "cedula": ["cedula", "identificacion", "ci", "cedula_socio", "documento", "ruc", "nro_identificacion", "cedula_ruc"],
    "nombre": ["nombre", "nombres", "socio", "nombre_socio", "cliente", "apellidos_y_nombres", "nombres_completos", "nombre_completo"],
    "numero_operacion": ["numero_operacion", "operacion", "nro_operacion", "no_operacion", "num_operacion",
                         "credito", "numero_credito", "nro_credito", "prestamo", "numero_de_operacion"],
    "tipo_cartera": ["tipo_cartera", "cartera", "tipo"],
    "producto": ["producto", "tipo_credito", "linea_credito", "linea"],
    "agencia": ["agencia", "oficina", "sucursal"],
    "monto_original": ["monto_original", "monto", "monto_concedido", "monto_credito", "valor_credito", "monto_desembolsado"],
    "saldo_capital": ["saldo_capital", "capital", "saldo"],
    # Primero lo que el socio debe pagar para ponerse al día (capital, interés, mora y otros atrasados):
    # el "saldo vencido" contable del core vale 0 en los primeros días de mora.
    "saldo_vencido": ["total_atrasado", "valor_atrasado", "total_vencido", "saldo_vencido", "vencido",
                      "capital_vencido", "valor_vencido"],
    "saldo_total": ["saldo_total", "total", "total_adeudado", "deuda_total", "valor_total", "total_a_cancelar",
                    "totala_cancelar", "saldo_a_cancelar"],
    "saldo_interes": ["saldo_interes", "interes", "intereses", "interes_ordinario", "interes_normal", "interes_corriente",
                      "interes_vencido", "total_interes", "interes_por_cobrar", "valor_interes"],
    "saldo_mora": ["interes_mora", "interes_de_mora", "interes_moratorio", "valor_mora", "saldo_mora", "total_mora",
                   "mora_valor", "interes_por_mora", "interes_mora_atrasado"],
    "saldo_otros": ["otros", "otros_rubros", "otros_valores", "otros_cargos", "total_otros", "rubros", "otros_conceptos",
                    "otros_rubros_atrasados"],
    "tipo_garantia": ["tipo_garantia", "tipo_de_garantia", "clase_garantia"],
    "valor_garantia": ["valor_garantia", "valor_de_garantia", "monto_garantia", "avaluo_garantia"],
    "dias_mora": ["dias_mora", "mora", "dias_vencido", "dias_de_mora", "dias_atraso", "dias_mora_capital"],
    "cuotas_vencidas": ["cuotas_vencidas", "cuotas_en_mora", "cuotas_atrasadas", "dividendos_vencidos", "cuotas_cap_atrasado",
                        "cuotas_capital_atrasadas"],
    "calificacion": ["calificacion", "calificacion_riesgo", "calificacion_de_riesgo", "categoria_riesgo",
                     "calif", "calificacion_requerida"],
    # Estado de la cartera del core (VIGENTE / RESOLUCION / VENCIDA / castigo). Si no viene, sale de los días de mora.
    "estado_cartera": ["estado_cartera", "estado_de_cartera", "estado", "situacion_cartera", "condicion_cartera", "castigado", "castigada", "castigo", "cartera_castigada", "fecha_castigo", "saldo_castigada"],
    "fecha_concesion": ["fecha_concesion", "fecha_desembolso", "fecha_otorgamiento", "fecha_liquidacion"],
    "fecha_vencimiento": ["fecha_vencimiento", "vencimiento"],
    "fecha_proximo_pago": ["fecha_proximo_pago", "proximo_pago", "fecha_proxima_cuota", "proxima_cuota",
                           "fecha_proximo_vencimiento"],
    # Novaciones, refinanciamientos y reestructuraciones con meses de gracia (crm/gracia.py)
    "origen_operacion": ["origen_operacion", "origen_colocacion", "origen_credito", "origen_de_la_operacion"],
    "novacion": ["novacion", "es_novacion", "novada", "operacion_novada"],
    "gracia_meses": ["gracia_capital", "meses_gracia", "meses_de_gracia", "periodo_gracia", "periodo_de_gracia", "gracia"],
    "fecha_proximo_pago_capital": ["fecha_proximo_pago_capital", "proximo_pago_capital", "fecha_proxima_cuota_capital"],
    "valor_cuota": ["valor_cuota", "cuota", "valor_proxima_cuota", "valor_dividendo", "dividendo", "cuota_mensual"],
    "telefono": ["telefono", "telefono_domicilio", "telefono_fijo", "fono"],
    "celular": ["celular", "movil", "telefono_celular", "whatsapp"],
    "email": ["email", "correo", "correo_electronico", "mail"],
    "ciudad": ["ciudad", "canton", "ciudad_domicilio", "localidad", "poblacion"],
    "direccion": ["direccion", "direccion_domicilio", "domicilio"],
    "direccion_trabajo": ["direccion_trabajo", "direccion_laboral", "lugar_trabajo"],
    "garante": ["garante", "nombre_garante", "garantes"],
    "cedula_garante": ["cedula_garante", "identificacion_garante"],
    "numero_juicio": ["numero_juicio", "juicio", "nro_juicio", "proceso", "numero_proceso", "numero_de_juicio",
                      "numero_de_proceso", "no_juicio", "nro_proceso", "causa", "numero_causa"],
    "juzgado": ["juzgado", "unidad_judicial", "judicatura"],
    "estado_procesal": ["estado_procesal", "estado_juicio", "etapa_procesal"],
    "tipo_proceso": ["tipo_proceso", "tipo_de_proceso", "procedimiento", "tipo_juicio", "tipo_de_juicio", "via"],
    "asignar_a": ["asignar_a", "responsable", "asignado_a", "usuario_asignado", "abogado", "gestor"],
}
OBLIGATORIAS = ("cedula", "nombre", "numero_operacion")
CAMPOS_OPERACION_DINERO = ("monto_original", "saldo_capital", "saldo_vencido", "saldo_total", "valor_cuota",
                           "saldo_interes", "saldo_mora", "saldo_otros", "valor_garantia")
CAMPOS_SOCIO = ("telefono", "celular", "email", "direccion", "direccion_trabajo", "ciudad")
CAMPOS_OPERACION_TEXTO = ("producto", "agencia", "garante", "numero_juicio", "juzgado", "estado_procesal",
                          "tipo_proceso")

_ALIAS = {alias: canon for canon, alias_list in COLUMNAS.items() for alias in alias_list}
# Si el archivo trae dos columnas para el mismo campo, gana la que está antes en la lista de COLUMNAS.
_RANGO_ALIAS = {alias: i for alias_list in COLUMNAS.values() for i, alias in enumerate(alias_list)}

RESULTADOS = {
    "nuevo": "Nuevo",
    "continua": "Continúa",
    "reingreso": "Reingreso",
    "cambio_tipo": "Cambio de tipo",
    "retirado": "Retirado",
    "excluido": "Excluido (doble asignación)",
    "error": "Error",
    "historico": "Foto histórica",
}


CONTADORES = {"nuevo": "nuevos", "continua": "continuan", "reingreso": "reingresos", "cambio_tipo": "cambios_tipo"}


class CargaError(Exception):
    pass


def leer_excel(archivo, nombre=None, perfil=None):
    """Lee el archivo de cartera (Excel, .xls, CSV/TXT, ancho fijo, .dbf, XML o JSON) y devuelve una lista
    de diccionarios con columnas estándar. `perfil` es el perfil del core guardado por el administrador."""
    from .conectores import FormatoError, aplicar_perfil, leer_tabla

    try:
        filas = leer_tabla(archivo, nombre, perfil)
    except FormatoError as exc:
        raise CargaError(str(exc))
    encabezado, resultado = aplicar_perfil(filas, perfil, _ALIAS, OBLIGATORIAS)
    if not encabezado:
        raise CargaError(
            "No se encontró la fila de encabezados. El archivo debe tener al menos las columnas "
            "Cédula, Nombre y Número de operación (o un perfil del core que diga cómo se llaman). "
            "Descargue la plantilla para ver el formato."
        )
    faltan = [c for c in OBLIGATORIAS if c not in encabezado.values()]
    if faltan:
        raise CargaError("Faltan columnas obligatorias: " + ", ".join(faltan))
    return resultado


# --------------------------------------------------------------------------
# Asignación
# --------------------------------------------------------------------------
class Repartidor:
    """Lleva la cuenta de cuántas operaciones tiene cada usuario y elige al siguiente."""

    def __init__(self, tipo_cartera):
        self.tipo = tipo_cartera
        self.elegibles = (
            User.query.filter(
                User.activo.is_(True),
                User.recibe_cartera.in_([tipo_cartera, "ambas"]),
                User.peso_asignacion > 0,
            )
            .order_by(User.id)
            .all()
        )
        self.ids = {u.id for u in self.elegibles}
        self.activos = {i for (i,) in db.session.query(User.id).filter(User.activo.is_(True))}
        conteo = dict(
            db.session.query(Operacion.asignado_a_id, func.count(Operacion.id))
            .filter(Operacion.estado == "activa", Operacion.tipo_cartera == tipo_cartera)
            .group_by(Operacion.asignado_a_id)
            .all()
        )
        self.carga = defaultdict(int, {k: v for k, v in conteo.items() if k})

    def es_elegible(self, usuario_id):
        return usuario_id in self.ids

    def elegir(self, agencia=None):
        if not self.elegibles:
            return None
        # Usuarios con agencia (p. ej. oficiales de crédito) solo reciben operaciones de su agencia.
        # Usuarios sin agencia (abogados, empresas, gestores generales) reciben de cualquier agencia.
        ag = (agencia or "").strip().lower()
        candidatos = [u for u in self.elegibles if not u.agencia or (ag and u.agencia.strip().lower() == ag)]
        if not candidatos:
            candidatos = self.elegibles
        elegido = min(candidatos, key=lambda u: (self.carga[u.id] / max(u.peso_asignacion or 1, 1), u.id))
        return elegido.id

    def sumar(self, usuario_id, delta=1):
        if usuario_id:
            self.carga[usuario_id] += delta


def asignar(operacion, nuevo_id, motivo, realizado_por=None, causal=None, forma="carga"):
    """Cambia el responsable y deja el registro (quién, cuándo, de quién a quién, causal, forma y saldo).
    El registro no se borra nunca. La primera asignación de un caso lleva la causal «Asignación inicial»."""
    if operacion.asignado_a_id == nuevo_id:
        return
    if operacion.asignado_a_id is None:
        causal = causal or "Asignación inicial"
    db.session.add(
        HistorialAsignacion(
            operacion=operacion,
            anterior_id=operacion.asignado_a_id,
            nuevo_id=nuevo_id,
            motivo=(motivo or "")[:200],
            realizado_por_id=realizado_por.id if realizado_por else None,
            causal=(causal or motivo or "")[:120] or None,
            forma=forma,
            saldo=operacion.saldo_total,
        )
    )
    operacion.asignado_a_id = nuevo_id
    operacion.fecha_asignacion = ahora()


# --------------------------------------------------------------------------
# Proceso principal
# --------------------------------------------------------------------------
DECISIONES_DOBLE = {
    "reasignar": "Pasar al nuevo responsable",
    "ambos": "Mantener a los dos",
    "excluir": "Excluir de esta carga",
}


def dobles_asignaciones(filas, tipo_cartera, solo_usuario=None):
    """Socios que el archivo asigna a un usuario distinto del que ya los tiene en este tipo de cartera.

    Devuelve una lista (una entrada por socio) con el responsable actual, el nuevo y las operaciones
    del archivo. Solo hay doble asignación cuando el archivo fuerza un responsable (carga por usuario o
    columna "Asignar a"); la asignación automática siempre respeta al responsable actual.
    """
    usuarios = {u.id: u for u in User.query.filter_by(activo=True)}
    por_login = {u.usuario.lower(): u for u in usuarios.values()}
    ops_tipo = Operacion.query.filter(Operacion.estado == "activa", Operacion.tipo_cartera == tipo_cartera,
                                      Operacion.asignado_a_id.isnot(None)).all()
    por_numero = {o.numero: o for o in ops_tipo}
    cedulas = dict(db.session.query(Socio.id, Socio.cedula).all())
    del_socio = defaultdict(list)
    for o in ops_tipo:
        del_socio[cedulas.get(o.socio_id)].append(o)
    conflictos = {}
    for i, fila in enumerate(filas, start=1):
        cedula = limpiar_cedula(fila.get("cedula"))
        numero = limpiar_texto(fila.get("numero_operacion"))
        if not cedula or not numero:
            continue
        nuevo = solo_usuario
        if nuevo is None:
            login = limpiar_texto(fila.get("asignar_a"))
            nuevo = por_login.get(login.lower()) if login else None
        if nuevo is None:
            continue
        op = por_numero.get(numero)
        if op is not None:
            principal, actuales = op.asignado_a_id, {op.asignado_a_id, op.corresponsable_id}
        else:
            otras = del_socio.get(cedula) or []
            if not otras:
                continue
            principal = otras[0].asignado_a_id
            actuales = {o.asignado_a_id for o in otras} | {o.corresponsable_id for o in otras}
        if principal not in usuarios or nuevo.id in actuales:
            continue  # responsable inactivo (se reasigna solo) o ya lo tiene
        c = conflictos.setdefault(cedula, {
            "cedula": cedula, "nombre": limpiar_texto(fila.get("nombre")) or "", "actual_id": principal,
            "actual": usuarios[principal], "nuevo_id": nuevo.id, "nuevo": nuevo, "operaciones": [],
            "filas": [],
        })
        c["operaciones"].append(numero)
        c["filas"].append(fila.get("_fila", i))
    return list(conflictos.values())


def texto_decision(conflicto, decision):
    a, n = conflicto["actual"].nombre, conflicto["nuevo"].nombre
    return {
        "reasignar": f"pasa de {a} a {n}; {a} deja de verlo",
        "ambos": f"queda con dos responsables: {a} (principal) y {n} (corresponsable)",
        "excluir": f"excluido de la carga; sigue solo con {a}",
    }[decision]


def procesar_carga(filas, tipo_cartera, usuario=None, origen="excel", archivo=None, retirar=True,
                   solo_usuario=None, decisiones=None, sin_asignar=False):
    """Aplica una carga de cartera. `filas` es una lista de dicts con columnas estándar.

    retirar=False sirve para cargas parciales (solo agrega/actualiza, no retira nada).
    solo_usuario=<User> es la carga por usuario: todas las filas quedan asignadas a ese usuario y,
    si retirar=True, solo se retiran operaciones de ese usuario que no vengan en el archivo.
    decisiones={cédula: "reasignar"|"ambos"|"excluir"} resuelve las dobles asignaciones (ver
    dobles_asignaciones). Un socio con doble asignación sin decisión autorizada se EXCLUYE: nunca
    queda con dos responsables ni cambia de responsable sin que la administración lo apruebe.
    sin_asignar=True deja sin responsable los casos nuevos (salvo que el socio ya tenga uno en este
    tipo de cartera) para que la administración decida después en "Asignar cartera".
    """
    if tipo_cartera not in ("judicial", "extrajudicial"):
        raise CargaError("El tipo de cartera debe ser 'judicial' o 'extrajudicial'.")
    if not filas:
        raise CargaError("El archivo no tiene filas con datos.")

    carga = Carga(usuario_id=usuario.id if usuario else None, origen=origen, archivo=archivo,
                  tipo_cartera=tipo_cartera, total_filas=len(filas),
                  modo="usuario" if solo_usuario else ("completa" if retirar else "parcial"),
                  usuario_destino_id=solo_usuario.id if solo_usuario else None,
                  saldo_total=0, saldo_reducido=0, saldo_retirado=0)
    db.session.add(carga)
    db.session.flush()

    conflictos = {c["cedula"]: c for c in dobles_asignaciones(filas, tipo_cartera, solo_usuario)}
    decisiones = decisiones or {}
    resueltos = set()
    repartidor = Repartidor(tipo_cartera)
    usuarios_por_login = {u.usuario.lower(): u for u in User.query.filter_by(activo=True)}
    socios = {s.cedula: s for s in Socio.query.all()}
    socio_por_id = {s.id: s for s in socios.values()}
    cedula_por_id = {i: s.cedula for i, s in socio_por_id.items()}
    operaciones = {o.numero: o for o in Operacion.query.all()}
    # Casos registrados a mano con número provisional, por socio (se unen con la primera operación
    # nueva que traiga la carga para ese socio).
    provisionales = {}
    for o in operaciones.values():
        if o.provisional:
            provisionales.setdefault(o.socio_id, []).append(o)
    for lista in provisionales.values():
        lista.sort(key=lambda o: (o.tipo_cartera != tipo_cartera, o.id))
    # Responsable actual de cada socio en este tipo de cartera (para no repartir un socio entre varios).
    responsable_socio = {
        cedula_por_id.get(o.socio_id): o.asignado_a_id
        for o in operaciones.values()
        if o.estado == "activa" and o.tipo_cartera == tipo_cartera and o.asignado_a_id
    }
    vistos = set()
    detalles = []
    validas = 0

    for i, fila in enumerate(filas, start=1):
        nro_fila = fila.get("_fila", i)
        cedula = limpiar_cedula(fila.get("cedula"))
        nombre = limpiar_texto(fila.get("nombre"))
        numero = limpiar_texto(fila.get("numero_operacion"))
        det = CargaDetalle(carga_id=carga.id, fila=nro_fila, numero_operacion=numero, cedula=cedula, nombre=nombre)
        detalles.append(det)
        try:
            if not cedula or not nombre or not numero:
                raise ValueError("cédula, nombre y número de operación son obligatorios")
            if numero in vistos:
                raise ValueError("número de operación repetido en el archivo")
            datos = _convertir(fila)
        except ValueError as exc:
            det.resultado, det.mensaje = "error", str(exc)
            carga.errores += 1
            continue
        vistos.add(numero)
        validas += 1

        conflicto = conflictos.get(cedula)
        decision = decisiones.get(cedula, "excluir") if conflicto else None
        if conflicto and decision not in DECISIONES_DOBLE:
            decision = "excluir"
        if decision == "excluir":
            det.resultado = "excluido"
            det.asignado_a_id = conflicto["actual_id"]
            det.mensaje = (f"Ya lo tiene {conflicto['actual'].nombre}; el archivo lo asignaba a "
                           f"{conflicto['nuevo'].nombre}. Se excluyó y quedó sin cambios.")
            carga.excluidos += 1
            if cedula not in resueltos:
                resueltos.add(cedula)
                quien = "la administración" if cedula in decisiones else "el sistema (sin autorización previa)"
                auditar("doble_asignacion", f"Carga #{carga.id}, socio {cedula}: {texto_decision(conflicto, 'excluir')}"
                        f"; decidido por {quien}", usuario)
            continue

        # Socio
        socio = socios.get(cedula)
        if socio is None:
            socio = Socio(cedula=cedula, nombre=nombre)
            db.session.add(socio)
            socios[cedula] = socio
        manual = socio.origen == "manual"
        if not manual or not socio.nombre:
            socio.nombre = nombre
        for campo in CAMPOS_SOCIO:
            # No pisa datos registrados a mano ni los conseguidos por los gestores; solo completa vacíos.
            protegido = manual or socio.fecha_actualizacion_datos
            if datos.get(campo) and (not protegido or not getattr(socio, campo)):
                setattr(socio, campo, datos[campo])
        if datos.get("agencia") and (not manual or not socio.agencia):
            socio.agencia = datos["agencia"]

        # Operación
        op = operaciones.get(numero)
        unido = None
        if op is None and socio.id and provisionales.get(socio.id):
            # Caso registrado a mano: se le pone el número real y se completa con los datos del core.
            op = provisionales[socio.id].pop(0)
            unido = op.numero
            operaciones.pop(op.numero, None)
            op.numero, op.provisional = numero, False
            operaciones[numero] = op
            det.mensaje = f"Socio/cliente registrado a mano ({unido}): se unió con la operación del core y se completaron sus datos"
        if op is None:
            op = Operacion(numero=numero, socio=socio, tipo_cartera=tipo_cartera, estado="activa")
            db.session.add(op)
            operaciones[numero] = op
            resultado = "nuevo"
        elif op.estado == "retirada":
            resultado = "reingreso"
        elif op.tipo_cartera != tipo_cartera:
            resultado = "cambio_tipo"
        else:
            resultado = "continua"
        if socio.id is None or op.socio_id != socio.id:
            op.socio = socio
        anterior_tipo = op.tipo_cartera
        saldo_previo = op.saldo_total if resultado != "nuevo" else None
        mora_previa = op.dias_mora if resultado != "nuevo" else None
        calif_previa = riesgo.de_operacion(op) if resultado != "nuevo" else None
        estado_previo = riesgo.estado_de_operacion(op) if resultado != "nuevo" else None
        op.tipo_cartera = tipo_cartera
        op.estado = "activa"
        op.fecha_retiro = None
        op.ultima_carga_id = carga.id
        for campo, valor in datos.items():
            if campo in CAMPOS_OPERACION_DINERO or campo in CAMPOS_OPERACION_TEXTO or campo in (
                "dias_mora", "cuotas_vencidas", "fecha_concesion", "fecha_vencimiento", "cedula_garante",
                "fecha_proximo_pago", "calificacion", "estado_cartera", "origen_operacion", "novacion", "gracia_meses",
                "fecha_proximo_pago_capital", "tipo_garantia"
            ):
                if valor is None:
                    continue
                # En un caso manual, los textos escritos a mano (juicio, juzgado, producto…) se respetan;
                # saldos y mora siempre se actualizan con el core. Los acuerdos de pago no se tocan.
                if op.origen == "manual" and campo in CAMPOS_OPERACION_TEXTO and getattr(op, campo):
                    continue
                if campo == "tipo_proceso":
                    valor = tipo_proceso_de(valor)
                # N° de juicio y procedimiento ya registrados no se cambian con una carga: se mantienen y se avisa
                # en el detalle de la carga (cambiarlos exige confirmación y motivo en la ficha).
                if campo in ("numero_juicio", "tipo_proceso") and getattr(op, campo) and str(valor).strip() != getattr(op, campo):
                    aviso = f"{'N° de juicio' if campo == 'numero_juicio' else 'Procedimiento'} del archivo «{valor}» distinto del registrado «{getattr(op, campo)}»: se mantuvo el registrado."
                    det.mensaje = (((det.mensaje + " · ") if det.mensaje else "") + aviso)[:300]
                    continue
                setattr(op, campo, valor)
        gracia.actualizar(op)
        if resultado != "nuevo":
            op.saldo_anterior, op.dias_mora_anterior = saldo_previo, mora_previa
        saldo_actual = op.saldo_total or 0
        carga.saldo_total += saldo_actual
        if resultado == "continua" and saldo_previo is not None and saldo_actual < saldo_previo:
            carga.saldo_reducido += saldo_previo - saldo_actual
        det.operacion = op
        det.saldo_total, det.saldo_anterior = saldo_actual, saldo_previo
        det.dias_mora, det.dias_mora_anterior = op.dias_mora, mora_previa
        det.calificacion, det.calificacion_anterior = riesgo.de_operacion(op), calif_previa
        det.estado_cartera, det.estado_cartera_anterior = riesgo.estado_de_operacion(op), estado_previo

        # Asignación
        forzado = datos.get("asignar_a")
        destino = op.asignado_a_id
        motivo = None
        if forzado:
            u = usuarios_por_login.get(forzado.lower())
            if u:
                destino, motivo = u.id, "Asignado en el archivo de carga"
            else:
                det.mensaje = f"usuario '{forzado}' no existe o está inactivo; se asignó automáticamente"
                forzado = None
        if solo_usuario is not None:
            forzado = True
            destino, motivo = solo_usuario.id, "Carga por usuario"
        if forzado and destino == op.corresponsable_id and op.asignado_a_id:
            destino = op.asignado_a_id  # ya es corresponsable autorizado: no se le quita al principal
        if conflicto:
            otras = [o for o in operaciones.values() if o.socio_id == socio.id and o is not op
                     and o.estado == "activa" and o.tipo_cartera == tipo_cartera] if socio.id else []
            nuevo, actual = conflicto["nuevo_id"], conflicto["actual_id"]
            if decision == "ambos":
                destino, motivo = actual, "Doble asignación autorizada por la administración"
                op.corresponsable_id = nuevo
                for o in otras:
                    if o.asignado_a_id == actual:
                        o.corresponsable_id = nuevo
            else:  # reasignar: el socio completo pasa al nuevo responsable
                motivo = "Doble asignación resuelta por la administración: " + texto_decision(conflicto, decision)
                for o in otras:
                    if o.asignado_a_id == actual:
                        asignar(o, nuevo, motivo, usuario, causal="Doble asignación resuelta", forma="doble")
                    if o.corresponsable_id == nuevo:
                        o.corresponsable_id = None
                if op.corresponsable_id == nuevo:
                    op.corresponsable_id = None
            if cedula not in resueltos:
                resueltos.add(cedula)
                carga.dobles += decision == "ambos"
                auditar("doble_asignacion", f"Carga #{carga.id}, socio {cedula}: {texto_decision(conflicto, decision)}",
                        usuario)
            det.mensaje = "Autorizado: " + texto_decision(conflicto, decision)
        if not forzado and sin_asignar and (resultado in ("nuevo", "cambio_tipo")
                                             or not repartidor.es_elegible(destino)):
            destino = _responsable_del_socio(cedula, responsable_socio, repartidor)
            motivo = "Mismo responsable del socio" if destino else "Queda sin asignar: la administración decide"
        elif not forzado:
            if resultado == "nuevo":
                destino = _responsable_del_socio(cedula, responsable_socio, repartidor) or repartidor.elegir(op.agencia)
                motivo = "Asignación automática (nuevo)"
            elif resultado in ("reingreso", "cambio_tipo") or not repartidor.es_elegible(destino):
                if not repartidor.es_elegible(destino):
                    del_socio = _responsable_del_socio(cedula, responsable_socio, repartidor)
                    if del_socio == destino and not repartidor.es_elegible(del_socio):
                        del_socio = None  # el mismo responsable dejó de recibir este tipo de cartera
                    destino = del_socio or repartidor.elegir(op.agencia)
                motivo = {
                    "reingreso": "Reingreso a cartera",
                    "cambio_tipo": f"Pasa de {anterior_tipo} a {tipo_cartera}",
                }.get(resultado, "Responsable anterior inactivo o sin cartera de este tipo")
        if resultado != "continua" or destino != op.asignado_a_id:
            repartidor.sumar(destino)
        if destino != op.asignado_a_id:
            asignar(op, destino, motivo, usuario,
                    causal="Doble asignación resuelta" if conflicto and decision != "ambos" else None)
        if op.asignado_a_id:
            responsable_socio[cedula] = op.asignado_a_id
        det.resultado = resultado
        det.asignado_a_id = op.asignado_a_id
        if op.asignado_a_id is None:
            carga.sin_asignar += 1
            det.mensaje = det.mensaje or ("Sin asignar: pendiente de su decisión en Asignar cartera" if sin_asignar
                                          else "No hay usuarios activos que reciban este tipo de cartera")
        contador = CONTADORES[resultado]
        setattr(carga, contador, getattr(carga, contador) + 1)

    if validas == 0:
        db.session.rollback()
        raise CargaError("Ninguna fila es válida; no se aplicó ningún cambio. Revise el formato del archivo.")

    # Retiros: activas de este tipo que no vinieron en el archivo.
    # El corte diario del core no trae la cartera castigada (viene en otro reporte): un archivo sin castigadas
    # no retira las castigadas, y un reporte que solo trae castigadas no retira la cartera normal.
    trae_castigadas = any(o.estado_cartera == "castigada" for o in operaciones.values() if o.numero in vistos)
    trae_normales = any(o.estado_cartera != "castigada" for o in operaciones.values() if o.numero in vistos)
    if retirar:
        for op in list(operaciones.values()):
            if op.estado == "activa" and op.tipo_cartera == tipo_cartera and op.numero not in vistos:
                if op.origen == "manual" and op.ultima_carga_id is None:
                    continue  # registrado a mano y aún no llega del core: no se retira
                if (op.estado_cartera == "castigada" and not trae_castigadas) or \
                        (op.estado_cartera != "castigada" and not trae_normales):
                    continue
                if solo_usuario is not None and op.asignado_a_id != solo_usuario.id:
                    if op.corresponsable_id == solo_usuario.id:
                        op.corresponsable_id = None  # ya no viene en su cartera: deja de ser corresponsable
                    continue
                if op.corresponsable_id:
                    # El principal ya no lo trae, pero hay un corresponsable autorizado: queda con él.
                    asignar(op, op.corresponsable_id, "El responsable principal ya no lo trae en su carga", usuario,
                           causal="Pasa al corresponsable")
                    op.corresponsable_id = None
                    continue
                op.estado = "retirada"
                op.fecha_retiro = ahora()
                carga.retirados += 1
                carga.saldo_retirado += op.saldo_total or 0
                s = socio_por_id.get(op.socio_id)
                detalles.append(CargaDetalle(
                    carga_id=carga.id, operacion=op, numero_operacion=op.numero, cedula=s.cedula if s else None,
                    nombre=s.nombre if s else None, resultado="retirado", asignado_a_id=op.asignado_a_id,
                    mensaje="No vino en esta carga", saldo_total=0, saldo_anterior=op.saldo_total,
                    dias_mora=op.dias_mora, dias_mora_anterior=op.dias_mora,
                    calificacion=riesgo.de_operacion(op), calificacion_anterior=riesgo.de_operacion(op),
                    estado_cartera=riesgo.estado_de_operacion(op), estado_cartera_anterior=riesgo.estado_de_operacion(op),
                ))

    db.session.add_all(detalles)
    auditar(
        "carga_cartera",
        f"Carga #{carga.id} {tipo_cartera} ({origen}): {carga.nuevos} nuevos, {carga.continuan} continúan, "
        f"{carga.reingresos} reingresos, {carga.cambios_tipo} cambios de tipo, {carga.retirados} retirados, "
        f"{carga.errores} errores, {carga.excluidos} excluidos por doble asignación",
        usuario,
    )
    db.session.commit()
    return carga


def _responsable_del_socio(cedula, responsable_socio, repartidor):
    # El socio sigue con quien ya lo tiene (aunque la administración se lo haya dado fuera de su tipo
    # habitual de cartera): así un socio nunca queda repartido entre dos responsables sin autorización.
    actual = responsable_socio.get(cedula)
    return actual if actual and actual in repartidor.activos else None


def _convertir(fila):
    datos = {}
    for campo in CAMPOS_OPERACION_DINERO:
        if campo in fila:
            datos[campo] = a_decimal(fila.get(campo))
    for campo in ("dias_mora", "cuotas_vencidas", "gracia_meses"):
        if campo in fila:
            datos[campo] = a_entero(fila.get(campo))
    if "origen_operacion" in fila:
        datos["origen_operacion"] = gracia.normalizar_origen(fila.get("origen_operacion"))
    if "novacion" in fila:
        datos["novacion"] = gracia.leer_novacion(fila.get("novacion"))
    for campo in ("fecha_concesion", "fecha_vencimiento", "fecha_proximo_pago", "fecha_proximo_pago_capital"):
        if campo in fila:
            datos[campo] = a_fecha(fila.get(campo))
    for campo in CAMPOS_SOCIO + CAMPOS_OPERACION_TEXTO + ("asignar_a",):
        if campo in fila:
            datos[campo] = limpiar_texto(fila.get(campo))
    if "calificacion" in fila:
        from .riesgo import normalizar_calificacion
        datos["calificacion"] = normalizar_calificacion(fila.get("calificacion"))
    if "tipo_garantia" in fila:
        datos["tipo_garantia"] = riesgo.normalizar_garantia(fila.get("tipo_garantia"))
    if "estado_cartera" in fila:
        # Si el core deja de marcarla (p. ej. se levantó el castigo), se limpia: por eso se guarda también el vacío.
        datos["estado_cartera"] = riesgo.normalizar_estado_cartera(fila.get("estado_cartera")) or ""
    if "cedula_garante" in fila and fila.get("cedula_garante"):
        datos["cedula_garante"] = limpiar_cedula(fila.get("cedula_garante"))
    if datos.get("saldo_total") is None and datos.get("saldo_capital") is not None:
        datos["saldo_total"] = datos["saldo_capital"]
    return datos


# --------------------------------------------------------------------------
# Plan de pagos desde Excel (para actas y acuerdos con cuotas variables)
# --------------------------------------------------------------------------
COLUMNAS_PLAN = {
    "fecha": ["fecha", "fecha_pago", "fecha_de_pago", "vencimiento", "fecha_vencimiento", "fecha_cuota",
              "fecha_de_vencimiento", "fecha_de_la_cuota", "fecha_dividendo"],
    "valor": ["valor", "monto", "cuota", "valor_cuota", "valor_a_pagar", "importe", "pago", "dividendo",
              "valor_dividendo", "cuota_total", "total_cuota", "valor_total_cuota", "total_a_pagar", "valor_pago",
              "monto_cuota", "monto_a_pagar", "cuota_a_pagar", "pago_total", "total_dividendo"],
    "descripcion": ["descripcion", "concepto", "detalle", "tipo", "observacion"],
}
_ALIAS_PLAN = {a: c for c, lista in COLUMNAS_PLAN.items() for a in lista}


def leer_plan_excel(archivo):
    """Lee un Excel con columnas Fecha y Valor (y opcional Descripción). Devuelve [(fecha, valor, desc)]."""
    try:
        wb = load_workbook(archivo, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"No se pudo leer el Excel del plan de pagos ({exc}).")
    filas = list(wb.worksheets[0].iter_rows(values_only=True))
    wb.close()
    for idx, fila in enumerate(filas[:10]):
        mapa, usados = {}, set()
        for i, c in enumerate(fila or []):
            campo = _ALIAS_PLAN.get(normalizar(c))
            if campo and campo not in usados:  # si hay dos columnas parecidas, vale la primera
                mapa[i] = campo
                usados.add(campo)
        if "fecha" in mapa.values() and "valor" in mapa.values():
            break
    else:
        raise ValueError("No se encontraron las columnas de fecha y valor. La tabla debe tener una columna "
                         "'Fecha' (o 'Fecha de pago', 'Vencimiento') y otra 'Valor' (o 'Cuota', 'Dividendo', "
                         "'Total a pagar').")
    plan = []
    for n, fila in enumerate(filas[idx + 1:], start=idx + 2):
        d = {mapa[i]: v for i, v in enumerate(fila) if mapa.get(i)}
        if all(v in (None, "") for v in d.values()):
            continue
        if d.get("fecha") in (None, ""):
            continue  # fila de totales o de notas de la tabla simulada
        try:
            fecha = a_fecha(d.get("fecha"))
            valor = a_decimal(d.get("valor"))
        except ValueError as exc:
            raise ValueError(f"Fila {n} del plan: {exc}")
        if not valor:
            continue
        desc = limpiar_texto(d.get("descripcion")) or "Cuota"
        if "abono" in desc.lower():
            desc = "Abono extraordinario"
        elif "entrada" in desc.lower() or "inicial" in desc.lower():
            desc = "Entrada"
        else:
            desc = "Cuota"
        plan.append((fecha, valor, desc))
    return plan
