# Cambios por entidad (uso interno del creador)

Un solo programa base y un paquete por entidad. Cada entidad instala el suyo en su servidor. El paquete no
incluye la consola, las funciones de otras entidades ni nombres de otros clientes.

## Encender la consola en el equipo del creador

1. `flask --app app clave-creador` y copie la línea que muestra en `.env`.
2. Agregue `CRM_SOLO_CONSOLA=1` y `CRM_HOST=127.0.0.1` en `.env`.
3. `python app.py` y abra `http://localhost:8000/creador/`, botón **Cambios por entidad**.

El registro y los paquetes quedan en `instance/consola/`. Respalde esa carpeta: no contiene cartera ni socios.
En un servidor compartido (`entidades.json`) la misma pantalla aparece en la consola que ya existe.

## Uso

1. **Registre la entidad**: nombre, tipo y otros nombres o siglas.
2. **Elija sus funciones** con los interruptores. Cada cambio pide el motivo.
3. **Publique las normas** que le tocan: solo a ella, a un tipo de entidad o a todas, con fecha de inicio.
4. **Genere el paquete**, descárguelo y entréguelo. `LEAME.txt` explica cómo instalar, actualizar y volver atrás.
5. **Registre la versión instalada** cuando la entidad se lo confirme.

Si hay varias normas del mismo dato, la propia de la entidad manda sobre la de su tipo, y esta sobre la general.
La entidad puede ser más estricta que su norma en el horario de contacto y en la provisión, nunca menos.
Una corrección del programa base llega a todas en su siguiente paquete: suba el número de `VERSION`.

## Programar una función para una entidad

Cree una carpeta en `crm/opcionales/<clave>/` con `funcion.json` (nombre, descripción y tipo `especial` o
`mejora`) e `__init__.py` con `bp`, y si hace falta `MENU` y `panel_ficha(socio)`. Nace apagada. No escriba en
ella el nombre de la entidad que la pidió. Sus tablas empiezan con `opc_`. Tome como ejemplo `numero_convenio`.

## Muestra para exponer

Con `CRM_EXPOSICION=1` (ya puesto en `iniciar-nube.sh`) la versión de prueba tiene además:

| Dirección | Qué es | Ingreso |
|---|---|---|
| `/coop-uno/` y `/coop-dos/` | Dos cooperativas ficticias | usuario `admin`, clave `CRM_DEMO_CLAVE` |
| `/creador/` | Consola del creador | clave `CRM_ADMIN_CLAVE` |

En la muestra los cambios rigen en el acto y los paquetes no se pueden descargar. Las dos cooperativas y la
consola vuelven a su estado inicial cada vez que el servidor se publica o se reinicia.
