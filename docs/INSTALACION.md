# Instalar el CRM en los servidores de una entidad

Esta instalación es solo para una entidad: no lleva lista de entidades, ni datos, ni claves de nadie
más. La entidad es dueña de su servidor, de su base de datos y de sus documentos.

## Opción 1: Docker con PostgreSQL (recomendada)

Requisitos: un servidor Linux o Windows con Docker y Docker Compose.

1. Copie la carpeta del programa al servidor (sin la carpeta `instance/`, que guarda datos de otras
   instalaciones; el archivo `.dockerignore` ya la deja fuera de la imagen).
2. Cree la configuración:
   - `crm.env`: copie `crm.env.ejemplo` y complete `SECRET_KEY` (clave larga al azar), el nombre de la
     institución, la dirección pública y el correo.
   - `.env` (en la misma carpeta): una sola línea `CLAVE_BASE=<clave de la base PostgreSQL>`.
3. Inicie: `docker compose up -d`. El CRM queda en el puerto 8000.
4. Cree el administrador de la entidad:
   `docker compose exec crm flask --app app crear-admin --usuario admin`
   (muestra una clave temporal que se cambia en el primer ingreso).
5. Publique el puerto 8000 detrás del proxy HTTPS de la entidad (Nginx, IIS, Apache, Caddy o el
   balanceador que use), con su dominio, por ejemplo `https://crm.entidad.fin.ec`. Agregue en `crm.env`
   la línea `CRM_DETRAS_DE_PROXY=1`. El proxy debe enviar las cabeceras `X-Forwarded-Proto` y
   `X-Forwarded-Host` (Caddy lo hace solo; en Nginx: `proxy_set_header Host $host;` y
   `proxy_set_header X-Forwarded-Proto $scheme;`).

Actualizar a una versión nueva: reemplace la carpeta del programa, y luego
`docker compose up -d --build` y `docker compose exec crm flask --app app actualizar-db`.

Respaldos: la base está en el volumen `datos_db` (use `pg_dump`) y los documentos en `datos_crm`.

## Opción 2: sin Docker (Windows o Linux)

1. Instale Python 3.12 o superior.
2. `pip install -r requirements.txt`
3. Copie `.env.ejemplo` como `.env` y complete los valores. Para PostgreSQL (el controlador ya viene incluido) ponga
   `DATABASE_URL` (por ejemplo `postgresql://usuario:clave@servidor/crm`). Sin `DATABASE_URL` usa un
   archivo SQLite en `instance/`.
4. `flask --app app crear-admin --usuario admin`
5. `python app.py` (Waitress, puerto 8000; cámbielo con `PORT`). En Windows también sirve `iniciar.bat`.

## Integración con el core de la entidad

El CRM recibe cartera, pagos y gestiones por la API (`docs/API.md`) o por carga de Excel. El
administrador de la entidad crea la llave de la API en *Integración (API)*.

## Reserva

- La instalación no envía datos a ningún otro servidor ni consulta a otras instalaciones.
- Solo el administrador de la entidad (y los usuarios que él cree) tienen acceso.
