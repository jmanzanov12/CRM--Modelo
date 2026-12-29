"""Modelo de datos del CRM (tablas de la base de datos).

Cada clase es una tabla. Para agregar un campo nuevo:
1. Agréguelo aquí como `db.Column(...)`.
2. Ejecute `flask --app app actualizar-db` (agrega columnas nuevas sin borrar datos).
3. Muéstrelo en la plantilla HTML que corresponda (carpeta crm/templates).
"""
import hashlib
import secrets
from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash
import sqlalchemy as sa
import sqlalchemy.orm  # noqa: F401  (sa.orm.Session para el candado del historial)
from sqlalchemy.ext.hybrid import hybrid_property

from .utils import ahora, hoy

db = SQLAlchemy()

# --------------------------------------------------------------------------
# Roles
# --------------------------------------------------------------------------
ROLES = {
    "admin": "Administrador",
    "lider": "Líder",
    "jefe_agencia": "Jefe de agencia",
    "abogado": "Abogado",
    "empresa": "Empresa de cobranza",
    "gestor": "Gestor de cobranza",
    "oficial": "Oficial de crédito",
}
# Roles que ven toda la cartera.
ROLES_VEN_TODO = {"admin", "lider"}
# Roles que pueden recibir cartera asignada y su tipo por defecto.
CARTERA_POR_DEFECTO = {
    "abogado": "judicial",
    "empresa": "extrajudicial",
    "gestor": "extrajudicial",
    "oficial": "extrajudicial",
}
TIPOS_CARTERA = {"judicial": "Judicial", "extrajudicial": "Extrajudicial"}
FORMALIDADES = {"formal": "Formal (escrito y firmado)", "verbal": "Verbal", "sin_clasificar": "Sin clasificar"}
RECIBE_CARTERA = {"ninguna": "No recibe", "judicial": "Judicial", "extrajudicial": "Extrajudicial", "ambas": "Ambas"}


class User(UserMixin, db.Model):
    __tablename__ = "usuarios"
    id = db.Column(db.Integer, primary_key=True)
    usuario = db.Column(db.String(60), unique=True, nullable=False, index=True)
    nombre = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(150))
    telefono = db.Column(db.String(40))
    password_hash = db.Column(db.String(255), nullable=False)
    rol = db.Column(db.String(20), nullable=False, default="gestor")
    agencia = db.Column(db.String(100))
    # Qué tipo de cartera recibe en la asignación automática.
    recibe_cartera = db.Column(db.String(15), default="ninguna")
    # Peso para repartir: 2 recibe el doble que 1. 0 no recibe nuevas.
    peso_asignacion = db.Column(db.Integer, default=1)
    activo = db.Column(db.Boolean, default=True)
    debe_cambiar_clave = db.Column(db.Boolean, default=True)
    creado = db.Column(db.DateTime, default=ahora)
    ultimo_ingreso = db.Column(db.DateTime)
    intentos_fallidos = db.Column(db.Integer, default=0)
    bloqueado_hasta = db.Column(db.DateTime)
    # Doble factor (código de 6 dígitos de una app autenticadora, RFC 6238)
    doble_factor = db.Column(db.Boolean, default=False)
    totp_secreto = db.Column(db.String(64))
    totp_ultimo_paso = db.Column(db.Integer)  # evita reutilizar el mismo código
    honorario_porcentaje = db.Column(db.Numeric(5, 2))  # sin uso (se dejó para no alterar bases existentes)
    # Seguimiento en línea (solo si la administración lo activa para este usuario): mientras su jornada está
    # iniciada, el celular envía su ubicación cada pocos minutos y la administración la ve en un mapa.
    seguimiento_en_linea = db.Column(db.Boolean, default=False)
    jornada_desde = db.Column(db.DateTime)  # jornada iniciada (None = no comparte ubicación)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def rol_nombre(self):
        return ROLES.get(self.rol, self.rol)

    @property
    def ve_todo(self):
        return self.rol in ROLES_VEN_TODO

    def tiene_rol(self, *roles):
        return self.rol in roles

    def is_active(self):  # Flask-Login: usuarios inactivos no pueden entrar
        return bool(self.activo)

    def __repr__(self):
        return f"<User {self.usuario}>"


# --------------------------------------------------------------------------
# Cartera
# --------------------------------------------------------------------------
class Socio(db.Model):
    __tablename__ = "socios"
    id = db.Column(db.Integer, primary_key=True)
    cedula = db.Column(db.String(20), unique=True, nullable=False, index=True)
    nombre = db.Column(db.String(200), nullable=False, index=True)
    telefono = db.Column(db.String(60))
    celular = db.Column(db.String(60))
    email = db.Column(db.String(150))
    direccion = db.Column(db.String(300))
    direccion_trabajo = db.Column(db.String(300))
    agencia = db.Column(db.String(100))
    ciudad = db.Column(db.String(100), index=True)
    # Fecha en que un usuario registró datos de contacto nuevos. Desde entonces las cargas
    # del core ya no sobrescriben el contacto, para no perder la información conseguida.
    fecha_actualizacion_datos = db.Column(db.DateTime)
    # Medios por los que el socio pidió no ser contactado (llamada,mensaje,correo,visita,escrito)
    no_contactar = db.Column(db.String(100))
    # A qué dato se envían las notificaciones automáticas, elegido en la ficha (vacío = el principal).
    aviso_correo = db.Column(db.String(150))
    aviso_celular = db.Column(db.String(60))  # WhatsApp y SMS
    aviso_llamada = db.Column(db.String(60))  # llamada con bot
    # "manual" = registrado a mano (p. ej. vino a la oficina y no estaba en la base). Cuando luego llega
    # en una carga masiva, la carga solo completa los datos que faltan y no cambia lo registrado a mano.
    origen = db.Column(db.String(10), default="carga")  # carga | manual
    # Georreferencia del domicilio y del trabajo, tomada en una visita (GPS del celular) o puesta a mano.
    domicilio_lat = db.Column(db.Float)
    domicilio_lng = db.Column(db.Float)
    trabajo_lat = db.Column(db.Float)
    trabajo_lng = db.Column(db.Float)
    fecha_georreferencia = db.Column(db.DateTime)
    creado = db.Column(db.DateTime, default=ahora)
    actualizado = db.Column(db.DateTime, default=ahora, onupdate=ahora)

    operaciones = db.relationship("Operacion", back_populates="socio", lazy="dynamic")

    @property
    def acuerdo_vigente(self):
        return (
            Acuerdo.query.filter_by(socio_id=self.id, estado="vigente")
            .order_by(Acuerdo.fecha.desc())
            .first()
        )


class Operacion(db.Model):
    """Un crédito en cobranza. Se identifica por su número de operación del core."""

    __tablename__ = "operaciones"
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.String(50), unique=True, nullable=False, index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    tipo_cartera = db.Column(db.String(15), nullable=False, default="extrajudicial", index=True)
    producto = db.Column(db.String(100))
    agencia = db.Column(db.String(100), index=True)
    monto_original = db.Column(db.Numeric(14, 2), default=0)
    saldo_capital = db.Column(db.Numeric(14, 2), default=0)
    saldo_vencido = db.Column(db.Numeric(14, 2), default=0)
    saldo_total = db.Column(db.Numeric(14, 2), default=0)
    # Desglose de la deuda que envía el core (para cruzar en Excel): interés, interés de mora y otros rubros
    saldo_interes = db.Column(db.Numeric(14, 2))
    saldo_mora = db.Column(db.Numeric(14, 2))
    saldo_otros = db.Column(db.Numeric(14, 2))
    dias_mora = db.Column(db.Integer, default=0)
    # Valores de la carga anterior: permiten ver si el socio pagó (bajó el saldo) o empeoró.
    saldo_anterior = db.Column(db.Numeric(14, 2))
    dias_mora_anterior = db.Column(db.Integer)
    cuotas_vencidas = db.Column(db.Integer)
    # Para cartera preventiva y temprana (vienen del core): próxima fecha de pago y valor de la cuota
    fecha_proximo_pago = db.Column(db.Date, index=True)
    valor_cuota = db.Column(db.Numeric(14, 2))
    fecha_concesion = db.Column(db.Date)
    fecha_vencimiento = db.Column(db.Date)
    # Novaciones, refinanciamientos y reestructuraciones con meses de gracia (ver crm/gracia.py)
    origen_operacion = db.Column(db.String(20))  # nueva | renovada | novacion | refinanciamiento | reestructuracion
    novacion = db.Column(db.Boolean)  # lo dice el archivo o lo confirma la administración (None = sin dato)
    gracia_meses = db.Column(db.Integer)
    fecha_proximo_pago_capital = db.Column(db.Date)
    # Primera cuota después de la gracia. Queda fija al llegar: el core sigue moviendo su «próximo pago».
    gracia_primera_cuota = db.Column(db.Date, index=True)
    garante = db.Column(db.String(200))
    cedula_garante = db.Column(db.String(20))
    # Datos judiciales
    numero_juicio = db.Column(db.String(60))
    juzgado = db.Column(db.String(150))
    estado_procesal = db.Column(db.String(100))
    fecha_estado_procesal = db.Column(db.Date)
    tipo_proceso = db.Column(db.String(20))  # ver TIPOS_PROCESO
    # Calificación de riesgo enviada por el core (A1…E). Si no viene, se calcula (ver crm/riesgo.py).
    calificacion = db.Column(db.String(3))
    # Garantía, si el core la envía: reduce la provisión que calcula el CRM (ver crm/riesgo.py).
    tipo_garantia = db.Column(db.String(20))  # hipotecaria | autoliquidable (vacío = otra o sin dato)
    valor_garantia = db.Column(db.Numeric(14, 2))
    # Estado que marca el core: «resolucion», «vencida» o «castigada» (VIGENTE no se guarda). Si no viene, el estado de la cartera
    # (preventiva, vigente, en resolución, vencida) se calcula con los días de mora (ver crm/riesgo.py).
    estado_cartera = db.Column(db.String(12))
    # Control de cartera
    estado = db.Column(db.String(15), default="activa", index=True)  # activa | retirada
    asignado_a_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), index=True)
    fecha_asignacion = db.Column(db.DateTime)
    # Segundo responsable, solo si la administración autorizó la doble asignación al cargar.
    corresponsable_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), index=True)
    ultima_carga_id = db.Column(db.Integer, db.ForeignKey("cargas.id"))
    fecha_retiro = db.Column(db.DateTime)
    ultima_gestion = db.Column(db.DateTime, index=True)
    origen = db.Column(db.String(10), default="carga")  # carga | manual
    # Número provisional puesto por el sistema (caso registrado a mano sin número del core). La primera
    # carga que traiga una operación nueva de ese socio la reemplaza por el número real.
    provisional = db.Column(db.Boolean, default=False)
    creado = db.Column(db.DateTime, default=ahora)

    socio = db.relationship("Socio", back_populates="operaciones")
    asignado_a = db.relationship("User", foreign_keys=[asignado_a_id])
    corresponsable = db.relationship("User", foreign_keys=[corresponsable_id])

    @property
    def tipo_nombre(self):
        return TIPOS_CARTERA.get(self.tipo_cartera, self.tipo_cartera)

    @property
    def calificacion_riesgo(self):
        from .riesgo import de_operacion
        return de_operacion(self)

    @property
    def acuerdo_vigente(self):
        return Acuerdo.query.filter_by(operacion_id=self.id, estado="vigente").order_by(Acuerdo.id.desc()).first()

    @property
    def variacion_saldo(self):
        """Negativo = el saldo bajó desde la carga anterior (pagó)."""
        if self.saldo_anterior is None or self.saldo_total is None:
            return None
        return self.saldo_total - self.saldo_anterior


class Carga(db.Model):
    """Cada vez que se sube un Excel de cartera (o llega por API)."""

    __tablename__ = "cargas"
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.DateTime, default=ahora)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    origen = db.Column(db.String(20), default="excel")  # excel | api
    archivo = db.Column(db.String(255))
    tipo_cartera = db.Column(db.String(15))
    total_filas = db.Column(db.Integer, default=0)
    nuevos = db.Column(db.Integer, default=0)
    continuan = db.Column(db.Integer, default=0)
    reingresos = db.Column(db.Integer, default=0)
    cambios_tipo = db.Column(db.Integer, default=0)
    retirados = db.Column(db.Integer, default=0)
    errores = db.Column(db.Integer, default=0)
    sin_asignar = db.Column(db.Integer, default=0)
    excluidos = db.Column(db.Integer, default=0)  # dobles asignaciones excluidas por la administración
    dobles = db.Column(db.Integer, default=0)  # dobles asignaciones autorizadas (dos responsables)
    modo = db.Column(db.String(15), default="completa")  # completa | parcial | usuario
    usuario_destino_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))  # carga por usuario
    saldo_total = db.Column(db.Numeric(16, 2), default=0)  # saldo de las operaciones cargadas
    saldo_reducido = db.Column(db.Numeric(16, 2), default=0)  # bajas de saldo en operaciones que continúan
    saldo_retirado = db.Column(db.Numeric(16, 2), default=0)  # saldo de las operaciones que salieron

    usuario = db.relationship("User", foreign_keys=[usuario_id])
    usuario_destino = db.relationship("User", foreign_keys=[usuario_destino_id])
    detalles = db.relationship("CargaDetalle", back_populates="carga", lazy="dynamic")

    @property
    def modo_nombre(self):
        return {"completa": "Completa", "parcial": "Parcial", "usuario": "Por usuario",
                "historica": "Histórica (solo foto)"}.get(self.modo, self.modo)


class CargaDetalle(db.Model):
    __tablename__ = "cargas_detalle"
    id = db.Column(db.Integer, primary_key=True)
    carga_id = db.Column(db.Integer, db.ForeignKey("cargas.id"), index=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), index=True)
    fila = db.Column(db.Integer)
    numero_operacion = db.Column(db.String(50))
    cedula = db.Column(db.String(20))
    nombre = db.Column(db.String(200))
    resultado = db.Column(db.String(20))  # nuevo | continua | reingreso | cambio_tipo | retirado | error
    asignado_a_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    mensaje = db.Column(db.String(300))
    # Foto de la operación en esta carga (base de los indicadores de recuperación).
    saldo_total = db.Column(db.Numeric(14, 2))
    saldo_anterior = db.Column(db.Numeric(14, 2))
    dias_mora = db.Column(db.Integer)
    dias_mora_anterior = db.Column(db.Integer)
    # Calificación de riesgo en este corte y en el corte anterior (del core o calculada): son la base del
    # evolutivo de cada socio y de la matriz de transición entre calificaciones.
    calificacion = db.Column(db.String(3))
    calificacion_anterior = db.Column(db.String(3))
    # Estado de la cartera en este corte y en el anterior (preventiva … castigada): base del «cómo se movió».
    estado_cartera = db.Column(db.String(12))
    estado_cartera_anterior = db.Column(db.String(12))

    carga = db.relationship("Carga", back_populates="detalles")
    operacion = db.relationship("Operacion")
    asignado_a = db.relationship("User")


class HistorialAsignacion(db.Model):
    __tablename__ = "historial_asignacion"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), index=True)
    fecha = db.Column(db.DateTime, default=ahora)
    anterior_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    nuevo_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    motivo = db.Column(db.String(200))
    realizado_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    # Causal de la reasignación (lista «Causales de reasignación»; obligatoria cuando una persona reasigna).
    causal = db.Column(db.String(120), index=True)
    # Cómo se hizo: carga | asignacion | manual | lote | redistribucion | registro | doble (ver FORMAS_ASIGNACION).
    forma = db.Column(db.String(20))
    # Saldo total de la operación en el momento del cambio: base de «cuánto se recuperó después».
    saldo = db.Column(db.Numeric(14, 2))

    operacion = db.relationship("Operacion")
    anterior = db.relationship("User", foreign_keys=[anterior_id])
    nuevo = db.relationship("User", foreign_keys=[nuevo_id])
    realizado_por = db.relationship("User", foreign_keys=[realizado_por_id])

    @property
    def es_reasignacion(self):
        """Pasa de un responsable a otro (la primera asignación de un caso no es reasignación)."""
        return self.anterior_id is not None and self.nuevo_id is not None

    @property
    def forma_nombre(self):
        return FORMAS_ASIGNACION.get(self.forma or "", "Registrada antes del control de causales")

    @property
    def causal_txt(self):
        return self.causal or ("Asignación inicial" if not self.anterior_id else "Sin causal (registro antiguo)")


FORMAS_ASIGNACION = {
    "carga": "Carga de cartera (automática)",
    "asignacion": "Asignar cartera (sin responsable)",
    "manual": "Reasignación individual",
    "lote": "Reasignación en lote",
    "redistribucion": "Redistribución al desactivar un usuario",
    "registro": "Registro manual del socio",
    "doble": "Doble asignación resuelta por la administración",
}
CAUSAL_OTRA = "Otra (detallar)"
CAUSALES_REASIGNACION = [
    "Renuncia del abogado o usuario", "Terminación del contrato", "Desactivación del usuario",
    "Redistribución de carga de trabajo", "Bajo desempeño o falta de gestión", "Conflicto de interés",
    "Pedido del socio", "Paso de extrajudicial a judicial", "Error de carga o de asignación",
    "Disposición de gerencia o jefatura", CAUSAL_OTRA,
]


# --------------------------------------------------------------------------
# Gestiones, acuerdos, pagos, documentos
# --------------------------------------------------------------------------
class Gestion(db.Model):
    """Registro de una gestión. No se edita ni se borra: queda como historial."""

    __tablename__ = "gestiones"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False, index=True)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    categoria = db.Column(db.String(15), default="prejudicial")  # prejudicial | judicial
    tipo = db.Column(db.String(80), nullable=False)
    resultado = db.Column(db.String(100))
    estado_procesal = db.Column(db.String(100))
    contacto = db.Column(db.String(150))  # teléfono/dirección/persona contactada
    observacion = db.Column(db.Text)
    monto_promesa = db.Column(db.Numeric(14, 2))
    fecha_promesa = db.Column(db.Date)
    fecha_proxima_accion = db.Column(db.Date, index=True)
    proxima_accion = db.Column(db.String(200))
    # Ubicación GPS tomada desde el celular en visitas de campo
    latitud = db.Column(db.Float)
    longitud = db.Column(db.Float)
    origen = db.Column(db.String(20))  # web | movil | api
    # Cumplimiento normativo (LODC art. 49, norma SPDP 2026): medio, con quién se habló, hora real del
    # contacto y, si se registró pese a una observación, cuál fue y su justificación.
    medio = db.Column(db.String(15), index=True)  # ver cumplimiento.MEDIOS
    interlocutor = db.Column(db.String(15))  # ver cumplimiento.INTERLOCUTORES
    fecha_contacto = db.Column(db.DateTime)
    cumplimiento = db.Column(db.String(600))
    # Gestión judicial que impulsa el proceso (cuenta para el plazo de abandono, COGEP arts. 245-246)
    impulso = db.Column(db.Boolean)

    @property
    def mapa_url(self):
        if self.latitud is None or self.longitud is None:
            return None
        return f"https://www.google.com/maps?q={self.latitud:.6f},{self.longitud:.6f}"

    # Las automáticas las envía el CRM a nombre del responsable del socio. Un aviso que una persona envía desde la
    # ficha también queda con origen «automatico», pero sin esta frase: cuenta como hecho por una persona.
    FRASE_AUTOMATICA = "Enviado automáticamente por el CRM."

    @hybrid_property
    def automatica(self):
        return self.origen == "automatico" and (self.observacion or "").startswith(self.FRASE_AUTOMATICA)

    @automatica.inplace.expression
    @classmethod
    def _automatica_sql(cls):
        return db.and_(db.func.coalesce(cls.origen, "") == "automatico",
                       db.func.coalesce(cls.observacion, "").like(cls.FRASE_AUTOMATICA + "%"))

    @property
    def realizada_por(self):
        return "Automática (CRM)" if self.automatica else "Persona"

    operacion = db.relationship("Operacion")
    socio = db.relationship("Socio")
    usuario = db.relationship("User")


class Acuerdo(db.Model):
    """Acuerdo de pago o acta transaccional."""

    __tablename__ = "acuerdos"
    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(20), default="acuerdo")  # acuerdo | acta
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False)
    fecha = db.Column(db.Date, default=hoy)
    monto_total = db.Column(db.Numeric(14, 2), nullable=False)
    cuota_inicial = db.Column(db.Numeric(14, 2), default=0)
    numero_cuotas = db.Column(db.Integer, default=1)
    frecuencia_dias = db.Column(db.Integer, default=30)
    fecha_primera_cuota = db.Column(db.Date)
    estado = db.Column(db.String(15), default="vigente", index=True)  # vigente | cumplido | incumplido | anulado
    observacion = db.Column(db.Text)
    creado = db.Column(db.DateTime, default=ahora)
    reclamo_id = db.Column(db.Integer, db.ForeignKey("reclamos.id"), index=True)  # acuerdo derivado de un reclamo
    # Lo que se debía al firmar y lo que se perdonó. Las cargas del core NO cambian estos valores.
    deuda_original = db.Column(db.Numeric(14, 2))
    valor_condonado = db.Column(db.Numeric(14, 2))
    motivo_condonacion = db.Column(db.String(300))
    # formal (escrito y firmado) | verbal (pactado de palabra: llamada, visita…). El acta siempre es formal.
    formalidad = db.Column(db.String(10), index=True)

    operacion = db.relationship("Operacion")
    socio = db.relationship("Socio")
    usuario = db.relationship("User")
    reclamo = db.relationship("Reclamo")
    cuotas = db.relationship(
        "CuotaAcuerdo", back_populates="acuerdo",
        order_by="(CuotaAcuerdo.fecha_vencimiento, CuotaAcuerdo.numero)", cascade="all, delete-orphan"
    )

    @property
    def tipo_nombre(self):
        return "Acta transaccional" if self.tipo == "acta" else "Acuerdo de pago"

    @property
    def formalidad_efectiva(self):
        return "formal" if self.tipo == "acta" else (self.formalidad or "sin_clasificar")

    @property
    def formalidad_nombre(self):
        return FORMALIDADES.get(self.formalidad_efectiva, "Sin clasificar")

    @property
    def total_pagado(self):
        return sum((c.monto_pagado or 0) for c in self.cuotas)

    @property
    def saldo(self):
        return (self.monto_total or 0) - self.total_pagado

    @property
    def cuotas_vencidas(self):
        h = hoy()
        return [c for c in self.cuotas if not c.pagada and c.fecha_vencimiento < h]

    @property
    def proxima_cuota(self):
        for c in self.cuotas:
            if not c.pagada:
                return c
        return None


class CuotaAcuerdo(db.Model):
    __tablename__ = "cuotas_acuerdo"
    id = db.Column(db.Integer, primary_key=True)
    acuerdo_id = db.Column(db.Integer, db.ForeignKey("acuerdos.id"), index=True)
    numero = db.Column(db.Integer)  # 0 = cuota inicial
    descripcion = db.Column(db.String(80))  # Cuota, Entrada, Abono extraordinario…
    fecha_vencimiento = db.Column(db.Date, index=True)
    monto = db.Column(db.Numeric(14, 2))
    monto_pagado = db.Column(db.Numeric(14, 2), default=0)
    fecha_pago = db.Column(db.Date)

    acuerdo = db.relationship("Acuerdo", back_populates="cuotas")

    @property
    def pagada(self):
        return (self.monto_pagado or 0) >= (self.monto or 0)

    @property
    def pendiente(self):
        return max((self.monto or 0) - (self.monto_pagado or 0), 0)

    @property
    def nombre(self):
        if self.descripcion:
            return f"Cuota {self.numero}" if self.descripcion == "Cuota" else self.descripcion
        return "Entrada" if self.numero == 0 else f"Cuota {self.numero}"


class Pago(db.Model):
    """Pagos registrados a mano o informados por el core financiero."""

    __tablename__ = "pagos"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), index=True)
    acuerdo_id = db.Column(db.Integer, db.ForeignKey("acuerdos.id"))
    fecha = db.Column(db.Date, default=hoy)
    monto = db.Column(db.Numeric(14, 2), nullable=False)
    origen = db.Column(db.String(20), default="manual")  # manual | core
    referencia = db.Column(db.String(100))
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    # Responsable del caso cuando entró el pago (para honorarios y metas)
    responsable_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), index=True)
    # Foto del riesgo el día del pago: en qué calificación y con cuántos días de mora pagó.
    calificacion = db.Column(db.String(3), index=True)
    dias_mora = db.Column(db.Integer)
    creado = db.Column(db.DateTime, default=ahora)

    operacion = db.relationship("Operacion")
    usuario = db.relationship("User", foreign_keys=[usuario_id])
    responsable = db.relationship("User", foreign_keys=[responsable_id])


class Documento(db.Model):
    __tablename__ = "documentos"
    id = db.Column(db.Integer, primary_key=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"))
    acuerdo_id = db.Column(db.Integer, db.ForeignKey("acuerdos.id"))
    reclamo_id = db.Column(db.Integer, db.ForeignKey("reclamos.id"), index=True)  # documento de un reclamo
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    tipo = db.Column(db.String(80))
    descripcion = db.Column(db.String(300))
    nombre_original = db.Column(db.String(255))
    archivo = db.Column(db.String(255))  # nombre interno en la carpeta de documentos
    tamano = db.Column(db.Integer)
    fecha = db.Column(db.DateTime, default=ahora)
    origen = db.Column(db.String(10))  # movil | web | generado (desde un modelo)
    # Dónde se tomó la foto o se cargó el documento (GPS del celular)
    latitud = db.Column(db.Float)
    longitud = db.Column(db.Float)
    # Firma electrónica (solo PDF): sin_firma | valida | integra | invalida | error. Ver crm/firmas.py
    firma_estado = db.Column(db.String(15))
    firma_detalle = db.Column(db.Text)  # JSON con firmantes, emisor, fechas y observaciones
    firma_revisada = db.Column(db.DateTime)
    # Firma física (manuscrita): soporte declarado por quien carga (original, copia simple, copia certificada),
    # cómo se capturó (foto, escaneo, archivo digital; se detecta de los datos del archivo) y el análisis de
    # la tinta (indicio de original o copia). Ver crm/imagenes.py
    firma_fisica = db.Column(db.Boolean)
    soporte = db.Column(db.String(20))
    captura = db.Column(db.String(15))
    analisis = db.Column(db.Text)
    # Texto del documento (Word, PDF, o leído de fotos y escaneos con OCR) para leerlo y buscarlo. Ver crm/lector.py
    texto = db.Column(db.Text)
    texto_metodo = db.Column(db.String(10))  # word | pdf | ocr | excel | texto | correo | '' (sin texto)
    texto_leido = db.Column(db.DateTime)
    # Documento de sustento de un alivio financiero (solicitud física o electrónica, aceptación, tabla nueva…)
    alivio_id = db.Column(db.Integer, db.ForeignKey("alivios.id"), index=True)

    operacion = db.relationship("Operacion")
    usuario = db.relationship("User")
    socio = db.relationship("Socio")

    @property
    def extension(self):
        nombre = (self.archivo or self.nombre_original or "").lower()
        return nombre.rsplit(".", 1)[-1] if "." in nombre else ""

    @property
    def mapa_url(self):
        if self.latitud is None or self.longitud is None:
            return None
        return f"https://www.google.com/maps?q={self.latitud:.6f},{self.longitud:.6f}"

    @property
    def analisis_firma(self):
        import json

        try:
            return json.loads(self.analisis or "{}")
        except ValueError:
            return {}

    @property
    def causal(self):
        return self.tipo or "Sin clasificar"

    @property
    def es_imagen(self):
        return (self.nombre_original or "").lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".heic"))

    @property
    def es_pdf(self):
        return (self.nombre_original or "").lower().endswith(".pdf")

    @property
    def firmas(self):
        import json

        try:
            return json.loads(self.firma_detalle or "{}")
        except ValueError:
            return {}


# --------------------------------------------------------------------------
# Alivios financieros (diferimiento de cuotas, refinanciamiento, reestructuración…)
# --------------------------------------------------------------------------
TIPOS_ALIVIO = {
    "diferimiento_nino": "Diferimiento extraordinario El Niño (Res. JPRFM-2026-051-F)",
    "diferimiento": "Diferimiento de cuotas (otra norma o política interna)",
    "refinanciamiento": "Refinanciamiento",
    "reestructuracion": "Reestructuración",
    "novacion": "Novación",
    "otro": "Otro alivio financiero",
}
ORIGENES_ALIVIO = {"socio": "A pedido del socio", "entidad": "Iniciativa de la entidad, con aceptación expresa del socio"}
MEDIOS_SOLICITUD = {"fisica": "Física (papel firmado)", "electronica": "Electrónica (correo, web, app o firma electrónica)"}
ESTADOS_ALIVIO = {"vigente": "Vigente", "por_iniciar": "Por iniciar", "concluido": "Concluido", "anulado": "Anulado"}


class AlivioFinanciero(db.Model):
    """Alivio financiero de una operación: durante el periodo diferido el socio no paga y las cuotas pasan al
    final de la tabla. El CRM recuerda cuándo concluye, cuál es la próxima cuota y la nueva última cuota, y
    avisa cada mes al responsable, al administrador y al socio (recuperación preventiva).

    Se puede registrar con o sin documento de sustento; los que no lo tienen salen en alertas y en el tablero.
    Como todo el historial, no se borra: si se registró por error se anula con su motivo."""

    __tablename__ = "alivios"
    id = db.Column(db.Integer, primary_key=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), nullable=False, index=True)
    tipo = db.Column(db.String(25), nullable=False, default="diferimiento_nino", index=True)
    origen = db.Column(db.String(10), default="socio")  # socio | entidad
    medio_solicitud = db.Column(db.String(12))  # fisica | electronica
    fecha_solicitud = db.Column(db.Date)
    fecha_aceptacion = db.Column(db.Date)  # el diferimiento surte efecto desde el acuerdo entre las partes
    fecha_inicio = db.Column(db.Date, nullable=False, index=True)
    fecha_fin = db.Column(db.Date, nullable=False, index=True)  # concluye el periodo diferido
    cuotas_diferidas = db.Column(db.Integer)
    valor_diferido = db.Column(db.Numeric(14, 2))
    fecha_proximo_pago = db.Column(db.Date, index=True)  # primera cuota a pagar al terminar el alivio
    valor_proxima_cuota = db.Column(db.Numeric(14, 2))
    fecha_ultima_cuota = db.Column(db.Date)  # nueva última cuota (las diferidas pasan al final de la tabla)
    # Foto del riesgo al instrumentar el alivio (la norma manda mantener esa calificación durante el periodo)
    calificacion = db.Column(db.String(3))
    dias_mora = db.Column(db.Integer)
    observacion = db.Column(db.Text)
    gestor_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), index=True)  # abogado, gestor u oficial que lo tramitó
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))  # quien lo registró en el CRM
    carga = db.Column(db.String(10), default="manual")  # manual | excel | api
    anulado = db.Column(db.Boolean, default=False, index=True)
    motivo_anulacion = db.Column(db.String(300))
    fecha_anulacion = db.Column(db.DateTime)
    anulado_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)

    socio = db.relationship("Socio")
    operacion = db.relationship("Operacion")
    gestor = db.relationship("User", foreign_keys=[gestor_id])
    usuario = db.relationship("User", foreign_keys=[usuario_id])
    anulado_por = db.relationship("User", foreign_keys=[anulado_por_id])

    @property
    def tipo_nombre(self):
        return TIPOS_ALIVIO.get(self.tipo, self.tipo)

    @property
    def tipo_corto(self):
        return self.tipo_nombre.split(" (")[0]

    def estado_en(self, fecha=None):
        fecha = fecha or hoy()
        if self.anulado:
            return "anulado"
        if fecha < self.fecha_inicio:
            return "por_iniciar"
        return "vigente" if fecha <= self.fecha_fin else "concluido"

    @property
    def estado(self):
        return self.estado_en()

    @property
    def estado_nombre(self):
        return ESTADOS_ALIVIO[self.estado]

    @property
    def dias_para_fin(self):
        return (self.fecha_fin - hoy()).days

    @property
    def documentos(self):
        return Documento.query.filter_by(alivio_id=self.id).order_by(Documento.fecha).all()

    @property
    def tiene_sustento(self):
        return db.session.query(Documento.id).filter_by(alivio_id=self.id).first() is not None


class UbicacionUsuario(db.Model):
    """Posición de un gestor durante su jornada (seguimiento en línea). Se borra sola pasado el plazo
    de conservación configurado (por defecto 90 días)."""

    __tablename__ = "ubicaciones_usuarios"
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False, index=True)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    latitud = db.Column(db.Float, nullable=False)
    longitud = db.Column(db.Float, nullable=False)
    precision = db.Column(db.Integer)  # metros
    bateria = db.Column(db.Integer)  # % (si el celular lo informa)
    evento = db.Column(db.String(10), default="posicion")  # inicio | posicion | fin

    usuario = db.relationship("User")


# --------------------------------------------------------------------------
# Catálogos editables y seguridad
# --------------------------------------------------------------------------
class Catalogo(db.Model):
    """Listas desplegables editables por el administrador (tipos de gestión, resultados,
    estados procesales, tipos de documento)."""

    __tablename__ = "catalogos"
    id = db.Column(db.Integer, primary_key=True)
    grupo = db.Column(db.String(40), nullable=False, index=True)
    valor = db.Column(db.String(120), nullable=False)
    orden = db.Column(db.Integer, default=0)
    activo = db.Column(db.Boolean, default=True)
    # Solo estados procesales: tipo de proceso al que pertenece (ver TIPOS_PROCESO) y base legal.
    categoria = db.Column(db.String(30))
    nota = db.Column(db.String(200))
    # Establecida (etapas del COGEP y árbol de gestión de fábrica): no se cambia ni se desactiva.
    fijo = db.Column(db.Boolean, default=False)
    # Quién la agregó desde la pantalla de gestión (vacío = lista de fábrica o del administrador).
    creado_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)

    creado_por = db.relationship("User")

    @staticmethod
    def valores(grupo):
        vistos, res = set(), []
        for c in Catalogo.query.filter_by(grupo=grupo, activo=True).order_by(Catalogo.orden, Catalogo.valor):
            if c.valor not in vistos:
                vistos.add(c.valor)
                res.append(c.valor)
        return res

    @staticmethod
    def etapas():
        """Estados procesales activos, con su tipo de proceso, para el formulario de gestión judicial."""
        return Catalogo.query.filter_by(grupo="estado_procesal", activo=True).order_by(Catalogo.orden, Catalogo.valor).all()


TIPOS_PROCESO = {
    "ejecutivo": "Ejecutivo (COGEP arts. 347-355)",
    "monitorio": "Monitorio (COGEP arts. 356-361)",
    "ordinario": "Ordinario (COGEP arts. 289-298)",
    "sumario": "Sumario",
    "ejecucion": "Ejecución de sentencias, actas y títulos (COGEP arts. 362 y ss.)",
    "otro": "Otro",
}
CATEGORIAS_ETAPA = {"comun": "Todas las causas", **TIPOS_PROCESO}


def tipo_proceso_de(texto):
    """Reconoce el tipo de proceso escrito en el reporte del core o del abogado."""
    t = (texto or "").lower()
    for clave, palabra in (("ejecucion", "ejecuci"), ("ejecutivo", "ejecutiv"), ("monitorio", "monitor"),
                           ("ordinario", "ordinar"), ("sumario", "sumari")):
        if palabra in t:
            return clave
    return "otro" if t else None


# Árbol de gestión: rama → tipo de gestión → resultado. Cada rama muestra en el registro solo sus campos:
# contacto (con quién se habló, norma de contacto, promesa), negociación (compromisos, acuerdos, actas,
# mediación, conciliación) y judicial (tipo de proceso, etapa procesal y datos del juicio).
RAMAS_GESTION = {
    "contacto": "Contacto con el socio",
    "negociacion": "Negociación y acuerdos",
    "procesal": "Judicial (avance procesal)",
}
TIPO_AVANCE_PROCESAL = "Avance procesal"

GRUPOS_CATALOGO = {
    "gestion_prejudicial": "Árbol de gestión: tipos de gestión",
    "resultado": "Árbol de gestión: resultados",
    "estado_procesal": "Etapas procesales (por tipo de proceso)",
    "tipo_documento": "Tipos de documento",
    "causal_reasignacion": "Causales de reasignación de cartera",
    "tipo_reclamo": "Reclamos: causas (estafa, suplantación de identidad…)",
}


class ApiKey(db.Model):
    """Llaves para que el core financiero u otros sistemas usen la API."""

    __tablename__ = "api_keys"
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    prefijo = db.Column(db.String(12))
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    activo = db.Column(db.Boolean, default=True)
    creado = db.Column(db.DateTime, default=ahora)
    ultimo_uso = db.Column(db.DateTime)

    @staticmethod
    def generar(nombre):
        token = "crm_" + secrets.token_urlsafe(32)
        key = ApiKey(nombre=nombre, prefijo=token[:10], token_hash=hashlib.sha256(token.encode()).hexdigest())
        return key, token

    @staticmethod
    def buscar(token):
        if not token:
            return None
        h = hashlib.sha256(token.encode()).hexdigest()
        return ApiKey.query.filter_by(token_hash=h, activo=True).first()


class Auditoria(db.Model):
    """Bitácora de acciones importantes (cargas, reasignaciones, usuarios, acuerdos)."""

    __tablename__ = "auditoria"
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    accion = db.Column(db.String(60))
    detalle = db.Column(db.String(500))

    usuario = db.relationship("User")


TIPOS_MODELO = {
    "acta": "Acta transaccional",
    "acuerdo": "Acuerdo de pago",
    "notificacion": "Notificación / carta",
    "correo": "Correo al socio",
    "whatsapp": "Mensaje de WhatsApp",
    "demanda": "Demanda (para demandas masivas)",
}


class Plantilla(db.Model):
    """Modelo de documento (acta, acuerdo, notificación) o de correo al socio.

    El texto (o el archivo Word) lleva campos entre llaves dobles, por ejemplo {{nombre}} o
    {{tabla_pagos}}, que el sistema reemplaza con los datos del caso y del acuerdo."""

    __tablename__ = "plantillas"
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    tipo = db.Column(db.String(20), nullable=False, default="notificacion")  # ver TIPOS_MODELO
    cartera = db.Column(db.String(15), default="todas")  # todas | judicial | extrajudicial
    asunto = db.Column(db.String(200))  # solo correos
    contenido = db.Column(db.Text)  # texto con campos {{...}}
    archivo = db.Column(db.String(255))  # modelo Word (.docx) guardado en la carpeta de documentos
    nombre_archivo = db.Column(db.String(255))
    activo = db.Column(db.Boolean, default=True)
    creado = db.Column(db.DateTime, default=ahora)
    actualizado = db.Column(db.DateTime, default=ahora, onupdate=ahora)

    @property
    def tipo_nombre(self):
        return TIPOS_MODELO.get(self.tipo, self.tipo)

    @property
    def es_correo(self):
        return self.tipo == "correo"

    def aplica_a(self, tipo_cartera):
        return self.cartera in (None, "", "todas") or self.cartera == tipo_cartera


class EnvioCorreo(db.Model):
    """Registro de cada correo de alerta (evita duplicados y permite revisar errores)."""

    __tablename__ = "envios_correo"
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    destinatario = db.Column(db.String(300))
    asunto = db.Column(db.String(300))
    tipo = db.Column(db.String(40))  # agenda_diaria | reasignacion | acuerdo | prueba
    clave = db.Column(db.String(120), index=True)  # identifica el aviso para no repetirlo
    remitente = db.Column(db.String(150))  # correo institucional del usuario en cuyo nombre salió
    estado = db.Column(db.String(20))  # enviado | error | sin_correo | no_configurado
    detalle = db.Column(db.String(500))
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), index=True)  # correos enviados al socio

    usuario = db.relationship("User")
    socio = db.relationship("Socio")


ORIGENES_RECLAMO = ["Reclamo interno en la cooperativa", "Superintendencia (SEPS)", "Defensor del socio / cliente",
                    "Defensoría del Pueblo", "Fiscalía / denuncia penal", "Unidad judicial", "Otro"]
# Calificación de la versión anterior (se conserva para los reclamos antiguos y para el Excel).
CALIFICACIONES_RECLAMO = {
    "en_tramite": "En trámite (sin calificar)",
    "fundado": "Fundado: el socio tiene la razón",
    "infundado": "Sin fundamento: gestión normal",
}
# Causas del reclamo de fábrica. El administrador agrega más en Listas desplegables (grupo «tipo_reclamo»).
CAUSAS_RECLAMO = [
    "Estafa o fraude", "Suplantación de identidad", "Falsificación de firma", "Novación sin firma o sin consentimiento",
    "Cobro indebido o doble cobro", "Débito no autorizado", "Error en saldo, tasa o liquidación",
    "Seguro o servicio no contratado", "Cobranza abusiva o fuera de horario", "Uso indebido de datos personales", "Otro",
]
# Estado o resultado del reclamo (decisión de José, 20-12-2026). Solo «improcedente» devuelve la cobranza normal; en
# «atendido» (con o sin resolución) no se recomienda gestionar; «con acuerdo» se cobra solo según lo acordado.
ESTADOS_RECLAMO = {
    "en_tramite": "En trámite",
    "con_acuerdo": "Reclamo con acuerdo",
    "atendido_con_resolucion": "Atendido con resolución",
    "atendido_sin_resolucion": "Atendido sin resolución",
    "improcedente": "Improcedente: cobranza normal",
}
ESTADOS_RECLAMO_ATENDIDO = ("atendido_con_resolucion", "atendido_sin_resolucion")
ESTADOS_RECLAMO_ANTERIORES = {"resuelto": "atendido_con_resolucion", "cerrado": "improcedente"}
# «Lo establecido»: qué se puede hacer con el socio mientras el reclamo está abierto.
REGLAS_RECLAMO = {
    "precaucion": "Precaución: se gestiona normal, leyendo lo establecido",
    "segun_establecido": "Solo según lo acordado o resuelto",
    "suspendida": "Cobranza suspendida",
}
# Regla que pone el sistema al marcar el reclamo como atendido (no se elige a mano).
REGLA_ATENDIDO = "no_recomendado"
NOMBRES_REGLA = {"precaucion": "Precaución", "segun_establecido": "Solo según lo establecido",
                 "suspendida": "Cobranza suspendida", REGLA_ATENDIDO: "No se recomienda gestionar"}
REGLAS_RECLAMO_DETALLE = {
    REGLA_ATENDIDO: "El reclamo fue atendido: no se recomienda hacer gestión de cobranza. Si es indispensable, "
                    "lea la causa y lo establecido antes de contactar al socio. No salen avisos automáticos.",
    "precaucion": "Todos gestionan con normalidad, pero deben leer y respetar lo establecido.",
    "segun_establecido": "Cualquier usuario puede ayudar a gestionar, pero solo según lo acordado o lo resuelto por "
                         "la autoridad: no se registran otros acuerdos ni demandas, y no salen avisos automáticos de "
                         "cobranza que contradigan lo acordado.",
    "suspendida": "Sin llamadas, mensajes, visitas, gestión automática, acuerdos normales ni demandas hasta nueva "
                  "orden. Solo el administrador registra gestiones.",
}
# Espacios fijos para los documentos del reclamo (se guardan en «Documentos cargados» del socio).
DOCS_RECLAMO = {
    "reclamo": "Reclamo presentado",
    "respuesta": "Respuesta de la cooperativa",
    "resolucion": "Resolución u orden de la autoridad",
    "cumplimiento": "Cumplimiento de la resolución",
    "acuerdo": "Acuerdo, tabla de amortización o acta",
    "otro": "Otros documentos",
}
TIPOS_ACUERDO_RECLAMO = {
    "acuerdo_pago": "Acuerdo de pago",
    "acta_transaccional": "Acta transaccional",
    "liquidacion": "Liquidación",
    "condiciones_originales": "Retorno a condiciones originales",
    "orden_autoridad": "Lo ordenado por la autoridad",
    "reliquidacion": "Reliquidación o reverso",
    "otro": "Otro (lo que se acuerde)",
}
ESTADOS_ACUERDO_RECLAMO = {"vigente": "Vigente", "cumplido": "Cumplido", "incumplido": "Incumplido",
                           "anulado": "Anulado"}


class Reclamo(db.Model):
    """Reclamo del socio: aviso para todos los que lo atienden (cobranza incluida).

    El trámite se lleva en la plataforma de reclamos de la cooperativa; aquí queda lo que todos deben saber para no
    perjudicar el reclamo ni ir contra lo acordado o lo resuelto por la autoridad: la causa, el estado, «lo
    establecido» (qué se puede y qué no se puede hacer) con una de tres reglas, los documentos, las novedades, el
    acuerdo del reclamo (aparte de los saldos del CRM) y los recordatorios. Solo el administrador crea o cambia el
    aviso y lo establecido; los demás lo ven completo, gestionan según lo establecido y agregan novedades."""

    __tablename__ = "reclamos"
    id = db.Column(db.Integer, primary_key=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), index=True)  # vacío = todas
    tipo = db.Column(db.String(20), default="reclamo")  # reclamo | denuncia
    causa = db.Column(db.String(120), index=True)  # estafa, suplantación de identidad… (catálogo tipo_reclamo)
    causa_detalle = db.Column(db.String(300))  # cuando la causa es «Otro»
    origen = db.Column(db.String(80))
    numero_tramite = db.Column(db.String(80))  # número en la plataforma de reclamos de la cooperativa
    fecha = db.Column(db.Date, default=hoy)
    motivo = db.Column(db.Text)  # detalle del reclamo: de qué se queja el socio
    respuesta = db.Column(db.Text)  # lo que contestó la cooperativa (resumen)
    resolucion = db.Column(db.Text)  # lo que resolvió u ordenó la autoridad (resumen)
    fecha_resolucion = db.Column(db.Date)
    estado = db.Column(db.String(30), index=True)  # ver ESTADOS_RECLAMO
    regla = db.Column(db.String(20), index=True)  # ver REGLAS_RECLAMO
    instrucciones = db.Column(db.Text)  # «lo establecido»: qué se puede y qué no se puede hacer, visible para todos
    monto_controversia = db.Column(db.Numeric(14, 2))  # valor que reclama el socio (para el tablero)
    plazo_cumplimiento = db.Column(db.Date)  # fecha límite para cumplir lo acordado u ordenado
    fecha_cumplimiento = db.Column(db.Date)  # cuándo se cumplió
    comentario_cierre = db.Column(db.Text)  # breve comentario de la causa del resultado (atendido, improcedente)
    fecha_resultado = db.Column(db.Date)  # cuándo se registró el resultado
    responsable_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))  # quién lleva el reclamo en la COAC
    calificacion = db.Column(db.String(15), default="en_tramite", index=True)  # versión anterior
    solo_administracion = db.Column(db.Boolean, default=False)  # versión anterior (hoy: regla «suspendida»)
    cerrado = db.Column(db.Boolean, default=False, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)
    actualizado = db.Column(db.DateTime, default=ahora, onupdate=ahora)

    socio = db.relationship("Socio")
    operacion = db.relationship("Operacion")
    usuario = db.relationship("User", foreign_keys=[usuario_id])
    responsable = db.relationship("User", foreign_keys=[responsable_id])

    @property
    def estado_efectivo(self):
        estado = ESTADOS_RECLAMO_ANTERIORES.get(self.estado, self.estado)
        if estado in ESTADOS_RECLAMO:
            return estado
        if self.cerrado:
            return "improcedente"
        return "atendido_con_resolucion" if self.calificacion in ("fundado", "infundado") and self.fecha_resolucion \
            else "en_tramite"

    @property
    def regla_efectiva(self):
        """Con acuerdo: solo según lo acordado. Atendido: no se recomienda gestionar. En trámite: la regla elegida (o,
        en reclamos de la versión anterior, la que corresponde a su calificación)."""
        estado = self.estado_efectivo
        if estado == "con_acuerdo":
            return "segun_establecido"
        if estado in ESTADOS_RECLAMO_ATENDIDO:
            return REGLA_ATENDIDO
        if self.regla in REGLAS_RECLAMO:
            return self.regla
        if self.solo_administracion and self.calificacion != "infundado":
            return "suspendida"
        return "segun_establecido" if self.calificacion == "fundado" else "precaucion"

    @property
    def activo(self):
        """Pesa sobre la gestión: no es improcedente ni tiene su acuerdo ya cumplido."""
        if self.cerrado or self.estado_efectivo == "improcedente":
            return False
        if self.estado_efectivo == "con_acuerdo":
            estados = [a.estado for a in self.acuerdos_reclamo]
            if "cumplido" in estados and not any(e in ("vigente", "incumplido") for e in estados):
                return False  # acuerdo cumplido: la cobranza vuelve a la normalidad
        return True

    @property
    def condonacion_por_aplicar(self):
        """El acuerdo del reclamo ya se cumplió y se condonó un valor: lo que queda en el core no se debe cobrar."""
        if self.cerrado or self.estado_efectivo != "con_acuerdo" or self.activo:
            return False
        return any(a.estado == "cumplido" and (a.monto_condonado or 0) > 0 and a.tipo != "condiciones_originales"
                   for a in self.acuerdos_reclamo)

    @property
    def estado_nombre(self):
        nombre = ESTADOS_RECLAMO.get(self.estado_efectivo, self.estado_efectivo)
        if self.estado_efectivo == "con_acuerdo" and not self.activo:
            return "Reclamo con acuerdo cumplido"
        return nombre

    @property
    def regla_nombre(self):
        return NOMBRES_REGLA[self.regla_efectiva]

    @property
    def regla_corta(self):
        return NOMBRES_REGLA[self.regla_efectiva]

    @property
    def causa_nombre(self):
        if self.causa == "Otro" and self.causa_detalle:
            return f"Otro: {self.causa_detalle}"
        return self.causa or self.causa_detalle or "Sin causa registrada"

    @property
    def calificacion_nombre(self):
        return CALIFICACIONES_RECLAMO.get(self.calificacion, self.calificacion)

    @property
    def tipo_nombre(self):
        return "Denuncia" if self.tipo == "denuncia" else "Reclamo"

    @property
    def trato_especial(self):
        return not self.cerrado

    @property
    def dias_abierto(self):
        if not self.fecha:
            return 0
        fin = self.actualizado.date() if self.cerrado and self.actualizado else hoy()
        return max(0, (fin - self.fecha).days)

    @property
    def plazo_vencido(self):
        return bool(self.plazo_cumplimiento and not self.fecha_cumplimiento and not self.cerrado
                    and self.plazo_cumplimiento < hoy())

    def afecta(self, operacion_id):
        return self.operacion_id in (None, operacion_id)


class ReclamoNovedad(db.Model):
    """Novedad del reclamo («SEPS ordena reliquidar», «el socio aceptó la propuesta»…). La agrega cualquier usuario
    que ve al socio; nunca se borra."""

    __tablename__ = "reclamo_novedades"
    id = db.Column(db.Integer, primary_key=True)
    reclamo_id = db.Column(db.Integer, db.ForeignKey("reclamos.id"), nullable=False, index=True)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    texto = db.Column(db.Text, nullable=False)
    documento_id = db.Column(db.Integer, db.ForeignKey("documentos.id"))
    automatica = db.Column(db.Boolean, default=False)  # la escribió el sistema (cambio de estado, regla…)

    reclamo = db.relationship("Reclamo", backref=db.backref("novedades", order_by="ReclamoNovedad.fecha.desc()",
                                                            lazy="dynamic"))
    usuario = db.relationship("User")
    documento = db.relationship("Documento")


class ReclamoRecordatorio(db.Model):
    """Recordatorio con fecha y hora («llamar al socio el martes a las 10:00»). Avisa en pantalla y por correo a la
    persona elegida y al administrador; queda en rojo si se vence sin marcarse como hecho."""

    __tablename__ = "reclamo_recordatorios"
    id = db.Column(db.Integer, primary_key=True)
    reclamo_id = db.Column(db.Integer, db.ForeignKey("reclamos.id"), nullable=False, index=True)
    fecha = db.Column(db.Date, nullable=False, index=True)
    hora = db.Column(db.String(5))  # HH:MM (opcional)
    texto = db.Column(db.String(300), nullable=False)
    para_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)
    hecho = db.Column(db.Boolean, default=False, index=True)
    hecho_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    hecho_en = db.Column(db.DateTime)
    nota = db.Column(db.String(300))  # qué se hizo

    reclamo = db.relationship("Reclamo", backref=db.backref("recordatorios", order_by="ReclamoRecordatorio.fecha",
                                                            lazy="dynamic"))
    para = db.relationship("User", foreign_keys=[para_id])
    creado_por = db.relationship("User", foreign_keys=[creado_por_id])
    hecho_por = db.relationship("User", foreign_keys=[hecho_por_id])

    @property
    def vencido(self):
        return not self.hecho and self.fecha < hoy()


class AcuerdoReclamo(db.Model):
    """Acuerdo, acta transaccional u orden de la autoridad que sale del reclamo. Va APARTE de los saldos del CRM:
    no los cambia ni cuenta en la recuperación; muestra la diferencia con el saldo del CRM al registrarlo."""

    __tablename__ = "acuerdos_reclamo"
    id = db.Column(db.Integer, primary_key=True)
    reclamo_id = db.Column(db.Integer, db.ForeignKey("reclamos.id"), nullable=False, index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    fecha = db.Column(db.Date, default=hoy)
    tipo = db.Column(db.String(20), default="acuerdo_pago")  # ver TIPOS_ACUERDO_RECLAMO
    descripcion = db.Column(db.Text)  # qué se acordó u ordenó
    monto_acordado = db.Column(db.Numeric(14, 2))  # lo que el socio pagará según el acuerdo
    monto_condonado = db.Column(db.Numeric(14, 2))  # lo que la cooperativa reconoce, reversa o condona
    saldo_crm = db.Column(db.Numeric(14, 2))  # saldo total del CRM el día del registro (para la diferencia)
    estado = db.Column(db.String(12), default="vigente", index=True)
    avisar_socio = db.Column(db.Boolean, default=True)
    motivo_estado = db.Column(db.String(300))
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)

    reclamo = db.relationship("Reclamo", backref=db.backref("acuerdos_reclamo", order_by="AcuerdoReclamo.fecha.desc()",
                                                            lazy="dynamic"))
    socio = db.relationship("Socio")
    usuario = db.relationship("User")
    cuotas = db.relationship("CuotaReclamo", order_by="CuotaReclamo.numero", lazy="select")

    @property
    def tipo_nombre(self):
        return TIPOS_ACUERDO_RECLAMO.get(self.tipo, self.tipo)

    @property
    def estado_nombre(self):
        return ESTADOS_ACUERDO_RECLAMO.get(self.estado, self.estado)

    @property
    def total_cuotas(self):
        return sum((c.monto or 0) for c in self.cuotas)

    @property
    def total_pagado(self):
        return sum((c.monto_pagado or 0) for c in self.cuotas)

    @property
    def saldo(self):
        base = self.total_cuotas or (self.monto_acordado or 0)
        return max(0, base - self.total_pagado)

    @property
    def diferencia_crm(self):
        """Saldo del CRM menos lo acordado: lo que el acuerdo deja de cobrar respecto del CRM."""
        if self.saldo_crm is None or (self.monto_acordado is None and not self.cuotas):
            return None
        return (self.saldo_crm or 0) - (self.monto_acordado if self.monto_acordado is not None else self.total_cuotas)

    @property
    def cuotas_vencidas(self):
        return [c for c in self.cuotas if not c.pagada and c.fecha < hoy()]

    @property
    def proxima_cuota(self):
        return next((c for c in self.cuotas if not c.pagada), None)


class CuotaReclamo(db.Model):
    __tablename__ = "cuotas_reclamo"
    id = db.Column(db.Integer, primary_key=True)
    acuerdo_id = db.Column(db.Integer, db.ForeignKey("acuerdos_reclamo.id"), nullable=False, index=True)
    numero = db.Column(db.Integer, nullable=False)
    fecha = db.Column(db.Date, nullable=False, index=True)
    monto = db.Column(db.Numeric(14, 2), nullable=False)
    monto_pagado = db.Column(db.Numeric(14, 2), default=0)
    fecha_pago = db.Column(db.Date)
    registrado_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    descripcion = db.Column(db.String(120))

    acuerdo = db.relationship("AcuerdoReclamo", overlaps="cuotas")
    registrado_por = db.relationship("User")

    @property
    def pagada(self):
        return (self.monto_pagado or 0) >= (self.monto or 0)

    @property
    def pendiente(self):
        return max(0, (self.monto or 0) - (self.monto_pagado or 0))


class Notificacion(db.Model):
    """Aviso enviado al socio (correo, SMS o WhatsApp): recordatorio de pago o aviso de mora temprana."""

    __tablename__ = "notificaciones"
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))  # quien la envió (vacío = automática)
    tipo = db.Column(db.String(20))  # preventiva | temprana | prueba
    canal = db.Column(db.String(15))  # correo | sms | whatsapp
    destino = db.Column(db.String(200))
    mensaje = db.Column(db.Text)
    estado = db.Column(db.String(20))  # enviado | simulado | error | omitido
    detalle = db.Column(db.String(500))
    clave = db.Column(db.String(150), index=True)  # evita repetir el mismo aviso

    operacion = db.relationship("Operacion")
    socio = db.relationship("Socio")
    usuario = db.relationship("User")


class Configuracion(db.Model):
    """Datos generales que edita el administrador (institución, gerente, procurador…)."""

    __tablename__ = "configuracion"
    clave = db.Column(db.String(60), primary_key=True)
    valor = db.Column(db.Text)

    @staticmethod
    def valores():
        return {c.clave: c.valor for c in Configuracion.query.all()}


class Plazo(db.Model):
    """Audiencias, términos y diligencias de un juicio, con su vencimiento."""

    __tablename__ = "plazos"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), nullable=False, index=True)
    tipo = db.Column(db.String(20), default="termino")  # escrito | audiencia | termino | diligencia
    descripcion = db.Column(db.String(200), nullable=False)  # qué escrito o de qué es la audiencia
    detalle = db.Column(db.Text)  # contenido del escrito o puntos de la audiencia
    fecha_inicio = db.Column(db.Date)  # notificación desde la que corre el término
    dias = db.Column(db.Integer)  # días del término
    habiles = db.Column(db.Boolean, default=True)
    vence = db.Column(db.DateTime, nullable=False, index=True)  # fecha y hora de la audiencia o vencimiento
    lugar = db.Column(db.String(200))
    dias_aviso = db.Column(db.Integer, default=3)  # desde cuántos días antes se avisa (diario hasta revisarlo)
    # Revisión: cumplido = cerrado (sí o no se cumplió); resultado dice cuál. Nada se borra: reabrir queda en bitácora.
    cumplido = db.Column(db.Boolean, default=False, index=True)
    resultado = db.Column(db.String(15), index=True)  # cumplido | incumplido (None = pendiente)
    fecha_cumplido = db.Column(db.DateTime)
    observacion_cierre = db.Column(db.String(400))
    cerrado_por_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)

    operacion = db.relationship("Operacion")
    usuario = db.relationship("User", foreign_keys=[usuario_id])
    cerrado_por = db.relationship("User", foreign_keys=[cerrado_por_id])

    @property
    def estado(self):
        """pendiente | vencido (sin revisar) | cumplido | incumplido"""
        if self.cumplido:
            return self.resultado or "cumplido"
        return "vencido" if self.vence < ahora() else "pendiente"

    @property
    def titulo(self):
        prefijo = {"escrito": "Ingresar escrito", "audiencia": "Audiencia", "diligencia": "Diligencia"}.get(self.tipo)
        return f"{prefijo}: {self.descripcion}" if prefijo else self.descripcion


# Tipos de gasto judicial para los indicadores y tableros (clave → nombre que se muestra).
TIPOS_GASTO = {
    "peritaje": "Peritajes",
    "descerrajamiento": "Descerrajamientos",
    "copias": "Copias y certificaciones",
    "depositario": "Depositarios judiciales",
    "citacion": "Citaciones",
    "publicacion": "Publicaciones por la prensa",
    "certificados": "Certificados de registros",
    "diligencias": "Diligencias y movilización",
    "otros": "Otros gastos",
}
# Palabras con que se reconoce el tipo de los gastos registrados antes de que existiera el campo «tipo».
_PALABRAS_TIPO_GASTO = [
    ("descerraj", "descerrajamiento"), ("perit", "peritaje"), ("avalu", "peritaje"), ("depositari", "depositario"),
    ("copia", "copias"), ("compulsa", "copias"), ("certificaci", "copias"), ("citaci", "citacion"),
    ("public", "publicacion"), ("prensa", "publicacion"), ("certificado", "certificados"), ("registro", "certificados"),
    ("moviliz", "diligencias"), ("diligencia", "diligencias"), ("transporte", "diligencias"), ("embargo", "diligencias"),
]


def clasificar_gasto(concepto):
    """Tipo de gasto a partir del texto del concepto (para registros antiguos o cargas)."""
    texto = (concepto or "").lower()
    for palabra, tipo in _PALABRAS_TIPO_GASTO:
        if palabra in texto:
            return tipo
    return "otros"


class GastoJudicial(db.Model):
    """Gastos de un juicio (peritajes, descerrajamientos, copias, depositarios, citaciones…).

    Es un INDICADOR INTERNO de cuánto cuesta cada proceso: está prohibido cargar estos valores al socio
    o deudor, por eso nunca se suman a su deuda ni aparecen en actas, acuerdos o liquidaciones."""

    __tablename__ = "gastos_judiciales"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), nullable=False, index=True)
    fecha = db.Column(db.Date, default=hoy, index=True)
    concepto = db.Column(db.String(150), nullable=False)
    valor = db.Column(db.Numeric(14, 2), nullable=False)
    comprobante = db.Column(db.String(100))
    tipo = db.Column(db.String(30), index=True)  # clave de TIPOS_GASTO
    reembolsable = db.Column(db.Boolean, default=False)  # en desuso: el gasto NUNCA se cobra al socio (prohibido)
    fecha_limite = db.Column(db.Date, index=True)  # hasta cuándo hay que pagarlo (p. ej. honorarios del perito)
    pagado = db.Column(db.Boolean, default=True, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)

    operacion = db.relationship("Operacion")
    usuario = db.relationship("User")

    @property
    def tipo_clave(self):
        return self.tipo if self.tipo in TIPOS_GASTO else clasificar_gasto(self.concepto)

    @property
    def tipo_nombre(self):
        return TIPOS_GASTO[self.tipo_clave]


class Meta(db.Model):
    """Meta mensual de un responsable (abogado, empresa, gestor u oficial)."""

    __tablename__ = "metas"
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False, index=True)
    mes = db.Column(db.String(7), nullable=False, index=True)  # AAAA-MM
    recuperacion = db.Column(db.Numeric(14, 2))
    acuerdos = db.Column(db.Integer)
    gestiones = db.Column(db.Integer)

    usuario = db.relationship("User")
    __table_args__ = (db.UniqueConstraint("usuario_id", "mes"),)


class EventoIntegracion(db.Model):
    """Bandeja de salida (patrón *outbox*) para trabajar en línea con el core u otros sistemas.

    Cada gestión, acuerdo, cambio de estado de un acuerdo o pago genera un evento. El core puede
    leerlos por la API (GET /api/v1/eventos?desde=<id>) o recibirlos al instante por *webhook* firmado.
    Si el core está apagado, los eventos esperan aquí: no se pierde nada.
    """

    __tablename__ = "eventos_integracion"
    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(40), nullable=False, index=True)
    referencia_id = db.Column(db.Integer)
    datos = db.Column(db.Text)
    creado = db.Column(db.DateTime, default=ahora, index=True)
    enviado = db.Column(db.DateTime)
    intentos = db.Column(db.Integer, default=0)
    ultimo_error = db.Column(db.String(300))


class ContactoSocio(db.Model):
    """Teléfonos, correos y direcciones del socio (puede tener varios de cada uno).

    Cada dato nuevo se registra con la causa por la que se agrega. Nunca se borran: si un número deja de
    servir se «da de baja» con su causa y queda en el historial.
    """

    __tablename__ = "contactos_socio"
    id = db.Column(db.Integer, primary_key=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    tipo = db.Column(db.String(20), nullable=False)  # celular | telefono | correo | direccion | direccion_trabajo
    valor = db.Column(db.String(300), nullable=False)
    etiqueta = db.Column(db.String(80))  # p. ej. «Celular personal», «Casa de la madre»
    pertenece = db.Column(db.String(15), default="titular")  # titular | codeudor | garante
    causa = db.Column(db.String(500), nullable=False)
    fuente = db.Column(db.String(20), default="usuario")  # usuario | anterior | movil | api
    principal = db.Column(db.Boolean, default=False)
    # El socio entregó este medio para recibir avisos (norma SPDP): solo estos se usan en avisos automáticos.
    autorizado_avisos = db.Column(db.Boolean, default=True)
    activo = db.Column(db.Boolean, default=True, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)
    fecha_baja = db.Column(db.DateTime)
    causa_baja = db.Column(db.String(500))
    usuario_baja_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))

    socio = db.relationship("Socio")
    usuario = db.relationship("User", foreign_keys=[usuario_id])
    usuario_baja = db.relationship("User", foreign_keys=[usuario_baja_id])


class GestionProgramada(db.Model):
    """Gestión automática del día (correo, llamada con bot, SMS o WhatsApp) para un socio que su
    responsable no gestionó hasta la hora límite. Se planifica a una hora al azar dentro del horario legal
    y se cancela sola si el asesor registra una gestión antes."""

    __tablename__ = "gestiones_programadas"
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.Date, nullable=False, index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), nullable=False)
    orden = db.Column(db.Integer, nullable=False)  # 1, 2, 3… del día
    canal = db.Column(db.String(15), nullable=False)  # canal sorteado
    programada = db.Column(db.DateTime, nullable=False, index=True)
    estado = db.Column(db.String(15), default="pendiente", index=True)  # pendiente|en_curso|hecha|cancelada|omitida|error
    canal_usado = db.Column(db.String(15))
    destino = db.Column(db.String(200))
    detalle = db.Column(db.String(500))
    ejecutada = db.Column(db.DateTime)
    notificacion_id = db.Column(db.Integer, db.ForeignKey("notificaciones.id"))

    socio = db.relationship("Socio")
    operacion = db.relationship("Operacion")
    __table_args__ = (db.UniqueConstraint("socio_id", "fecha", "orden"),)


# ---------------------------------------------------------------------------------------------------------
# Regla de José: ningún registro del historial se borra nunca (gestiones, documentos, acuerdos, pagos,
# asignaciones, cargas, auditoría, reclamos, avisos…). Se corrigen con un registro nuevo, nunca eliminándolos.
# Este candado rechaza cualquier borrado, venga de una pantalla, de la API o de un error de programación.
# (Las ubicaciones del seguimiento en línea de gestores sí se depuran a los 90 días por protección de datos, y las
# cuotas pendientes de un plan reemplazado quedan escritas en la gestión «Modificación del plan de pagos».)
class CambioJuicio(db.Model):
    """Cambio del número de juicio o del procedimiento ya registrados: se hace solo con confirmación y motivo,
    y queda para siempre (quién, cuándo, valor anterior y nuevo)."""

    __tablename__ = "cambios_juicio"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), nullable=False, index=True)
    campo = db.Column(db.String(20), nullable=False)  # numero_juicio | tipo_proceso | juzgado
    anterior = db.Column(db.String(150))
    nuevo = db.Column(db.String(150))
    motivo = db.Column(db.String(300))
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    origen = db.Column(db.String(20), default="web")  # web | carga
    fecha = db.Column(db.DateTime, default=ahora, index=True)

    operacion = db.relationship("Operacion")
    usuario = db.relationship("User")

    CAMPOS = {"numero_juicio": "N° de juicio", "tipo_proceso": "Procedimiento", "juzgado": "Juzgado"}

    @property
    def campo_nombre(self):
        return self.CAMPOS.get(self.campo, self.campo)

    def texto(self, valor):
        return TIPOS_PROCESO.get(valor, valor) if self.campo == "tipo_proceso" else valor


# --------------------------------------------------------------------------
# Demandas (pedido de José, 20-12-2026): solo para operaciones vencidas o castigadas
# --------------------------------------------------------------------------
PROCEDIMIENTOS_DEMANDA = {
    "ejecutivo": "Ejecutivo (COGEP arts. 347-355)",
    "monitorio": "Monitorio (COGEP arts. 356-361)",
    "ordinario": "Ordinario (COGEP arts. 289-298)",
}
GARANTIAS_DEMANDA = {
    "ninguna": "Sin garantía (solo el deudor)",
    "garantes": "Con garantes",
    "hipoteca": "Con hipoteca",
}
MEDIDAS_DEMANDA = {
    "ninguna": "Sin medida cautelar",
    "embargo": "Embargo",
    "prohibicion": "Prohibición de enajenar",
    "secuestro": "Secuestro",
}


class GaranteOperacion(db.Model):
    """Garante o codeudor de una operación agregado a mano (la carga del core solo trae uno, o ninguno).
    Las cargas no lo cambian y no se borra: si deja de aplicar se marca inactivo."""

    __tablename__ = "garantes_operacion"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), nullable=False, index=True)
    calidad = db.Column(db.String(15), default="garante")  # garante | codeudor
    nombre = db.Column(db.String(200), nullable=False)
    cedula = db.Column(db.String(20))
    email = db.Column(db.String(150))
    direccion = db.Column(db.String(300))
    activo = db.Column(db.Boolean, default=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"))
    creado = db.Column(db.DateTime, default=ahora)

    operacion = db.relationship("Operacion")
    usuario = db.relationship("User")


class LoteDemanda(db.Model):
    """Demandas masivas: un Excel con los casos, un solo procedimiento y un solo modelo para todo el lote."""

    __tablename__ = "lotes_demanda"
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    procedimiento = db.Column(db.String(15), nullable=False)
    base = db.Column(db.String(20))  # documento que sustenta el lote (ver DOCUMENTOS_BASE en demandas.py)
    documento_otro = db.Column(db.String(200))  # si el documento es «otro»: cuál
    plantilla_id = db.Column(db.Integer, db.ForeignKey("plantillas.id"))  # vacío = modelo predeterminado
    archivo_excel = db.Column(db.String(255))
    filas = db.Column(db.Integer, default=0)
    generadas = db.Column(db.Integer, default=0)
    excluidas = db.Column(db.Integer, default=0)
    con_pendientes = db.Column(db.Integer, default=0)
    fecha_corte = db.Column(db.DateTime)  # última carga de cartera usada para los saldos
    archivo_zip = db.Column(db.String(255))

    usuario = db.relationship("User")
    plantilla = db.relationship("Plantilla")

    @property
    def procedimiento_nombre(self):
        return PROCEDIMIENTOS_DEMANDA.get(self.procedimiento, self.procedimiento).split(" (")[0]


class Demanda(db.Model):
    """Demanda generada desde el CRM. El Word queda en los documentos del socio. Mientras no tenga número de
    juicio está «por presentar»."""

    __tablename__ = "demandas"
    id = db.Column(db.Integer, primary_key=True)
    operacion_id = db.Column(db.Integer, db.ForeignKey("operaciones.id"), nullable=False, index=True)
    socio_id = db.Column(db.Integer, db.ForeignKey("socios.id"), nullable=False, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuarios.id"), nullable=False)
    fecha = db.Column(db.DateTime, default=ahora, index=True)
    procedimiento = db.Column(db.String(15), nullable=False)  # ver PROCEDIMIENTOS_DEMANDA
    procedimiento_sugerido = db.Column(db.String(15))
    motivo_sugerencia = db.Column(db.String(300))
    garantia = db.Column(db.String(15), default="ninguna")  # ver GARANTIAS_DEMANDA
    medida = db.Column(db.String(15), default="ninguna")  # ver MEDIDAS_DEMANDA
    medida_detalle = db.Column(db.Text)  # datos del bien (opcional; vacío = espacio para el abogado)
    demandados = db.Column(db.Integer, default=1)
    cuantia = db.Column(db.Numeric(14, 2))
    campos_pendientes = db.Column(db.Integer, default=0)  # espacios resaltados para completar
    documento_id = db.Column(db.Integer, db.ForeignKey("documentos.id"))
    estado = db.Column(db.String(15), default="por_presentar")  # por_presentar | presentada
    lote_id = db.Column(db.Integer, db.ForeignKey("lotes_demanda.id"), index=True)
    documento_base = db.Column(db.String(30))  # documento que sustenta la demanda (ver DOCUMENTOS_BASE)
    documento_otro = db.Column(db.String(200))  # si es «otro»: cuál  # si salió de una demanda masiva

    operacion = db.relationship("Operacion")
    socio = db.relationship("Socio")
    usuario = db.relationship("User")
    documento = db.relationship("Documento")

    @property
    def procedimiento_nombre(self):
        return PROCEDIMIENTOS_DEMANDA.get(self.procedimiento, self.procedimiento).split(" (")[0]

    @property
    def garantia_nombre(self):
        return GARANTIAS_DEMANDA.get(self.garantia, self.garantia)

    @property
    def medida_nombre(self):
        return MEDIDAS_DEMANDA.get(self.medida, self.medida)


HISTORIAL_PROTEGIDO = (Socio, Operacion, Carga, CargaDetalle, HistorialAsignacion, Gestion, Acuerdo, Pago, Documento,
                       Auditoria, EnvioCorreo, Reclamo, Notificacion, GastoJudicial, EventoIntegracion, ContactoSocio,
                       GestionProgramada, AlivioFinanciero, CambioJuicio, GaranteOperacion, Demanda, LoteDemanda)


class HistorialProtegido(Exception):
    pass


@sa.event.listens_for(sa.orm.Session, "before_flush")
def _no_borrar_historial(session, contexto, instancias):
    for obj in session.deleted:
        if isinstance(obj, HISTORIAL_PROTEGIDO):
            raise HistorialProtegido(f"El historial no se borra: {type(obj).__name__} #{getattr(obj, 'id', '')}")


@sa.event.listens_for(sa.orm.Session, "do_orm_execute")
def _no_borrar_historial_masivo(estado):
    if estado.is_delete:
        for m in estado.all_mappers:
            if issubclass(m.class_, HISTORIAL_PROTEGIDO):
                raise HistorialProtegido(f"El historial no se borra: {m.class_.__name__}")
