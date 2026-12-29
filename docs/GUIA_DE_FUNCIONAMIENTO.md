# Guía de funcionamiento

Para el administrador de la institución. Explica cómo trabaja el CRM por dentro y qué configurar.

## 1. Puesta en marcha (primer día)

1. **Ingrese** con el usuario de administrador y la clave temporal que recibió; cree su clave propia.
2. **Datos de la institución:** razón social, RUC, domicilio, gerente general, procurador judicial,
   correos y **logo**. Estos datos llenan las actas y documentos.
3. **Usuarios:** cree abogados, empresas de cobranza, gestores, líderes y jefes de agencia, uno a
   uno o *Crear varios desde Excel*. Para cada uno indique:
   - **Rol** (qué puede hacer).
   - **Agencia** (los oficiales solo reciben socios/clientes de su agencia).
   - **Recibe cartera:** judicial, extrajudicial, ambas o ninguna.
   - **Peso** (0 a 10): cuántos socios/clientes recibe en proporción a los demás.
   - **Correo**, para que le llegue su agenda diaria.
4. **Cumplimiento normativo:** confirme el horario y los días permitidos, el máximo de gestiones
   diarias por medio y los feriados (botón para agregar los nacionales del año). Elija si el sistema
   **impide** o **advierte con justificación** las gestiones fuera de norma.
5. **Listas y catálogos:** revise tipos de gestión, resultados, etapas procesales y tipos de documento.
6. **Modelos de documentos:** revise o ajuste los modelos de acta, acuerdo y notificación.
7. **Primera carga de cartera** (ver punto 3).
8. **Metas** del mes de cada abogado, empresa y gestor (en *Metas y comparativo*).

## 2. Roles

| Rol | Ve | Puede |
|---|---|---|
| Administrador | Toda la cartera | Todo: usuarios, catálogos, cargas, modelos, API, configuración |
| Líder | Toda la cartera | Cargar cartera, reasignar, tablero, bitácora |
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
- **Dejar sin asignar y decidir yo:** los socios/clientes nuevos quedan sin responsable y el sistema abre
  *Asignar cartera* para que usted elija cómo repartirlos.

**Asignar cartera** (menú *Carga de cartera*), para todo socio/cliente sin responsable:
- **Filtros** (uno o varios): agencia, ciudad (columna *Ciudad* del Excel), producto, días de mora y
  saldo. Solo se reparte lo filtrado.
- **Al azar y equilibrado** entre los usuarios que marque (todos, los que reciben ese tipo de cartera o
  los que elija). Equilibra por número de socios/clientes, número de operaciones o monto; uno es obligatorio y puede
  combinar varios. Puede respetar la agencia de cada usuario y tomar en cuenta la cartera que ya tiene.
- **Todo a un solo usuario**, o a un **usuario nuevo** que se crea en ese momento (solo administración).
- **Socio por socio**, eligiendo el usuario en cada fila.
- Siempre sale una **vista previa** por usuario (socios/clientes, operaciones, monto y promedio). Nada cambia hasta
  que confirme. Cada usuario recibe un correo con sus socios/clientes.

**Doble asignación:** si un archivo asigna un socio a una persona distinta de la que ya lo tiene, la
carga se detiene y pregunta por cada socio: *pasar al nuevo responsable*, *mantener a los dos*
(el segundo queda como corresponsable y ambos lo ven) o *excluir de esta carga* (si fue un error).
Debe marcar que revisó y autoriza; cada decisión queda en la bitácora. Por la API, sin autorización,
esos socios/clientes se excluyen. El corresponsable se puede quitar desde la ficha.

**Reglas de asignación:**
- Un socio tiene un solo responsable por tipo de cartera (salvo doble asignación autorizada); sus
  operaciones nuevas van a la misma persona.
- Un socio/cliente que ya tenía responsable lo conserva.
- Los oficiales solo reciben socios/clientes de su agencia; abogados y empresas reciben de todas.
- El reparto es equilibrado según el peso de cada usuario.
- Si una operación pasa de extrajudicial a judicial, se reasigna a un abogado.

**Recuperación:** el sistema guarda el saldo de cada carga. Lo que baja de una carga a otra, más el
saldo de las operaciones que salieron, es recuperación. Los pagos registrados a mano se cuentan aparte.

**Datos protegidos:** teléfonos, direcciones y correos actualizados a mano, los socios/clientes registrados
a mano y los acuerdos nunca se sobrescriben con las cargas del core.

**Avisos al socio (cartera preventiva y temprana)** (menú *Avisos al socio*):
- **Recordatorio de pago:** a los créditos al día, unos días antes de la *Fecha próximo pago* (por
  ejemplo 5 y 1 día antes), con el valor de la cuota.
- **Aviso amistoso de mora:** en los días de atraso que elija (por ejemplo 1, 5, 10, 20 y 30), con los
  días de mora y el valor vencido.
- **Canales:** correo, WhatsApp y SMS. WhatsApp y SMS cuentan como el mismo medio: el SMS solo sale si
  no se pudo por WhatsApp. Los textos se editan en pantalla con campos como `{{nombre}}`,
  `{{valor_cuota}}`, `{{fecha_proximo_pago}}`, `{{dias_mora}}` y `{{valor_vencido}}`.
- **Proveedor:** cuando lo contrate, elíjalo en la misma pantalla: Twilio, WhatsApp Cloud API de Meta
  (con plantillas aprobadas) u otro proveedor con dirección web (webhook), para los nacionales. Hay un
  botón para enviar una prueba a su propio celular o correo.
- Salen solos cada mañana, respetan la norma de contacto, no se repiten y quedan en el historial del
  socio y en el informe SEPS. También se envían a mano desde la ficha (*Aviso de pago o mora*).
- **Llamada con bot:** el CRM llama al socio y una voz automática lee un guion preestablecido (se edita en
  pantalla, con los mismos campos). Proveedor: Twilio (voz) o la central telefónica / IVR de su proveedor
  por dirección web. El guion leído queda escrito en la gestión.
- **Modo simulación:** para probar sin proveedor; no se envía nada real, pero todo queda registrado como
  «simulado».

**Gestión automática diaria** (menú *Gestión automática*): si el responsable no registró ninguna gestión
con un socio en mora hasta la **hora límite** (por defecto 15:00), el CRM le hace hasta **3 gestiones**
ese día por canales sorteados al azar (correo, llamada con bot, SMS o WhatsApp) y a horas al azar hasta la
última hora permitida. Con la norma de una gestión diaria por medio, las 3 salen por correo, llamada y
mensaje (WhatsApp o SMS). Si un canal no se puede usar (sin dato, sin proveedor o fuera de la norma) se
prueba otro canal libre. Si el asesor gestiona antes, las pendientes se cancelan solas. Solo días hábiles,
solo al titular y por los medios que él entregó. La pantalla muestra lo programado, lo realizado, lo
cancelado y los socios sin gestión del asesor por responsable, y se exporta a Excel.

**Varios teléfonos, correos y direcciones por socio** (ficha → *Teléfonos, correos y direcciones*):
cada dato nuevo se agrega con la **causa** por la que se agrega (obligatoria), de quién es (socio,
codeudor o garante; nunca terceros), si es el principal y si el socio lo entregó para recibir avisos.
Nada se borra: un dato que ya no sirve se da de baja con su causa y queda en el historial.
- La carga de cartera necesita las columnas **Fecha próximo pago** y **Valor cuota** (ya están en la
  plantilla). Los créditos al día se cargan como cartera extrajudicial con 0 días de mora.

## 4. Alertas por correo

En **Alertas por correo** configure y pruebe el envío. Cada mañana (07:00 por defecto):
- El **responsable actual** de cada socio/cliente recibe su agenda: cuotas de hoy, vencidas y próximas, promesas y
  acciones pendientes.
- El administrador recibe el resumen de toda la cartera.
- Además se avisa al reasignar socios/clientes y al crear o modificar un acuerdo en un socio/cliente ajeno.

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
*fundado* puede marcarse como “solo administración”: los demás usuarios ven el socio/cliente pero no registran
gestiones, acuerdos ni correos.

## 8. Integración con el core

En **Integración (API)** cree una llave para que el core envíe cartera, pagos y gestiones de forma
automática. El área de sistemas tiene el detalle en la *Guía para el área de sistemas* y en
`docs/API.md`.

## 9. Cumplimiento normativo y respuesta a la SEPS

- **Reglas de contacto** (menú *Cumplimiento normativo*): por defecto lunes a viernes de 07:00 a
  20:00, sin feriados, una gestión diaria por medio y por socio (LODC art. 49). Se aplican a todos los
  usuarios, también a las empresas externas, en el formulario, en los correos y en WhatsApp. La API
  registra lo que viene de otros sistemas y marca las observaciones.
- **Persona contactada:** cada contacto lo registra. Con terceros no se negocia (norma de datos
  crediticios SPDP 2026).
- **Medios que el socio pidió no usar:** se marcan en la ficha y quedan en la bitácora.
- **Informe SEPS** (ficha del socio, administración y líderes): Word con marco normativo, resumen de
  cumplimiento, operaciones, responsables en el tiempo, todas las gestiones (de cobranza y judiciales,
  históricas y actuales) con fecha, hora, medio, con quién, responsable y si cumplió la norma,
  acuerdos, pagos, reclamos, documentos y espacio de firma. Anexo en Excel.
  Se elige un mes, un día, un periodo o el historial completo; con fechas, los acuerdos, pagos, reclamos y
  documentos de otras fechas salen al final como antecedentes. Las gestiones automáticas van identificadas.
- **Bitácora de accesos:** quién abrió cada ficha, quién exportó, quién emitió informes y cambios de
  configuración, con filtros por socio, acción y usuario (LOPDP).
- **Seguridad:** bloqueo tras 5 intentos fallidos durante 15 minutos; claves de al menos 10
  caracteres con letras y números.
- **Respaldos:** cada día a las 02:00 se respalda la base y los documentos (se guardan 30 días).

## 10. Seguimiento judicial y de líderes

- **Cobranza y juicio a la vez:** un socio demandado puede tener gestiones de cobranza y acuerdos
  extrajudiciales mientras avanza el juicio; todo queda en el mismo historial y en el informe.
- **Abandono (COGEP arts. 245-246):** a los 4 y a los 5 meses sin un avance procesal útil, correo al
  responsable y a los administradores, además de la alerta en pantalla.
- **Plazos y audiencias:** agenda de todos los juicios, con días hábiles, feriados y alertas.
- **Gastos judiciales:** peritajes, publicaciones y citaciones; los pendientes de pago avisan 3 días
  antes de su fecha límite. Exportable por mes.
- **Mi lista de hoy:** a quién gestionar primero, ponderado en porcentajes por estado de cartera (`crm/prelacion.py`);
  cada usuario ve lo suyo y el administrador y el líder, toda la cartera o la de un responsable. Escenarios de prueba:
  `docs/ESCENARIOS_DE_PRUEBA.md`.
- **Metas y comparativo:** metas mensuales de recuperación, acuerdos y gestiones, con avance y
  ranking, contactabilidad, reclamos y gestiones con observación de la norma.

## 11. Trabajo de campo, firma electrónica y seguimiento en línea

- **Fotos y GPS:** las fotos de documentos y visitas se toman desde el celular (CRM instalado como
  aplicación, con HTTPS). Varias fotos se unen en un PDF; cada una guarda dónde se tomó.
- **Georreferencia del socio:** domicilio y trabajo se fijan en la visita o pegando coordenadas o un
  enlace de Google Maps. Las visitas muestran la distancia al domicilio: una visita a varios
  kilómetros merece revisión.
- **Firma electrónica:** en *Validar firma electrónica → Entidades de confianza* cargue los
  certificados raíz de las entidades de certificación acreditadas (Banco Central, Security Data, ANF,
  Consejo de la Judicatura, Uanataca y demás acreditadas por ARCOTEL; cada una los publica en su sitio).
  Sin ellos, las firmas íntegras salen como *Firmado, revisar emisor*. El servidor consulta en línea si
  el certificado fue revocado (necesita salida a Internet). Con un PDF ya cargado, el botón
  <i>Revisar firma</i> lo valida de nuevo. Para respaldo oficial existe el validador de FirmaEC.
- **Firma física:** cada documento con firma a mano guarda el soporte declarado (original, copia simple o
  certificada), si fue foto o escaneo (según los datos internos del archivo: marca y modelo del celular,
  programa del escáner) y si la firma tiene tinta azul. En *Documentos cargados* filtre «Por revisar»
  para ver los declarados como original sin tinta de color. Pida a los gestores fotos a color: el
  modo «Es un documento» quita el color y la tinta ya no se puede analizar en el archivo guardado (el
  análisis se hace antes, sobre la foto original).
- **Seguimiento en línea:** se activa por usuario (*Usuarios → editar → Seguimiento en línea*), solo
  para quien lo requiera, y el jefe de agencia puede hacerlo con sus oficiales. Avise por escrito al
  trabajador (Ley Orgánica de Protección de Datos Personales): solo se registra durante la jornada que
  él inicia, dentro del horario configurado en *Equipo en línea → Horario y conservación*
  (por defecto lunes a viernes de 07:00 a 20:00) y las ubicaciones se borran a los 90 días.
  Ver o exportar un recorrido queda en la bitácora.
- **Límite técnico:** al ser una aplicación web, el celular envía la ubicación mientras el CRM está
  abierto (en pantalla o recién minimizado). Si el gestor cierra la aplicación o bloquea el teléfono
  por mucho tiempo, aparecerá *sin señal reciente*. Un rastreo continuo con la pantalla apagada
  requeriría una aplicación nativa (Android/iPhone).

## 12. Control

- **Bitácora:** cargas, reasignaciones, cambios de usuarios, acuerdos y configuración, con fecha y
  usuario.
- **Tablero:** indicadores de recuperación y de gestión, exportables a Excel e imprimibles.
- **Usuarios inactivos:** al desactivar un usuario, sus socios/clientes se reparten entre los demás.

## 13. Buenas prácticas

- Haga la carga completa con la misma frecuencia (por ejemplo, cada lunes) para que la comparación sea
  fiel.
- Pida a cada usuario registrar su correo: las alertas dependen de eso.
- Revise cada mes las etapas agregadas por los usuarios para mantener la lista ordenada.
- Las claves temporales se entregan por un medio seguro y se cambian en el primer ingreso.
