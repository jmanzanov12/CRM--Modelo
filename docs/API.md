# API de integración con el core financiero

Base: `https://<servidor-del-crm>/api/v1`
Autenticación: cabecera `X-API-Key: <llave>`. Las llaves se crean y revocan en
*Administración → Integración (API)*. Formato JSON (UTF-8). Fechas `AAAA-MM-DD`.

Errores: `400` datos inválidos, `401` llave inválida, `404` no encontrado. El cuerpo trae `{"error": "..."}`.

## GET /estado
Prueba de conexión. Respuesta: `{"ok": true, "hora": "...", "operaciones_activas": 1234}`

## POST /cartera
Envía la cartera. Aplica exactamente la misma lógica que la carga por Excel (nuevos, continúan,
reingresos, cambios de tipo, retirados y asignación automática).

```json
{
  "tipo_cartera": "extrajudicial",
  "completa": true,
  "operaciones": [
    {"cedula": "0401234567", "nombre": "PEREZ LOPEZ JUAN", "numero_operacion": "OP-000123",
     "producto": "Consumo", "agencia": "Matriz", "monto_original": 5000, "saldo_capital": 3200.5,
     "saldo_vencido": 850, "saldo_total": 3500.75, "dias_mora": 95, "cuotas_vencidas": 3, "calificacion": "C2",
     "fecha_concesion": "2024-03-15", "fecha_vencimiento": "2027-03-15",
     "telefono": "062980000", "celular": "0991234567", "email": "socio@correo.com",
     "direccion": "Calle Sucre", "direccion_trabajo": "", "garante": "GOMEZ ANA",
     "cedula_garante": "0407654321", "numero_juicio": "", "juzgado": "", "estado_procesal": "",
     "asignar_a": ""}
  ]
}
```

Obligatorios: `cedula`, `nombre`, `numero_operacion`. `completa: true` retira las operaciones
activas de ese tipo que no vengan; `false` solo agrega o actualiza.

Respuesta:
```json
{"carga_id": 15, "nuevos": 20, "continuan": 950, "reingresos": 2, "cambios_tipo": 5,
 "retirados": 18, "sin_asignar": 0, "errores": [{"fila": 7, "numero_operacion": "X", "mensaje": "..."}]}
```

## POST /pagos
Informa pagos recibidos en el core. Cada pago se aplica, en orden, a las cuotas pendientes del
acuerdo vigente de la operación; si se completan todas, el acuerdo pasa a *cumplido*.
La `referencia` evita registrar dos veces el mismo pago.

```json
{"pagos": [{"numero_operacion": "OP-000123", "monto": 150.00, "fecha": "2026-12-05", "referencia": "TX-998877"}]}
```
Respuesta: `{"aplicados": 1, "errores": []}`

## GET /socios/{cedula}
Ficha completa: datos de contacto, operaciones (con responsable y estado procesal), acuerdo
vigente, todos los acuerdos con cuotas y las últimas 200 gestiones.

## GET /gestiones?desde=2026-12-01&hasta=2026-12-07
Gestiones registradas en el rango (por defecto ayer y hoy). Útil para llevar las gestiones al core.

## GET /acuerdos?estado=vigente
Acuerdos (`vigente`, `cumplido`, `incumplido`, `anulado`) con sus cuotas y pagos.

## POST /gestiones
Registra una gestión hecha en otro sistema: central telefónica (marcador), bot de WhatsApp, app propia
o el core. Queda en el historial del socio con origen "api".
```json
{"numero_operacion": "OP-1001", "tipo": "Mensaje de WhatsApp", "resultado": "Promesa de pago",
 "observacion": "Pagará el viernes", "monto_promesa": 150, "fecha_promesa": "2026-12-12",
 "usuario": "gestor1", "latitud": -2.9001, "longitud": -79.0045}
```
En lugar de `numero_operacion` puede enviar `cedula`. Si no envía `usuario`, se registra a nombre del
responsable del socio/cliente. Respuesta 201 con la gestión creada.

**Norma de contacto (LODC art. 49, norma SPDP 2026).** Envíe también `interlocutor` (`titular`,
`codeudor`, `garante`, `tercero` o `nadie`) y `fecha_contacto` (`2026-12-08T10:30`, hora real del
contacto). La API no rechaza la gestión, porque el contacto ya ocurrió en el otro sistema, pero si
estuvo fuera del horario o de los días permitidos, superó el máximo diario por medio o el socio pidió no
ser contactado por ese medio, lo devuelve en `observacion_norma` y aparece en el informe de
cumplimiento. El sistema que llama debe aplicar las mismas reglas antes de contactar.

## GET /reclamos?estado=abiertos
Reclamos y denuncias ante el ente de control, con su calificación (`fundado`, `infundado`,
`en_tramite`) y si el socio/cliente está reservado a la administración. Use `estado=todos` para incluir los cerrados.
La ficha `GET /socios/{cedula}` también trae sus reclamos.

## Celulares y tablets
El CRM es una aplicación web instalable (PWA): funciona en Android, iPhone, tablets y computadoras con
el mismo usuario. Se instala desde el navegador (menú → *Instalar aplicación* / *Agregar a inicio*);
vea la página *Instalar en el celular* del menú. Requiere que el servidor tenga HTTPS.

## GET /operaciones?estado=activa&pagina=1&por_pagina=500
Cartera con responsable, saldo y estado procesal, paginada (hasta 5000 por página). `estado` puede ser
`activa`, `retirada` o `todas`. Respuesta: `{"pagina": 1, "por_pagina": 500, "total": 1234, "paginas": 3,
"operaciones": [...]}`.

## GET /eventos?desde=0&limite=500
Eventos en línea en orden: `gestion.creada`, `acuerdo.creado`, `acuerdo.estado`, `pago.registrado`.
El sistema guarda `ultimo_id` y vuelve a preguntar con `desde=<ultimo_id>`. Filtro opcional
`tipo=gestion.creada,pago.registrado`. Los mismos eventos se pueden recibir por *webhook* firmado
(ver [INTEGRACION_CORES.md](INTEGRACION_CORES.md)).

## GET /openapi.json
Descripción OpenAPI 3.0 de esta API (no requiere llave ni contiene datos). Se importa en Postman,
Swagger UI o el bus de integración.

## Formato CSV
`GET /gestiones`, `GET /acuerdos` y `GET /operaciones` aceptan `?formato=csv`: texto separado por `;`,
UTF-8 con BOM, para sistemas antiguos que no leen JSON.

## Integración sin programar
Si el core no puede llamar a la API:
* suba su reporte en *Cargar cartera* (Excel, .xls, CSV/TXT, ancho fijo, FoxPro .dbf, XML o JSON), o
* active la **carpeta de intercambio**: el core deja sus archivos y el CRM los procesa solo.

Si las columnas tienen nombres propios del core, cree un **perfil** una sola vez (Administración →
Integración → Perfiles del core). Detalle en [INTEGRACION_CORES.md](INTEGRACION_CORES.md).
