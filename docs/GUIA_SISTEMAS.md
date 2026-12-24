# Guía para el área de sistemas

Dirigida al equipo de tecnología de la institución. Cubre el acceso, el dominio, la integración con el
core, la seguridad y, si la institución lo decide, la instalación en sus propios servidores.

## 1. Qué es y cómo funciona

- Aplicación web (Python 3 + Flask). Se usa desde el navegador en computadoras y celulares; también se
  instala en el celular como aplicación (PWA). No requiere instalar nada en los equipos de los usuarios.
- Base de datos propia de la institución (PostgreSQL o SQLite) y carpeta propia de documentos.
- La información de la institución está aislada: base, documentos, usuarios, sesiones y configuración
  son exclusivos de ella.
- Todo el tráfico va por HTTPS.

## 2. Modalidad A: servicio alojado (dominio propio de la institución)

El CRM corre en el servidor del proveedor y la institución entra con **su propio dominio**, por
ejemplo `https://crm.suinstitucion.fin.ec`. Lo único que hace sistemas es crear un registro DNS:

1. Entre al panel donde administra el DNS de su dominio (el registrador o su propio servidor DNS).
2. Cree **uno** de estos registros, con el valor que le entregue el proveedor:

   | Tipo | Nombre | Valor |
   |---|---|---|
   | `A` | `crm` | Dirección IP del servidor (p. ej. `203.0.113.10`) |
   | `CNAME` | `crm` | Nombre del servidor (p. ej. `servidor.proveedor.com`) |

3. Avise al proveedor. El certificado HTTPS se emite solo en unos minutos (Let's Encrypt), cuando el
   registro ya se propagó. Puede comprobarlo con `nslookup crm.suinstitucion.fin.ec`.

No hace falta abrir puertos en la red de la institución ni instalar nada.

**Si su política exige su propio certificado** (por ejemplo, un comodín corporativo), entréguelo al
proveedor por un medio seguro.

## 3. Modalidad B: instalación en los servidores de la institución

Paso a paso completo en `docs/INSTALACION.md`. En resumen:

- **Docker (recomendado):** `docker compose up -d` levanta el CRM y PostgreSQL. Requisitos mínimos:
  2 vCPU, 4 GB de RAM, 40 GB de disco (más el espacio de documentos).
- **Sin Docker:** Python 3.12 o superior, `pip install -r requirements.txt`, `python app.py` como
  servicio (systemd en Linux; en Windows, WinSW o NSSM).
- Publique el puerto 8000 detrás del proxy HTTPS de la institución (Nginx, IIS, Apache, Caddy o el
  balanceador). Con proxy, defina `CRM_DETRAS_DE_PROXY=1` y `CRM_HOST=127.0.0.1`.
- Cree el administrador con `flask --app app crear-admin --usuario admin`.
- La instalación no envía datos a ningún servidor externo.

### Variables de configuración principales

| Variable | Para qué |
|---|---|
| `SECRET_KEY` | Clave larga al azar para firmar sesiones. Obligatoria. |
| `DATABASE_URL` | Base de datos, p. ej. `postgresql://usuario:clave@servidor/crm`. |
| `CRM_URL_PUBLICA` | Dirección pública, para los enlaces de los correos. |
| `CRM_DETRAS_DE_PROXY` | `1` si está detrás de un proxy HTTPS (activa cookies seguras). |
| `CRM_HOST`, `PORT` | Dirección y puerto donde escucha (por defecto `0.0.0.0:8000`). |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_FROM`, `MAIL_USE_TLS` | Correo para alertas (Office 365, Gmail o servidor propio). |
| `CRM_REMITENTE_USUARIO` | `1` (por defecto): los correos al socio salen desde el correo institucional del usuario si es del mismo dominio que `MAIL_FROM`. La cuenta `MAIL_USERNAME` necesita permiso de **enviar como** (*Send As* en Microsoft 365 o Exchange; alias o relay autorizado en otros servidores) sobre esos usuarios. Si el servidor lo rechaza, el correo sale de la cuenta general con el nombre del usuario y *Responder a* su dirección. `0`: siempre desde la cuenta general. |
| `CRM_HORA_CORREOS` | Hora de la agenda diaria (por defecto 07:00). |
| `CRM_SESION_MINUTOS` | Minutos de inactividad antes de cerrar sesión (por defecto 60). |
| `MAX_UPLOAD_MB` | Tamaño máximo de archivo (por defecto 100; los cortes completos del core pueden pasar de 50 MB). |
| `CRM_HORA_RESPALDO` | Hora del respaldo diario (por defecto 02:00). |
| `CRM_DIAS_RESPALDO` | Días que se conservan los respaldos (por defecto 30). |
| `CRM_CARPETA_RESPALDOS` | Carpeta de respaldos (por defecto `instance/respaldos`). |
| `CRM_SIN_MENSAJES` | `1` = no envía SMS ni WhatsApp de verdad (quedan como simulados). Para pruebas. |
| `CRM_FIRMA_REVOCACION` | `1` (por defecto) consulta en línea (OCSP/CRL) si el certificado de una firma electrónica fue revocado. `0` si el servidor no tiene salida a Internet. |
| `CRM_MAPA_MOSAICOS` | Capa de calles de los mapas (por defecto OpenStreetMap). Para uso intensivo, un proveedor propio de mosaicos. |
| `CRM_PG_DUMP` | Ruta de `pg_dump` si no está en el PATH (Windows: `C:\Program Files\PostgreSQL\16\bin\pg_dump.exe`). |

### Actualizaciones

1. Respalde la base y la carpeta `instance/`.
2. Reemplace el código por la versión nueva.
3. Ejecute `flask --app app actualizar-db` (agrega tablas y columnas nuevas sin borrar datos).
4. Reinicie el servicio.

### Respaldos

- El CRM respalda solo cada día la base (SQLite o PostgreSQL con `pg_dump`) y los documentos en la
  carpeta de respaldos, y borra los de más de 30 días. Manual: `flask --app app respaldar`.
- Copie esa carpeta fuera del servidor cada día (otro disco o la nube).
- Documentos: la carpeta `instance/` (o el volumen `datos_crm` en Docker).
- Pruebe la restauración al menos una vez al trimestre.

### Compatibilidad

- **Usuarios:** cualquier navegador actual (Chrome, Edge, Firefox, Safari) en Windows, Mac y Linux, y en
  celulares y tabletas Android y iPhone/iPad. En el celular se instala como aplicación desde el navegador
  (Android: Chrome → *Instalar aplicación*; iPhone: Safari → *Compartir* → *Agregar a inicio*); no
  depende de tiendas de aplicaciones.
- **Cámara, GPS y seguimiento en línea** necesitan HTTPS (los navegadores no los permiten sin él). Las
  fotos HEIC del iPhone se convierten a JPG para verse en cualquier equipo.
- **Servidor:** Windows Server o Windows 10/11, Linux o Docker, con Python 3.12 o superior; base de datos
  SQLite (pruebas) o PostgreSQL (recomendado); MySQL o SQL Server son posibles con su controlador y `DATABASE_URL`.
- **Archivos:** PDF, JPG, PNG, WEBP, HEIC, Word, Excel, TXT y correos (MSG/EML). Exportaciones en Excel
  y Word.
- **Otros sistemas:** API REST con llave (docs/API.md) e importación por Excel, para conectar cualquier
  core financiero.

## 4. Integración con el core financiero

Dos caminos, combinables:

1. **Excel:** el reporte de cartera del core se sube en *Cargar Excel*. Reconoce los nombres de columna
   habituales; no hace falta reformatearlo. Una carga completa por tipo (judicial o extrajudicial).
2. **API REST** (detalle en `docs/API.md`): el administrador crea una llave en *Integración (API)* y el
   core envía la llave en la cabecera `X-API-Key: <llave>`. Servicios principales:
   - Envío de la cartera completa (misma lógica que la carga de Excel).
   - Registro de pagos.
   - Registro de gestiones desde otros sistemas (call center, app de campo).
   - Consulta de socios, gestiones, acuerdos y reclamos.

Recomendación: programar el envío de cartera una vez al día o por semana, siempre a la misma hora, y
los pagos en cuanto se acrediten.

## 5. Seguridad

- Claves de usuario guardadas con hash; clave temporal obligatoria de cambiar en el primer ingreso;
  mínimo 10 caracteres con letras y números; bloqueo de 15 minutos tras 5 intentos fallidos.
- Bitácora de accesos a datos personales: consultas de fichas, exportaciones e informes.
- Permisos por rol; cada usuario ve solo su cartera.
- Protección contra falsificación de formularios (CSRF) y cookies `HttpOnly` y `Secure` con HTTPS.
- Cierre de sesión por inactividad.
- Bitácora de acciones importantes.
- Llaves de API revocables en cualquier momento.
- La aplicación no carga librerías de internet (todo se sirve desde el propio servidor).

## 6. Soporte

Ante un problema, envíe al proveedor: la hora aproximada, el usuario afectado, la pantalla y el mensaje
que apareció. No envíe claves ni datos de socios por correo.
