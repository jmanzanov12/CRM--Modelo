# Integración con cores financieros

El CRM no depende de un core en particular. Ofrece cuatro caminos, del más simple al más moderno, y
cada entidad usa el que su core permita. Se pueden combinar (por ejemplo, la cartera por archivo cada
noche y los pagos en línea por la API).

| Camino | Para qué core | Qué hace el área de sistemas | ¿En línea? |
|---|---|---|---|
| **1. Archivo en pantalla** (*Cargar cartera*) | Cualquiera, incluso si solo imprime reportes a Excel o texto | Nada: el usuario sube el reporte | No (cuando se sube) |
| **2. Carpeta de intercambio** | Cores antiguos o sin API: COBOL, AS/400 (IBM i), FoxPro, Clipper, Informix, Progress, Oracle Forms | Programar que el core deje sus reportes en una carpeta compartida o SFTP | Casi: cada 5 minutos (configurable) |
| **3. API REST** | Cores con servicios web: REST, SOAP con un pequeño adaptador, o un bus (BizTalk, MuleSoft, WSO2) | Llamar a `POST /api/v1/cartera` y `POST /api/v1/pagos`; leer `GET /api/v1/gestiones` | Sí |
| **4. Eventos en línea** | Cores modernos o en la nube | Recibir el *webhook* firmado o leer `GET /api/v1/eventos?desde=<id>` cada pocos segundos | Sí, al instante |

## 1 y 2. Formatos de archivo que el CRM lee

| Formato | Típico de | Notas |
|---|---|---|
| Excel `.xlsx` / `.xlsm` | Cualquier core actual | Busca la fila de encabezados en las primeras 10 filas |
| Excel 97-2003 `.xls` | Cores y reportes de hace 15 años o más | Ya no hace falta abrirlo y guardarlo como .xlsx |
| Texto `.csv` `.txt` `.prn` `.dat` | Casi todos los cores | Detecta el separador (`;` `,` `|` tabulador) y la codificación (UTF-8 o Windows-1252/ANSI) |
| Ancho fijo | AS/400, COBOL, mainframe | Se describe una vez en un **perfil**: campo, posición inicial y largo |
| dBase / FoxPro `.dbf` | Sistemas en Visual FoxPro o Clipper | Lector propio, sin instalar nada |
| XML | Servicios SOAP, exportaciones de Oracle o SQL Server | Toma el elemento que se repite como fila |
| JSON | Cores en la nube | Lista de registros |

**Montos:** acepta `1.234,56`, `1,234.56`, `$ 1234.56` y, con un perfil, montos sin punto decimal
(`000012345` = 123,45, típico de COBOL) y con signo al final (`12345-`).

**Fechas:** `dd/mm/aaaa`, `aaaa-mm-dd`, `aaaammdd` (texto o número), número de serie de Excel y, con un
perfil, `CAAMMDD` del AS/400, fecha juliana `AAAADDD`, `mm/dd/aaaa` y `dd-MMM-aaaa` de Oracle. Las fechas
`00000000` se toman como vacías.

### Perfiles del core

*Administración → Integración → Perfiles del core.* Se sube un archivo de ejemplo, el CRM muestra las
columnas que encontró con sus valores y sugiere a qué dato corresponde cada una; el administrador corrige
lo necesario y guarda. Desde ese momento el perfil se elige al cargar la cartera o en la carpeta de
intercambio. No hay que pedir al proveedor del core que cambie su reporte.

### Carpeta de intercambio

*Administración → Integración → Carpeta de intercambio.* Estructura:

```
intercambio\
  entrada\      el core deja aquí sus archivos
  procesados\   el CRM mueve aquí lo procesado, con un .log del resultado
  errores\      lo que no se pudo procesar, con el motivo en el .log
  salida\       lo que el CRM entrega al core
```

Nombres de archivo de entrada:

| Empieza con | Qué hace |
|---|---|
| `cartera_extrajudicial` | Carga completa de cartera extrajudicial (lo que no venga se retira) |
| `cartera_judicial` | Carga completa de cartera judicial |
| …con `parcial` en el nombre | Solo agrega o actualiza; no retira nada |
| `pagos` | Pagos del core: `numero_operacion`, `monto`, `fecha`, `referencia` (se aplican a las cuotas del acuerdo vigente; la referencia evita duplicados) |

El CRM espera 20 segundos después de la última modificación del archivo, para no leer uno que el core
todavía está copiando. Las **dobles asignaciones se excluyen** (como en la API) hasta que la
administración las revise.

En `salida\` el CRM deja `gestiones_AAAAMMDD_HHMMSS.csv` (solo las gestiones nuevas desde la última vez,
con promesas de pago) y `acuerdos_vigentes.csv` (foto actual de acuerdos vigentes e incumplidos, con su
próxima cuota). Separador y codificación se eligen en pantalla (UTF-8 o ANSI para sistemas antiguos).

La carpeta puede ser local, una carpeta compartida de Windows (`\\servidor\intercambio`) o una carpeta
que reciba archivos por SFTP. El CRM la revisa solo cada pocos minutos mientras está encendido. También
se puede ejecutar a mano o desde el **Programador de tareas de Windows**:

```
cd C:\crm
set CRM_ENTIDAD=<clave-de-la-entidad>
.venv\Scripts\flask --app app integracion
```

## 3. API REST

Ver [API.md](API.md). La descripción **OpenAPI 3** está en `/api/v1/openapi.json`: se importa en
Postman, Swagger UI, Azure API Management, MuleSoft o el bus que use la entidad. Los listados aceptan
`?formato=csv` para sistemas que solo leen texto.

## 4. Eventos en línea

Cada gestión (incluidas las promesas de pago), acuerdo o acta, cambio de estado de un acuerdo y pago
registrado en el CRM crea un evento en una bandeja de salida (patrón *outbox*). Los pagos que informa el
propio core no se le devuelven. Hay dos formas de recibirlos:

* **Webhook:** el CRM hace `POST` a la dirección configurada con el evento en JSON y las cabeceras
  `X-CRM-Evento`, `X-CRM-Id` (para descartar repetidos) y `X-CRM-Firma: sha256=<HMAC-SHA256 del cuerpo
  con la clave de firma>`. Si el core no responde 2xx, se reintenta cada minuto sin cambiar el orden.
* **Consulta:** `GET /api/v1/eventos?desde=<último id procesado>`. Sirve para cores que no pueden
  recibir llamadas desde fuera (detrás de un firewall).

Los eventos se guardan 90 días.

## Cores del mercado y camino recomendado

No se ha probado el CRM contra la instalación real de ningún core: lo que sigue es lo que se sabe de cada
uno por información pública y el camino que conviene. La prueba definitiva es pedir al área de sistemas
un reporte de cartera de ejemplo y crear el perfil.

| Core | Proveedor y tecnología (información pública) | Camino recomendado |
|---|---|---|
| **Denarius** | Empresa ecuatoriana; core en la nube (SaaS) sobre Microsoft Azure, desarrollado en .NET, usado por bancos y cooperativas | Archivo o carpeta de intercambio de inmediato; API cuando el proveedor habilite servicios web |
| **COBIS** | Cobiscorp; arquitectura orientada a servicios y catálogo *COBIS Open API* | API REST (cartera y pagos) y eventos en línea; carpeta de intercambio mientras tanto |
| **Financial** | Proveedor no confirmado en fuentes públicas | Archivo con perfil; confirmar con el proveedor si expone servicios web |
| Cores ecuatorianos para cooperativas de segmentos 2 a 5 | Varios proveedores locales, muchos en FoxPro, SQL Server u Oracle | Carpeta de intercambio con perfil (ancho fijo o CSV) |
| AS/400 (IBM i), COBOL, mainframe | Reportes de ancho fijo, fechas CAAMMDD, montos sin decimales | Carpeta de intercambio con perfil de ancho fijo |
| Bantotal, Topaz, Temenos Transact (T24), Oracle FLEXCUBE, Infosys Finacle, Mambu | Cores con APIs REST, usados por bancos y cooperativas grandes de la región | API REST y eventos en línea |

## Estándares que sigue la integración

* **ISO 8601** para fechas en la API; **UTF-8** en JSON; CSV según **RFC 4180** con BOM para Excel.
* **OpenAPI 3.0** para describir la API; autenticación por llave en cabecera (las llaves se guardan con hash).
* **HMAC-SHA256** para firmar los webhooks; identificador del evento para entrega idempotente.
* **RFC 6238 (TOTP)** para el doble factor de ingreso.
* Diseño compatible con la idea de dominios de servicio de **BIAN** (cobranza y recuperación como un
  dominio separado del core, que se comunica por mensajes) y con mensajes de pago **ISO 20022** a través
  del core: el CRM no mueve dinero, solo recibe la confirmación del pago.


## Calificación de riesgo

Si el core envía la calificación de cada operación (columna `calificacion`, `calificacion_riesgo` o
`categoria_riesgo`, con valores A1, A2, A3, B1, B2, C1, C2, D o E; se aceptan formas como `A-1`), el CRM
usa esa. Si no la envía, la calcula con los días de mora y el segmento del crédito, según la tabla de la
SEPS para cooperativas y mutualistas (`crm/riesgo.py`). Bancos y empresas con otra tabla deben enviar la
calificación desde su core. Cada pago guarda la calificación y los días de mora de ese día.
