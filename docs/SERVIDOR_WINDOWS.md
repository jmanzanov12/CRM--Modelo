# Instalar el CRM en su servidor Windows (servidor compartido)

**Uso interno del creador.** Paso a paso para dejar el CRM funcionando en Windows Server, con
PostgreSQL, HTTPS y dominio propio para cada entidad, y arrancando solo con el equipo. Complementa a
*Dominio propio por entidad*.

Todos los comandos se escriben en **PowerShell abierto como administrador**.

## 1. Instale los programas

1. **Python 3.12 o superior** (python.org → Downloads → Windows). En el instalador marque
   *Add python.exe to PATH* y elija *Customize installation → Install for all users*.
2. **PostgreSQL 16** (postgresql.org → Download → Windows). Anote la clave del usuario `postgres`.
3. **Caddy** para Windows (caddyserver.com/download, Windows amd64). Guarde `caddy.exe` en
   `C:\caddy\`.
4. **WinSW** (github.com/winsw/winsw → Releases → `WinSW-x64.exe`): convierte el CRM en un servicio
   de Windows.
5. **Tesseract OCR** (gratuito, para leer el texto de fotos y escaneos): instalador de Windows de
   github.com/UB-Mannheim/tesseract/wiki. En *Additional language data* marque **Spanish**. Se instala
   en `C:\Program Files\Tesseract-OCR\` y el CRM lo encuentra solo; si lo instala en otra carpeta,
   ponga en `.env` `TESSERACT_CMD=D:\ruta\tesseract.exe`. Sin Tesseract el CRM funciona igual, pero no
   lee el texto de fotos ni de PDF escaneados.
6. **LibreOffice** (opcional, libreoffice.org): solo para ver dentro del CRM los Word antiguos (.doc).
   Los .docx y los PDF no lo necesitan.

## 2. Cree una base de datos por entidad

Cada entidad tiene su propia base: así su información nunca se mezcla.

```
& "C:\Program Files\PostgreSQL\16\bin\psql.exe" -U postgres
CREATE USER crm WITH PASSWORD 'una-clave-larga';
CREATE DATABASE crm_entidad1 OWNER crm;
CREATE DATABASE crm_entidad2 OWNER crm;
\q
```

## 3. Copie el CRM e instale sus dependencias

Descomprima el CRM en `C:\crm` y ejecute:

```
cd C:\crm
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## 4. Configure las entidades

Cree `C:\crm\instance\entidades.json` (la clave es interna; el dominio es el que creó sistemas de
cada entidad):

```json
{"entidades": [
  {"clave": "entidad1", "nombre": "Cooperativa Uno", "dominio": "crm.entidad-uno.fin.ec",
   "config": {"DATABASE_URL": "postgresql://crm:una-clave-larga@127.0.0.1/crm_entidad1"}},
  {"clave": "entidad2", "nombre": "Cooperativa Dos", "dominio": "cobranza.entidad-dos.com",
   "config": {"DATABASE_URL": "postgresql://crm:una-clave-larga@127.0.0.1/crm_entidad2"}}
]}
```

## 5. Configure el archivo .env

Genere el resumen de su clave de creador (escribe la clave dos veces; no queda guardada en claro):

```
.venv\Scripts\flask --app app clave-creador
```

Cree `C:\crm\.env` con:

```
SECRET_KEY=<texto largo al azar>
CRM_DETRAS_DE_PROXY=1
CRM_HOST=127.0.0.1
PORT=8000
CRM_ESQUEMA=https
CRM_CREADOR_CLAVE_HASH=<lo que mostró el comando anterior>
CRM_CREADOR_DOMINIO=admin.sudominio.com
CRM_PG_DUMP=C:\Program Files\PostgreSQL\16\bin\pg_dump.exe
CRM_CARPETA_RESPALDOS=D:\respaldos-crm
MAIL_SERVER=...
MAIL_PORT=587
MAIL_USERNAME=...
MAIL_PASSWORD=...
MAIL_FROM=...
```

Para el `SECRET_KEY`: `python -c "import secrets;print(secrets.token_hex(32))"`.

El correo es necesario para las alertas (acuerdos, plazos, gastos y abandono del juicio).

## 6. Pruebe a mano

```
.venv\Scripts\python app.py
```

Abra `http://127.0.0.1:8000` en el mismo servidor: debe salir la página neutra. Cierre con Ctrl+C.

## 7. Deje el CRM como servicio

Copie `WinSW-x64.exe` como `C:\crm\crm-servicio.exe` y cree al lado `C:\crm\crm-servicio.xml`:

```xml
<service>
  <id>crm-cobranza</id>
  <name>ManzCore 360</name>
  <description>CRM de cobranza</description>
  <executable>C:\crm\.venv\Scripts\python.exe</executable>
  <arguments>app.py</arguments>
  <workingdirectory>C:\crm</workingdirectory>
  <startmode>Automatic</startmode>
  <onfailure action="restart" delay="10 sec"/>
  <log mode="roll-by-size"/>
</service>
```

```
C:\crm\crm-servicio.exe install
C:\crm\crm-servicio.exe start
```

El CRM arranca solo con Windows y se reinicia si falla. Sus registros quedan en `C:\crm\`.

## 8. Caddy (HTTPS y dominios)

Cree `C:\caddy\Caddyfile` con todos los dominios en una línea:

```
crm.entidad-uno.fin.ec, cobranza.entidad-dos.com, admin.sudominio.com {
    reverse_proxy 127.0.0.1:8000
}
```

Regístrelo como servicio (comando de la documentación oficial de Caddy):

```
sc.exe create caddy start= auto binPath= "C:\caddy\caddy.exe run --config C:\caddy\Caddyfile"
sc.exe start caddy
```

Cuando cambie el Caddyfile: `C:\caddy\caddy.exe reload --config C:\caddy\Caddyfile`.

## 9. Abra el firewall (solo 80 y 443)

```
New-NetFirewallRule -DisplayName "CRM HTTP y HTTPS" -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow
```

No abra el puerto 8000: el CRM solo atiende a Caddy. Si el servidor está detrás de un router o en la
nube, redirija ahí también los puertos 80 y 443 a este servidor.

## 10. Primer ingreso de cada entidad

1. Abra `https://admin.sudominio.com/creador/` e ingrese con su clave de creador.
2. Cree el administrador de cada entidad y entréguele la clave temporal por un medio seguro.
3. Compruebe que `https://crm.entidad-uno.fin.ec` muestra el ingreso de esa entidad y que
   `https://crm.entidad-uno.fin.ec/creador/` dice «no encontrado».

## 11. Respaldos

El CRM respalda cada día a las 02:00 las bases y los documentos en `CRM_CARPETA_RESPALDOS` y guarda
30 días. Use un disco distinto del sistema y, además, copie esa carpeta fuera del servidor
(otra unidad de red o la nube), por ejemplo con una tarea programada de `robocopy`.

Respaldo manual de una entidad: `$env:CRM_ENTIDAD="entidad1"; .venv\Scripts\flask --app app respaldar`

## 12. Actualizar el CRM

```
C:\crm\crm-servicio.exe stop
```

1. Reemplace los archivos del CRM **sin tocar** `instance\` ni `.env`.
2. `.venv\Scripts\pip install -r requirements.txt`
3. Por cada entidad: `$env:CRM_ENTIDAD="entidad1"; .venv\Scripts\flask --app app actualizar-db`
4. Una sola vez, para que los documentos ya cargados se puedan buscar por su texto:
   `$env:CRM_ENTIDAD="entidad1"; .venv\Scripts\flask --app app leer-documentos`

```
C:\crm\crm-servicio.exe start
```

## Si algo falla

| Síntoma | Qué revisar |
|---|---|
| El sitio no abre desde fuera | Puertos 80/443 en el firewall y en el router; `nslookup` del dominio. |
| El navegador dice que no es seguro | El DNS aún no apunta al servidor; revise el registro de Caddy con `C:\caddy\caddy.exe run --config C:\caddy\Caddyfile` (detenga antes el servicio). |
| «Bad Gateway» | El servicio del CRM está detenido: `C:\crm\crm-servicio.exe status`. |
| No llegan correos de alertas | Datos `MAIL_*` del `.env`; reinicie el servicio después de cambiarlos. |
| El respaldo falla | Ruta de `CRM_PG_DUMP`. |

## Corte diario de cartera desde una carpeta compartida

1. Cree o comparta la carpeta donde se deja cada día el reporte de cartera del core (puede tener subcarpetas por mes,
   por ejemplo `Cartera Alianza\12 DICIEMBRE\Cartera 19 diciembre 2026 8 am.xlsx`).
2. Dé permiso de **lectura** sobre esa carpeta a la cuenta con la que corre el servicio del CRM (WinSW). Si es una
   carpeta de red, use la ruta completa `\\servidor\compartida\Cartera Alianza`, no una letra de unidad.
3. En el CRM: **Carga masiva de cartera → Corte diario automático**, escriba la carpeta, el tipo de cartera, marque
   **Activado** y pulse **Revisar la carpeta ahora** para probar.

El CRM revisa la carpeta cada 10 minutos y carga solo el archivo más nuevo, como carga completa con asignación
automática. No mueve ni borra los archivos. El resultado queda en la misma pantalla y en el historial de cargas.
