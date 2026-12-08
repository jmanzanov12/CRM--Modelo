# Guía de funcionamiento

Para el administrador de la institución. Explica cómo trabaja el CRM por dentro y qué configurar.

## 1. Puesta en marcha (primer día)

1. **Ingrese** con el usuario de administrador y la clave temporal que recibió; cree su clave propia.
2. **Datos de la institución:** razón social, RUC, domicilio, gerente general, procurador judicial,
   correos y **logo**. Estos datos llenan las actas y documentos.
3. **Usuarios:** cree abogados, empresas de cobranza, gestores, supervisores y jefes de agencia, uno a
   uno o *Crear varios desde Excel*. Para cada uno indique:
   - **Rol** (qué puede hacer).
   - **Agencia** (los oficiales solo reciben casos de su agencia).
   - **Recibe cartera:** judicial, extrajudicial, ambas o ninguna.
   - **Peso** (0 a 10): cuántos casos recibe en proporción a los demás.
   - **Correo**, para que le llegue su agenda diaria.
4. **Listas y catálogos:** revise tipos de gestión, resultados, etapas procesales y tipos de documento.
5. **Modelos de documentos:** revise o ajuste los modelos de acta, acuerdo y notificación.
6. **Primera carga de cartera** (ver punto 3).

## 2. Roles

| Rol | Ve | Puede |
|---|---|---|
| Administrador | Toda la cartera | Todo: usuarios, catálogos, cargas, modelos, API, configuración |
| Supervisor | Toda la cartera | Cargar cartera, reasignar, tablero, bitácora |
| Jefe de agencia | Cartera de su agencia | Crear y administrar a sus oficiales |
| Abogado | Su cartera (judicial) | Gestiones, acuerdos, pagos, documentos |
| Empresa de cobranza, gestor, oficial | Su cartera (extrajudicial) | Igual que el abogado |

No hay límite de usuarios.

## 3. Carga de cartera y asignación automática

**Cargar Excel** acepta el reporte del core tal como sale (reconoce nombres habituales de columnas:
Identificación, Crédito, Saldo, Oficina, Días de mora, Tipo de proceso…) o la plantilla del sistema.

- **Carga completa:** trae toda la cartera vigente de ese tipo (judicial o extrajudicial). El sistema la
  compara con la anterior y clasifica cada operación en *nueva*, *continúa*, *reingresa*, *cambia de
  tipo* o *sale* (se retira).
- **Carga por usuario:** asigna todo el archivo a una persona y solo retira lo de esa persona.

**Reglas de asignación:**
- Un socio tiene un solo responsable por tipo de cartera; sus operaciones nuevas van a la misma persona.
- Un caso que ya tenía responsable lo conserva.
- Los oficiales solo reciben casos de su agencia; abogados y empresas reciben de todas.
- El reparto es equilibrado según el peso de cada usuario.
- Si una operación pasa de extrajudicial a judicial, se reasigna a un abogado.

**Recuperación:** el sistema guarda el saldo de cada carga. Lo que baja de una carga a otra, más el
saldo de las operaciones que salieron, es recuperación. Los pagos registrados a mano se cuentan aparte.

**Datos protegidos:** teléfonos, direcciones y correos actualizados a mano, los casos registrados
a mano y los acuerdos nunca se sobrescriben con las cargas del core.

## 4. Alertas por correo

En **Alertas por correo** configure y pruebe el envío. Cada mañana (07:00 por defecto):
- El **responsable actual** de cada caso recibe su agenda: cuotas de hoy, vencidas y próximas, promesas y
  acciones pendientes.
- El administrador recibe el resumen de toda la cartera.
- Además se avisa al reasignar casos y al crear o modificar un acuerdo en un caso ajeno.

## 5. Etapas procesales

Vienen organizadas por tipo de proceso según el COGEP (ejecutivo, monitorio, ordinario, sumario,
ejecución de sentencias, actas y títulos), con la nota del artículo. Cualquier usuario puede agregar
una etapa que falte; en **Listas y catálogos** usted ve quién la agregó, puede crear etapas con su tipo
de proceso y nota, y desactivar las que no use (no se borran, para conservar el historial).

## 6. Modelos de documentos

En **Modelos de documentos** se escribe el texto con campos entre llaves, por ejemplo `{{nombre}}`,
`{{cedula}}`, `{{saldo_total}}`, `{{acuerdo_total_letras}}`, `{{tabla_pagos}}`, `{{gerente_nombre}}`.
También puede subir su propio Word con esos campos.

- Los campos que existen en la base se llenan solos.
- Los que no existen (antecedentes, controversia, liquidación…) se piden al generar el documento.
- Las tablas pegadas desde Excel salen como tablas en Word.

## 7. Reclamos ante la SEPS

En **Reclamos SEPS** ve todos los reclamos, su estado y su calificación, y los exporta. Un reclamo
*fundado* puede marcarse como “solo administración”: los demás usuarios ven el caso pero no registran
gestiones, acuerdos ni correos.

## 8. Integración con el core

En **Integración (API)** cree una llave para que el core envíe cartera, pagos y gestiones de forma
automática. El área de sistemas tiene el detalle en la *Guía para el área de sistemas* y en
`docs/API.md`.

## 9. Control

- **Bitácora:** cargas, reasignaciones, cambios de usuarios, acuerdos y configuración, con fecha y
  usuario.
- **Tablero:** indicadores de recuperación y de gestión, exportables a Excel e imprimibles.
- **Usuarios inactivos:** al desactivar un usuario, sus casos se reparten entre los demás.

## 10. Buenas prácticas

- Haga la carga completa con la misma frecuencia (por ejemplo, cada lunes) para que la comparación sea
  fiel.
- Pida a cada usuario registrar su correo: las alertas dependen de eso.
- Revise cada mes las etapas agregadas por los usuarios para mantener la lista ordenada.
- Las claves temporales se entregan por un medio seguro y se cambian en el primer ingreso.
