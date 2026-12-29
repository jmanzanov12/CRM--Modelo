# ManzCore 360

CRM de cobranza de la firma del Ab. José Alberto Manzano Villena. Cada cliente (empresa, banco o
cooperativa) pone su logo y sus colores en *Datos de la institución*; el nombre ManzCore 360 y la firma
se mantienen.

Aplicación web para gestionar la cobranza judicial y extrajudicial: carga de cartera desde Excel,
asignación automática, registro de gestiones y estados procesales, alertas, acuerdos de pago,
actas transaccionales, documentos, búsqueda por cédula o nombre y exportación a Excel.

## Qué hace

| Función | Dónde está |
|---|---|
| **Carga de cartera** judicial o extrajudicial desde Excel (o desde el core por API), **masiva o por usuario**. Detecta nuevos, continúan, reingresos, cambios de tipo y retirados respecto de la carga anterior, y guarda el saldo anterior para ver quién pagó. | Menú *Cargar Excel* |
| **¿Pagó o no pagó?** Cada operación muestra cuánto bajó o subió su saldo desde la carga anterior; la cartera se filtra por "bajó el saldo", "subió", "aumentó la mora" o "asignadas en la última carga". | *Cartera* y ficha del socio |
| **Ficha del socio con el resumen de la deuda arriba**: saldo total de la obligación, saldo vencido, cuotas atrasadas, días de mora, calificación de riesgo, juicio (número, tipo y etapa), acuerdo (formal o verbal, próxima cuota) y último pago. | Ficha del socio |
| **Calificación de riesgo A1 a E**: la que envía el core (columna *Calificación*) o, si no viene, calculada con los días de mora y el segmento del crédito según la tabla de la SEPS. Cada pago guarda en qué calificación pagó el socio. | Ficha, *Tablero → Calificación de riesgo* |
| **Leer documentos dentro del CRM**: Word (.docx, .odt; .doc con LibreOffice), PDF, fotos, escaneos, Excel y correos se ven sin descargarlos, con su texto al lado. Las fotos y los PDF escaneados se leen con reconocimiento de texto (Tesseract, en español). Los documentos se buscan por lo que dicen. | Ficha → Documentos, *Documentos cargados* |
| **Reportes de socios/clientes**: cuántos socios/clientes con y sin acuerdo, con número de juicio, acuerdos formales y verbales, actas, promesas, reclamos, y socios/clientes y saldos por calificación, tramo de mora, agencia, producto, responsable, tipo de proceso y etapa. Todo se exporta a Excel. | *Tablero → Socios/clientes* |
| **Tablero de indicadores** de recuperación y de gestión (tasa de recuperación, acuerdos cumplidos e incumplidos, actas, promesas, cobertura, contactabilidad, etapas procesales, información nueva del socio, productividad), exportable a Excel e imprimible a PDF. | Menú *Tablero* |
| **Histórico exportable**: todo el histórico (socios, operaciones, gestiones, acuerdos, cuotas, pagos, documentos, asignaciones y saldos por carga) de toda la cartera o de un solo socio. | *Tablero → Exportar histórico* y botón *Histórico* en la ficha |
| **Información nueva del socio** (teléfonos, direcciones) registrada en el historial y protegida de las cargas del core. | Botón *Datos nuevos* en la ficha |
| **Asignación automática** y equilibrada en cada carga. Respeta al responsable anterior, mantiene un solo responsable por socio y los oficiales solo reciben de su agencia. Permite reasignar a mano o en lote. | Automático; *Cartera* para reasignar |
| **Ficha del socio en una sola pantalla**: datos de contacto, acuerdo vigente (en verde, o en rojo si tiene cuotas vencidas), operaciones, historial completo, acuerdos, documentos y el formulario para registrar la gestión. | Buscador superior |
| **Gestiones prejudiciales** (llamadas, WhatsApp, visitas…) con resultado, promesa de pago y próxima acción. **Gestiones judiciales** con tipo de proceso, etapa procesal, número de juicio y juzgado. No se pueden borrar. | Ficha del socio |
| **Etapas procesales por tipo de proceso** según el COGEP (ejecutivo arts. 347-355, monitorio 356-361, ordinario 289-298, ejecución de sentencias, actas y títulos 362 y ss.), con la nota del artículo. Al elegir el tipo de proceso solo aparecen las etapas comunes y las de ese proceso. Cualquier usuario puede agregar una etapa que falte (p. ej. *Copias para citar*) con «➕ Otra etapa»; queda en la lista para todos con el nombre de quien la agregó. El administrador la revisa, la agrega con su tipo de proceso y nota o la desactiva en *Listas y catálogos*. La carga de Excel acepta la columna «Tipo de proceso». | Ficha del socio · Listas y catálogos |
| **Acuerdos de pago y actas transaccionales** con **plan de pagos libre**: fechas y valores distintos por cuota (ej. 500 cada día 5, un abono extraordinario de 2.000 y luego 500 otra vez), generador de cuotas iguales, carga del plan desde Excel y opción *Modificar plan de pagos*. Los pagos se aplican a las cuotas solos. | Ficha del socio, menú *Acuerdos* |
| **Alertas por correo**: cada mañana el responsable actual de cada socio/cliente recibe su agenda (cuotas de hoy, vencidas y próximas, promesas y acciones). El administrador recibe el resumen de toda la cartera. También se avisa al crear o modificar un acuerdo en un socio/cliente ajeno y al reasignar socios/clientes. | *Alertas por correo* (administración) |
| **Seguimiento de socios/clientes**: vistas de acuerdos con pagos vencidos, pagos de los próximos 7 días, acuerdos vigentes, socios/clientes sin gestión reciente y sin acuerdo. Cada usuario ve lo suyo y el administrador toda la cartera. Exportable. | Menú *Seguimiento* |
| **Alertas**: próximas acciones, promesas incumplidas, cuotas vencidas o por vencer, nuevas asignaciones y operaciones sin gestión. | Menú *Alertas* e *Inicio* |
| **Documentos** (demandas, actas, comprobantes, fotos) por socio u operación. | Ficha del socio |
| **Modelos de actas, acuerdos y notificaciones** en texto o en su propio Word, con campos automáticos (`{{nombre}}`, `{{saldo_total}}`, `{{acuerdo_total_letras}}`, `{{tabla_pagos}}`…). El documento se genera con los datos del socio/cliente y queda guardado en la ficha; también al registrar el acuerdo, en el mismo paso. | Menú *Modelos de documentos*; botón *Generar documento* |
| **Tabla de pagos simulada**: suba el Excel del simulador (reconoce columnas como Fecha de vencimiento, Cuota, Dividendo, Total a pagar), revísela en pantalla y guárdela como plan del acuerdo. Opcional. | Ventana *Nuevo acuerdo / acta* |
| **Correos al socio** preventivos o de cobranza desde un modelo, uno a uno (con vista previa) o a toda una lista de *Seguimiento*. Cada envío queda como gestión. | Botón *Correo al socio*; *Seguimiento → Enviar correo a esta lista* |
| **Reclamos ante la SEPS** u otras instancias: se registran, se adjunta la resolución y se califican como *fundado* (negociación especial, opcionalmente solo la administración gestiona) o *sin fundamento* (gestión normal). Los acuerdos derivados de un reclamo se marcan en todas las listas. | Botón *Registrar reclamo*; menú *Reclamos SEPS* |
| **En el celular**: se instala como aplicación (Android e iPhone), con menú y barra inferior para el teléfono, ubicación GPS y foto en las visitas de campo. | *Instalar en el celular* |
| **Exportar a Excel**: cartera, gestiones, acuerdos, cuotas y resultado de cada carga, respetando los filtros. | Botón verde en cada lista |
| **Registro individual de socios**: para quien no está en la base (por ejemplo, viene a firmar un acuerdo). Solo cédula (validada) y nombres son obligatorios; el resto se completa después. Si no hay número de operación se usa uno provisional. Cuando el socio llega en una carga masiva, el socio/cliente se une solo, se completan los datos faltantes y no se cambia lo registrado a mano ni el acuerdo. | Menú *Registrar socio*; botón *Completar datos* en la ficha |
| **Condonación**: cada acuerdo guarda la deuda reconocida, el valor condonado y el motivo; las cargas del core no los cambian. | Ventana *Nuevo acuerdo / acta* |
| **Actas con datos propios del socio/cliente**: los campos del modelo que no están en la base (antecedentes, controversia, liquidación, estado civil…) se piden al generar; las tablas pegadas desde Excel salen como tablas en Word. Incluye el modelo de acta con procurador judicial. | *Generar documento* |
| **Datos de la institución** (RUC, domicilio, gerente, procurador, correos, logo) para los documentos. | *Datos de la institución* (administrador) |
| **Varias entidades** en su propio servidor o en uno compartido, cada una con su base, usuarios, documentos y administrador, sin que una vea la información de la otra ni sepa que existe. Consola privada del creador. | Ver abajo *Trabajar con varias entidades* |
| **Cumplimiento normativo** (LODC art. 49, norma SPDP 2026, LOPDP): días, horario, feriados y una gestión diaria por medio; con quién se habló; sin negociar con terceros; medios que el socio pidió no usar. Impide o advierte con justificación. | *Cumplimiento normativo* y formulario de gestión |
| **Informe de gestiones para la SEPS**: Word y Excel con marco normativo, cumplimiento, gestiones históricas y actuales (de cobranza y judiciales), responsables, acuerdos, pagos, reclamos y documentos. | Botón *Informe SEPS* en la ficha |
| **Gestión de cobranza y avance procesal a la vez** en un socio demandado. | Formulario de gestión |
| **Alerta de abandono** (COGEP arts. 245-246): correo al responsable y a la administración a los 4 y 5 meses sin avance procesal útil. | Automático; *Alertas* |
| **Mi lista de hoy**: a quién gestionar primero, ponderado en porcentajes por estado de cartera, con el motivo, la provisión estimada y el botón *Siguiente socio*. | Menú *Mi lista de hoy* |
| **Plazos y audiencias** con días hábiles y feriados, alertas y agenda. **Gastos judiciales** (peritajes, publicaciones) con alerta de pago. | Ficha; menús *Plazos y audiencias* y *Gastos judiciales* |
| **Metas y comparativo** de abogados, empresas, gestores y oficiales. | *Metas y comparativo* |
| **WhatsApp con modelos** que respeta la norma y registra la gestión. | Botón *WhatsApp* en la ficha |
| **Seguridad y respaldos**: bitácora de accesos, bloqueo por intentos, respaldo diario automático. **Ayuda** dentro del CRM y atajo de búsqueda (tecla /). | *Bitácora*; `flask --app app respaldar`; *Ayuda* |
| **Asignar cartera** sin responsable: al azar y equilibrado (socios/clientes, operaciones o monto) entre los usuarios que elija, con filtros por agencia, ciudad, producto, mora o saldo; todo a un usuario, a uno nuevo o socio por socio; con vista previa. | *Asignar cartera*; carga "dejar sin asignar" |
| **Doble asignación con autorización**: la carga se detiene si un socio ya tiene otro responsable (pasar, mantener a los dos o excluir). | *Cargar Excel* |
| **Avisos al socio**: recordatorio de pago (cartera preventiva) y aviso amistoso de mora (cartera temprana) por correo, WhatsApp o SMS, automáticos o desde la ficha. Proveedor configurable en pantalla (Twilio, Meta o webhook). Alerta de pago próximo. | *Avisos al socio*; botón *Aviso de pago o mora* |
| **Usuarios ilimitados** por rol, creación en lote desde Excel, jefes de agencia que administran a sus oficiales. | *Usuarios* |
| **Integración con cualquier core**, del más antiguo al más moderno: archivos Excel, .xls, CSV/TXT, ancho fijo (AS/400, COBOL), FoxPro .dbf, XML y JSON; **perfiles por core**; **carpeta de intercambio** automática; **API REST** con descripción OpenAPI y **eventos en línea** (webhook firmado o consulta). | *Integración* y `docs/INTEGRACION_CORES.md` |
| **Doble factor** de ingreso con app autenticadora (exigible a administradores y líderes) y cambio obligatorio de la clave temporal. | *Doble factor* (arriba a la derecha) |
| **Bitácora** de cargas, reasignaciones, usuarios y acuerdos. | *Bitácora* |

### Roles

| Rol | Ve | Puede |
|---|---|---|
| Administrador | Todo | Todo: usuarios, catálogos, cargas, API |
| Líder | Todo | Cargar cartera, reasignar, ver productividad y bitácora |
| Jefe de agencia | Cartera de su agencia | Crear y administrar oficiales de crédito de su agencia |
| Abogado | Su cartera asignada (judicial por defecto) | Registrar gestiones, acuerdos, pagos y documentos |
| Empresa de cobranza / Gestor / Oficial de crédito | Su cartera asignada (extrajudicial por defecto) | Igual que el abogado |

No hay límite de usuarios por rol.

## Instalación rápida (para probar en una computadora)

Requisito: tener [Python 3.11 o superior](https://www.python.org/downloads/) instalado
(en Windows, marque "Add Python to PATH" al instalar).

1. Descargue este repositorio (botón verde **Code → Download ZIP** en GitHub) y descomprímalo.
2. **Windows:** doble clic en `iniciar.bat`. **Linux/Mac:** ejecute `./iniciar.sh`.
3. La primera vez se instala todo y aparece la **clave del administrador**: anótela.
4. Abra el navegador en <http://localhost:8000> e ingrese con el usuario `admin`.

Para cargar datos de ejemplo y probar con varios usuarios (clave `demo12345`):

```
.venv\Scripts\flask --app app demo        (Windows)
.venv/bin/flask --app app demo            (Linux/Mac)
```

Si olvida la clave del administrador: `flask --app app crear-admin` genera una nueva.

## Primeros pasos

1. **Usuarios:** cree los abogados, empresas, gestores, líderes y jefes de agencia
   (uno por uno o *Crear varios desde Excel*). Los jefes de agencia crean a sus oficiales.
2. **Cargar Excel:** descargue la plantilla o use directamente el reporte del core
   (se reconocen nombres de columna habituales como *Identificación*, *Crédito*, *Saldo*, *Oficina*).
   Elija **Judicial** o **Extrajudicial** y suba el archivo. Cada carga completa debe traer
   toda la cartera vigente de ese tipo.
3. Cada usuario entra y ve **su cartera y sus alertas**. Busca al socio, registra la gestión
   en la misma pantalla y, si corresponde, registra el acuerdo o el acta.
4. Líderes y administración exportan a Excel lo que necesiten.

## Trabajar con varias entidades (en reserva)

Ninguna entidad puede ver la información de otra ni saber que otra también usa el CRM. Hay dos formas:

**A. En los servidores de la propia entidad.** Se instala el programa solo, sin lista de entidades:
esa instalación no contiene ni conoce a ninguna otra. Paso a paso (Docker + PostgreSQL, o Windows/Linux
sin Docker) en [docs/INSTALACION.md](docs/INSTALACION.md).

**B. En su servidor, compartido por varias entidades.**
1. Copie `entidades.ejemplo.json` a `instance/entidades.json`. Para cada entidad ponga una clave, el
   nombre y, de preferencia, su propio dominio (`"dominio": "crm.entidad.fin.ec"`). Con dominio, la
   entidad entra solo por esa dirección. Sin dominio entra por una ruta (`/clave/`): use entonces claves
   difíciles de adivinar, porque la dirección es lo único que la distingue. Opcional: en `config`, su
   propia base PostgreSQL (`DATABASE_URL`), su correo (`MAIL_*`) u otros valores.
2. Active su consola privada de creador: ejecute `flask --app app clave-creador`, escriba su clave y
   copie la línea `CRM_CREADOR_CLAVE_HASH=…` en el `.env` del servidor (se guarda solo el hash, nunca la
   clave). Opcional: `CRM_CREADOR_RUTA` (ruta distinta de `/creador`) y `CRM_CREADOR_DOMINIO` (la consola
   solo responde en ese dominio).
3. Inicie el CRM (`python app.py`) y entre a la consola (`/creador/`). Ahí ve cuántas entidades usan el
   CRM, sus direcciones, usuarios y administradores, crea el administrador de cada una (con clave
   temporal que se cambia al primer ingreso) y restablece su clave si la olvida. La consola no muestra
   la cartera de ninguna entidad.
4. Para actualizar después de una nueva versión, ejecute `actualizar-db` con cada `CRM_ENTIDAD`.

La dirección principal no lista entidades. Dentro de una entidad no hay ningún enlace ni mención a otra,
y su sesión (cookie) solo viaja a su propia dirección. El administrador de cada entidad maneja
únicamente la suya: usuarios, cartera, modelos y configuración. Sin `entidades.json` el CRM funciona como
una sola entidad.

## Configurar los correos de alerta

1. En el archivo `.env` complete `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`,
   `MAIL_FROM` y `MAIL_USE_TLS` (vea `.env.ejemplo`). Sirve Office 365, Gmail o el correo de la cooperativa.
2. Registre el email de cada usuario en *Usuarios*: las alertas van al correo del responsable asignado.
3. La hora del envío diario se define con `CRM_HORA_CORREOS` (por defecto 07:00). También se puede
   enviar a mano desde *Alertas por correo* o con `flask --app app enviar-alertas`.
4. Si actualiza desde una versión anterior, ejecute una vez `flask --app app actualizar-db`.

## Guías

- [Guía práctica de uso](docs/GUIA_DE_USO.md) para los usuarios.
- [Guía de funcionamiento](docs/GUIA_DE_FUNCIONAMIENTO.md) para el administrador de cada entidad.
- [Guía para el área de sistemas](docs/GUIA_SISTEMAS.md) de cada entidad.
- [Dominio propio por entidad](docs/DOMINIO_PROPIO.md) en el servidor compartido (uso interno del creador).

## Publicarlo para todos los usuarios

Para que lo usen abogados y empresas externas, el CRM debe estar en un servidor con dirección web
propia y HTTPS. Opciones habituales:

- **Servidor de la cooperativa** (Windows o Linux): copie la carpeta, defina las variables del
  archivo `.env.ejemplo` (sobre todo `SECRET_KEY`) y ejecute `python app.py` como servicio, detrás
  de IIS o Nginx con certificado HTTPS.
- **Nube con Docker** (Render, Railway, Azure, AWS, etc.): el `Dockerfile` ya está listo. Monte un
  volumen en `/app/instance` para no perder la base ni los documentos.

Para muchos usuarios simultáneos se recomienda PostgreSQL:
`DATABASE_URL=postgresql://usuario:clave@servidor/crm` (el controlador ya viene en `requirements.txt`). Detrás de un proxy HTTPS defina `CRM_DETRAS_DE_PROXY=1` y `CRM_HOST=127.0.0.1`.

**Respaldos:** copie a diario la carpeta `instance/` (contiene la base `crm.db` y los documentos),
o use el respaldo propio de PostgreSQL.

## Cómo está organizado el código

```
app.py              Punto de entrada (arranca el servidor)
config.py           Configuración (base de datos, zona horaria, moneda, días de alertas…)
crm/
  models.py         Tablas: usuarios, socios, operaciones, gestiones, acuerdos, cuotas, pagos, documentos…
  importer.py       Lectura del Excel, comparación con la carga anterior y asignación automática
  servicios.py      Reglas de negocio: registrar gestión, crear acuerdo con cuotas, aplicar pagos
  alertas.py        Cálculo de alertas
  tablero.py        Indicadores del tablero (recuperación, gestión, socios/clientes, riesgo) y exportación del histórico
  riesgo.py         Calificación de riesgo A1…E (tabla SEPS por segmento) 
  views.py          Pantallas principales (inicio, búsqueda, ficha, cartera, cargas, gestiones, acuerdos)
  admin.py          Usuarios, catálogos, llaves de API, bitácora
  api.py            API para el core financiero
  conectores.py     Lectura de archivos de cualquier core y perfiles
  intercambio.py    Carpeta de intercambio y eventos en línea (webhooks)
  doble_factor.py   Código del celular al ingresar (TOTP)
  auth.py           Ingreso y permisos por rol
  exportar.py       Generación de archivos Excel
  seed.py           Listas iniciales (tipos de gestión, estados procesales…) y datos de demostración
  templates/        Pantallas en HTML (lo que ve el usuario)
  static/           Estilos y librerías (Bootstrap, iconos), sin depender de internet
tests/              Pruebas automáticas
docs/GUIA_DE_USO.md            Guía práctica para los usuarios
docs/GUIA_DE_FUNCIONAMIENTO.md  Cómo funciona y qué configura el administrador
docs/GUIA_SISTEMAS.md           Guía para el área de sistemas de cada entidad
docs/INSTALACION.md             Instalación en los servidores de una entidad
docs/DOMINIO_PROPIO.md          Dominio propio por entidad en el servidor compartido (uso interno)
docs/API.md         Guía de integración para el equipo de sistemas
docs/INTEGRACION_CORES.md  Caminos de integración, formatos y cores del mercado
docs/CAMBIOS_POR_ENTIDAD.md Funciones, normas y paquetes de cada entidad (uso interno del creador)
docs/COMPARATIVO.md Comparativo con CRM de cobranza del mercado e ideas para siguientes versiones
```

Tecnologías: Python 3, Flask, SQLAlchemy (SQLite o PostgreSQL), Bootstrap 5, Chart.js y openpyxl. Son
herramientas gratuitas, muy usadas y documentadas, así que cualquier programador puede mantenerlo.

## Cómo hacer ajustes

Muchos cambios **no requieren programar**:
- Tipos de gestión, resultados, estados procesales y tipos de documento: menú *Listas y catálogos*.
- Días para alertas, zona horaria, moneda, nombre de la institución: archivo `.env`.
- Quién recibe cartera y cuánta: editar el usuario (*Recibe cartera* y *Peso*).

Cambios típicos en el código:
- **Agregar un campo** (p. ej. "Score" en la operación): en `crm/models.py` agregue la columna,
  en `crm/importer.py` agréguelo a `COLUMNAS` para leerlo del Excel, muéstrelo en
  `crm/templates/socios/ficha.html` y ejecute `flask --app app actualizar-db`.
- **Aceptar otro nombre de columna del core**: agréguelo a la lista correspondiente en
  `COLUMNAS` (`crm/importer.py`).
- **Cambiar la regla de asignación**: clase `Repartidor` en `crm/importer.py`.
- **Nueva alerta**: función `calcular_alertas` en `crm/alertas.py`.
- **Nuevo indicador del tablero**: función `indicadores` en `crm/tablero.py` y la plantilla `crm/templates/tablero.html`.

**Si ya tenía una base de datos de una versión anterior**, después de actualizar el código ejecute
`flask --app app actualizar-db` para agregar las columnas nuevas sin perder datos.

Después de cualquier cambio en el código, ejecute las pruebas: `pytest -q`.

## Supuestos de esta primera versión

- País Ecuador: cédula de 10 dígitos (se recuperan ceros iniciales que Excel borra), dólares y
  hora de Guayaquil. Se cambia en `.env`.
- Una carga = un tipo de cartera. Una operación que aparece en la carga del otro tipo cambia de
  cartera (p. ej. pasa a judicial) y se reasigna.
- Cada empresa de cobranza es un usuario. Si una empresa necesita varios usuarios propios, se
  puede agregar el concepto de "empresa" con sus gestores.
- Las gestiones no se editan ni se borran (trazabilidad). Un acuerdo nuevo anula el vigente de la
  misma operación.

## Versión de prueba en la nube (Render, gratis)

Para probar ManzCore 360 desde un link con **datos ficticios** (nunca cartera real):

1. Cree una cuenta en https://render.com entrando con su cuenta de GitHub y permita el acceso a este repositorio.
2. En Render: **New > Blueprint**, elija este repositorio y la rama con el archivo `render.yaml`.
3. Render pide dos claves: `CRM_ADMIN_CLAVE` (clave temporal del usuario `admin`; se cambia al primer ingreso)
   y `CRM_DEMO_CLAVE` (clave de los usuarios de ejemplo: lider1, abogado1, gestor1, etc.).
4. Al terminar, Render da un link `https://manzcore360-prueba.onrender.com` (o parecido), con HTTPS.

Límites del plan gratuito: se duerme tras 15 minutos sin uso (el primer ingreso tarda cerca de un minuto),
la base gratuita vence a los 30 días y los documentos subidos se borran cuando el servicio se reinicia.
