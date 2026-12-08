# Dar dominio propio a cada entidad en el servidor compartido

**Uso interno del creador.** No entregue este documento a las entidades: a ellas entrégueles la
*Guía para el área de sistemas*, que solo les pide crear un registro DNS.

Con dominio propio, cada entidad entra por su dirección (`https://crm.entidad-uno.fin.ec`) y solo por
ella: no hay rutas ni listas que revelen que existen otras.

## Qué se necesita

- El servidor con una **IP pública fija** y los puertos **80 y 443** abiertos.
- **Caddy**, un servidor web gratuito que obtiene y renueva solo los certificados HTTPS. Va delante
  del CRM.
- Que el área de sistemas de cada entidad cree un registro DNS apuntando a su servidor.

## Paso 1. Pida a cada entidad el registro DNS

Pida a sistemas de la entidad un registro `A` con el nombre que elijan (por ejemplo `crm`) y la IP
pública de su servidor. Verifíquelo desde cualquier computadora:

```
nslookup crm.entidad-uno.fin.ec
```

Debe responder con la IP de su servidor. Puede tardar desde minutos hasta unas horas.

Si la entidad no quiere usar su dominio, puede usar uno suyo: `entidad-uno.sudominio.com`.

## Paso 2. Ponga el dominio en el archivo de entidades

En `instance/entidades.json`, agregue `"dominio"` a cada entidad:

```json
{"entidades": [
  {"clave": "entidad1", "nombre": "Cooperativa Uno", "dominio": "crm.entidad-uno.fin.ec"},
  {"clave": "entidad2", "nombre": "Cooperativa Dos", "dominio": "cobranza.entidad-dos.com"}
]}
```

La `clave` no cambia: es el nombre interno de la carpeta de datos. Cambiar o agregar un dominio no
toca la información de la entidad.

## Paso 3. Configure el CRM para trabajar detrás de Caddy

En el archivo `.env` del CRM agregue:

```
CRM_DETRAS_DE_PROXY=1
CRM_HOST=127.0.0.1
CRM_ESQUEMA=https
# Su consola privada solo en su propio dominio:
CRM_CREADOR_DOMINIO=admin.sudominio.com
```

`CRM_HOST=127.0.0.1` hace que el CRM solo atienda a Caddy, nunca directo desde internet.

## Paso 4. Instale Caddy

**Ubuntu o Debian** (comandos oficiales de caddyserver.com/docs/install):

```
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install -y caddy
```

**Windows Server:** siga el documento *Instalar el CRM en su servidor Windows*, que trae todos los
pasos (Caddy y el CRM como servicios, PostgreSQL, firewall y respaldos).

## Paso 5. Escriba el Caddyfile

En Linux el archivo es `/etc/caddy/Caddyfile` (en Windows, junto a `caddy.exe`). Copie
`Caddyfile.ejemplo` del CRM y ponga sus dominios:

```
crm.entidad-uno.fin.ec, cobranza.entidad-dos.com, admin.sudominio.com {
    reverse_proxy 127.0.0.1:8000
}
```

Una sola línea con todos los dominios, separados por coma. Luego recargue Caddy:

```
sudo systemctl reload caddy                                   (Linux)
C:\caddy\caddy.exe reload --config C:\caddy\Caddyfile          (Windows)
```

Caddy pide los certificados HTTPS solo y los renueva antes de que venzan.

## Paso 6. Reinicie el CRM y pruebe

1. Reinicie el servicio del CRM.
2. Abra `https://crm.entidad-uno.fin.ec`: debe salir el ingreso de esa entidad, con su nombre y su logo.
3. Abra `https://admin.sudominio.com/creador/`: su consola. Desde ahí cree el administrador de la
   entidad y entréguele la clave temporal por un medio seguro.
4. Compruebe que en el dominio de una entidad no se abre la consola ni otra entidad
   (`https://crm.entidad-uno.fin.ec/creador/` debe decir «no encontrado»).

## Agregar una entidad nueva después

1. La entidad crea su registro DNS.
2. Agregue la entidad (con su dominio) en `entidades.json`.
3. Agregue el dominio a la línea del Caddyfile y recargue Caddy (ver paso 5).
4. Reinicie el CRM.
5. Cree su administrador desde la consola.

## Si algo falla

| Síntoma | Causa probable |
|---|---|
| El navegador dice que el sitio no es seguro | El DNS aún no apunta al servidor, o los puertos 80/443 están cerrados. Revise `journalctl -u caddy`. |
| Sale la página neutra en vez del ingreso | El dominio en `entidades.json` no coincide exactamente con el del navegador. |
| Al ingresar vuelve a pedir la clave | Falta `CRM_DETRAS_DE_PROXY=1` (las cookies seguras necesitan saber que hay HTTPS). |
| La consola dice «no encontrado» | Falta `CRM_CREADOR_CLAVE_HASH`, o está entrando por un dominio distinto de `CRM_CREADOR_DOMINIO`. |
