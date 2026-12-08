# Comparativo con CRM de cobranza del mercado

Revisión realizada en diciembre de 2026 sobre soluciones de cobranza nacionales e internacionales
(Debitia, Moonflow, Upflow, Savio, Qobro, Duemint, Salesforce Financial Services, Symend y otras
listadas en Capterra y comparadores de software). Se tomaron las funciones que más se repiten y que
aplican a una cooperativa con abogados y empresas externas.

## Funciones que ya incluye este CRM

| Función habitual en el mercado | Cómo está en este CRM |
|---|---|
| Carga masiva de cartera e integración con el core (archivo o API) | *Cargar Excel* (masiva o por usuario) y API REST `/api/v1/cartera` |
| Asignación automática y balanceada de cartera | Reparto por peso, por agencia y un responsable por socio; reasignación manual y en lote |
| Vista 360° del deudor en una pantalla | Ficha del socio: contacto, juicio y etapa, acuerdo vigente, saldo vs. carga anterior, historial, documentos |
| Registro de gestiones multicanal | Llamadas, WhatsApp (enlace directo), SMS, correo, visitas, gestiones judiciales |
| Promesas de pago con seguimiento | Monto y fecha; alerta si vence sin pago; indicador de cumplimiento |
| Acuerdos de pago / convenios con cuotas | Acuerdos y actas transaccionales con tabla de cuotas y aplicación automática de pagos |
| Alertas y agenda de próximas acciones | Acciones pendientes, promesas incumplidas, cuotas vencidas o por vencer, sin gestión, nuevas asignaciones |
| Seguimiento judicial | Estado procesal, número de juicio, juzgado, embudo por etapa y juicios sin avance |
| Actualización de datos de contacto (enriquecimiento) | *Datos nuevos* en la ficha, registrado en el historial y protegido de las cargas del core |
| Tableros de recuperación y de gestión | *Tablero*: recuperación, tasa, tramos de mora, evolución, productividad, cobertura, contactabilidad |
| Reportes exportables | Excel en cada lista, tablero exportable, histórico por socio o completo; impresión a PDF |
| Roles, permisos y auditoría | 7 roles, visibilidad por cartera asignada o agencia, bitácora de acciones |

## Indicadores incluidos (KPI estándar de cobranza)

- **Recuperación:** monto recuperado (baja de saldo + salidas de cartera), tasa de recuperación,
  pagos registrados, operaciones que bajaron o subieron saldo, saldo por tramos de mora, evolución por carga.
- **Acuerdos:** vigentes, cumplidos, incumplidos, anulados, monto acordado y pagado, actas
  transaccionales, tasa de cumplimiento, acuerdos vigentes con cuotas vencidas.
- **Promesas:** registradas, cumplidas, incumplidas, por vencer, tasa de cumplimiento (*promise-to-pay kept rate*).
- **Gestión:** gestiones, cobertura de cartera, contactabilidad (*right-party contact*), gestiones por día,
  tipo y resultado, productividad por responsable, operaciones sin gestión, socios con información nueva.
- **Judicial:** operaciones por etapa procesal, avances del periodo, juicios sin avance en 60 días,
  juicios con acuerdo.

## Ideas para siguientes versiones

1. **Puntaje de prioridad (scoring)** para ordenar a quién gestionar primero según saldo, mora y
   comportamiento de pago.
2. **Envío de mensajes desde el CRM** (WhatsApp Business API, SMS, correo) con plantillas y registro automático.
3. **Portal de autogestión para el socio**: consultar deuda, aceptar un acuerdo y ver cuotas.
4. **Estrategias automáticas por segmento**: reglas del tipo "mora 31-60 → recordatorio por WhatsApp al día 3".
5. **Metas por responsable** y ranking en el tablero.
6. **Honorarios y costas judiciales** por abogado.
7. **App móvil o modo sin conexión** para gestores de campo con foto y ubicación de la visita.

---

# Investigación ampliada y lo que le falta (diciembre 2026)

Esta sección amplía la revisión anterior con más soluciones nacionales, regionales e internacionales
y, sobre todo, con la **normativa ecuatoriana de cobranza vigente**, que cambió en 2026. No repite lo
que ya está en la tabla de funciones incluidas.

## 1. Qué hay en el mercado

### Ecuador

En Ecuador casi no hay un "CRM de cobranza" nacional con ficha pública y reseñas. Lo que se encuentra es:

| Tipo | Ejemplos | Qué aporta como idea |
|---|---|---|
| Plataformas regionales que venden en Ecuador | Debitia, Moonflow, Kleva (aparecen en comparadores ecuatorianos y publican guías para Ecuador) | Segmentación por riesgo, WhatsApp como canal principal, piloto con parte de la cartera, cumplimiento de horarios |
| Empresas de cobranza con sistema propio | Kobra S.A. (Cuenca, ISO 9001), Gescob | No venden el software; son el tipo de usuario externo que este CRM ya contempla |
| *Legaltech* judicial | LEXIS – *Litigant Plus* | Sincroniza con el SATJE de la Función Judicial: importa causas por número (hasta 100 por lote), revisa cada hora si hay providencias nuevas, avisa por correo y marca juicios sin movimiento a los 35 y 70 días |

**Conclusión:** ninguna solución nacional junta lo extrajudicial, lo judicial bajo el COGEP, los reclamos SEPS
y la separación por entidad como este CRM. La ventaja diferencial está en lo judicial; ahí conviene
acercarse a lo que hace LEXIS con el SATJE.

### Latinoamérica

| Solución | País / alcance | Lo que la distingue |
|---|---|---|
| Debitia | Regional (fuerte en LATAM) | Motor de reglas para estrategias, portal de autogestión del deudor, copiloto IA para gestores, pagos en línea |
| Moonflow | Regional | Puntaje por cliente, predicción del mejor canal y momento, agentes IA de texto y voz, doble factor de acceso |
| Kleva | Regional, guías para Ecuador | Agentes de voz para mora temprana con paso a un gestor humano, límites de negociación por monto |
| Toku | Chile | Cobro y pagos en una sola plataforma, WhatsApp desde los primeros días de mora |
| Intiza | 18 países | Segmentación, puntaje y reglas automáticas de contacto (correo, SMS, WhatsApp, IVR); integración por API, SFTP o archivo |
| Émerix | México y LATAM | Motor de decisiones, contactabilidad predictiva, bots y autoservicio |
| Savio, Qobro, Duemint | México / Chile | Cobranza preventiva y recordatorios antes del vencimiento (más orientadas a facturas B2B) |

### Internacionales

| Solución | Lo que la distingue |
|---|---|
| Latitude by Genesys | Cobranza, recuperación y **litigio**; **administrador de agencias externas** que compara en tiempo real el desempeño de cada empresa de cobranza; portal de indicadores para terceros |
| Collect! (Canadá) | Colas de trabajo configurables, registro de autorizaciones y bajas de contacto (*opt-in/opt-out*), cartas modelo, seguridad cifrada |
| HES Collection Agent / LoanBox | "Siguiente mejor acción", priorización por riesgo, puntaje de cobranza, instalación propia o en la nube |
| Maxyfi | Para agencias, compradores de cartera y estudios jurídicos, incluida la etapa posterior a la sentencia; portal de autogestión; más de 30 tableros |
| Experian, FICO, HighRadius | Datos de buró y localización de deudores, puntajes de cobranza, priorización por decenas de variables |
| Symend | Mensajes según el comportamiento del deudor para llevarlo a un plan de pagos |

## 2. Normativa ecuatoriana que el CRM debe hacer cumplir

Este es el hallazgo más importante. Ninguna de las funciones actuales controla estas reglas y las
multas llegan a 10 salarios básicos (USD 4.820 en 2026), el doble si hay reincidencia.

1. **Ley Orgánica de Defensa del Consumidor, art. 49** (aplica a la entidad y a las empresas de
   cobranza que contrata):
   - contacto solo de **lunes a viernes, de 07:00 a 20:00**, sin fines de semana ni feriados;
   - **una gestión diaria por el mismo medio** (llamada, mensaje o correo);
   - solo con el **deudor, codeudor o garante**, nunca con familiares, compañeros o jefes;
   - sin amenazas, hostigamiento ni amenaza de coactiva.
2. **Norma General para el Tratamiento de Datos Crediticios** (Superintendencia de Protección de Datos
   Personales, resolución SPDP-SPD-2026-0052-R, 25-nov-2026), con 18 meses para adecuarse:
   - prohíbe contactar a familiares o terceros y usar sus datos para cobrar (art. 13);
   - los avisos de vencimiento y mora solo van a los **medios que el socio entregó para ese fin**;
   - no se comunican datos de obligaciones exigibles hace **más de cinco años**;
   - reclamos sobre datos incorrectos se resuelven en **15 días**;
   - si se usan modelos o IA para decidir, hay que poder **explicar los factores** al titular.
3. **Ley Orgánica de Protección de Datos Personales (LOPDP)**: sigue vigente junto con la norma anterior.

Algunas guías comerciales citan otros horarios (08:00 a 20:00 y sábados hasta las 13:00). José, como
abogado, debe confirmar el horario exacto; el CRM debería dejarlo configurable.

## 3. Lo que le falta, por prioridad

Esfuerzo en días de desarrollo de una persona, incluyendo pruebas. Son estimaciones.

### Prioridad 1: cumplimiento y seguridad (antes de abrirlo a las empresas de cobranza)

| # | Qué falta | Por qué | Esfuerzo |
|---|---|---|---|
| 1 | **Reglas de contacto según la ley**: horario y días configurables con calendario de feriados; aviso o bloqueo al registrar una llamada, mensaje o correo fuera de horario; tope de una gestión diaria por medio y por socio; campo "¿con quién habló?" (titular, codeudor, garante, tercero) que no deja registrar cobro a terceros | LODC art. 49 y norma SPDP 2026. Protege a la entidad de multas por lo que hagan sus empresas externas | 3 a 4 |
| 2 | **Medios de contacto autorizados**: marcar cada teléfono y correo como "entregado por el socio para cobranza" o no; los envíos masivos y alertas solo usan los autorizados; botón "el socio pidió no ser contactado por este medio" | Norma SPDP 2026 y LOPDP | 2 |
| 3 | **Codeudores y garantes como personas**: hoy el garante es solo un texto en la operación. Darles cédula, teléfonos, gestiones propias y verlos en la ficha | La ley sí permite contactarlos; es parte normal de la cobranza en cooperativas | 2 a 3 |
| 4 | **Datos personales**: bitácora de quién abrió cada ficha y quién exportó qué; registro de solicitudes del socio (acceso, rectificación) con plazo de 15 días; ocultar en reportes las obligaciones exigibles hace más de 5 años | LOPDP y norma SPDP 2026 | 3 a 4 |
| 5 | **Seguridad de acceso**: bloqueo tras varios intentos fallidos, doble factor (código en el celular) obligatorio para administradores y opcional para el resto, recuperación de clave por correo, cierre de sesión por inactividad, política de claves | Hoy la clave olvidada depende del administrador y no hay bloqueo por intentos. Con 200 oficiales y 40 externos, es el mayor riesgo técnico | 3 |
| 6 | **Respaldos automáticos** diarios de la base y los documentos, con conservación por días y una prueba de restauración documentada | Hoy el respaldo es manual (`pg_dump`). Al compartir un servidor, una falla afecta a todas las entidades | 1 a 2 |

**Subtotal: 14 a 18 días.**

### Prioridad 2: lo que tienen los líderes y sube la recuperación

| # | Qué falta | Inspirado en | Esfuerzo |
|---|---|---|---|
| 7 | **"Mi lista de hoy"**: cola de trabajo ordenada por un puntaje simple (saldo, días de mora, promesas rotas, días sin contacto, acuerdo con cuota vencida) con botón "siguiente socio". El puntaje se explica en pantalla | Colas de Collect!, "siguiente mejor acción" de HES, puntajes de Moonflow | 4 a 5 |
| 8 | **Plazos y audiencias judiciales**: registrar audiencias y providencias con su término; cálculo de vencimiento en días hábiles con feriados; agenda y alertas por correo; avisos de juicio sin movimiento configurables (hoy fijo en 60 días); número de causa con formato SATJE y enlace a la consulta | LEXIS Litigant Plus | 4 a 6 |
| 9 | **Gastos judiciales y honorarios**: gastos por juicio (citación, peritos, publicaciones), honorarios o comisión por monto recuperado de cada abogado y empresa, liquidación mensual exportable | Maxyfi, Latitude | 4 a 5 |
| 10 | **Comparativo de empresas externas**: tablero que pone lado a lado a cada empresa de cobranza y abogado (cartera recibida, contactabilidad, promesas cumplidas, recuperación, quejas), con **metas** y ranking | Administrador de agencias de Latitude | 3 |
| 11 | **Estrategias automáticas por tramo de mora**: reglas del tipo "1 a 15 días: recordatorio por correo", "promesa rota: tarea al responsable al día siguiente", "más de 90 días sin acuerdo: proponer pase a judicial al supervisor" | Debitia, Intiza, Émerix | 5 a 7 |
| 12 | **WhatsApp y SMS desde el CRM**: plantillas aprobadas, envío individual y masivo que respeta las reglas del punto 1, registro automático como gestión y respuestas del socio en la ficha | Toku, Moonflow, Kleva. Requiere contratar un proveedor de WhatsApp Business (costo por mensaje) | 6 a 8 |

**Subtotal: 26 a 34 días.**

### Prioridad 3: facilidad de uso

| # | Qué falta | Esfuerzo |
|---|---|---|
| 13 | **Ayuda dentro de la aplicación**: recorrido guiado la primera vez para cada rol, ícono "?" con explicación en cada pantalla y videos cortos | 2 a 3 |
| 14 | **Campanita de avisos** dentro del CRM y notificaciones en el celular (la versión instalable ya lo permite) | 2 a 3 |
| 15 | **Calendario visual** semanal y mensual con acciones, cuotas, promesas y audiencias | 2 a 3 |
| 16 | **Modo sin conexión** para visitas de campo: guarda la gestión con foto y GPS y la envía cuando vuelve la señal | 5 a 7 |
| 17 | **Firma electrónica de actas y acuerdos** con certificado de firma (archivo .p12 emitido en Ecuador) y verificación | 4 a 6 |
| 18 | **Atajos para usuarios intensivos**: buscador global con tecla rápida, registrar gestión con plantillas de texto frecuentes, últimos socios abiertos | 1 a 2 |

**Subtotal: 16 a 24 días.**

### Prioridad 4: más adelante, cuando lo anterior esté en uso

| # | Qué falta | Esfuerzo |
|---|---|---|
| 19 | **Portal del socio**: consulta su deuda y cuotas, acepta una propuesta de acuerdo y paga en línea con una pasarela local | 8 a 12 |
| 20 | **Telefonía**: llamar con un clic desde la ficha a través de la central IP de la entidad y guardar la grabación | 8 a 10 |
| 21 | **Indicadores en formato SEPS** (morosidad por tramo y por producto, cobertura) para el comité de cobranza | 2 a 3 |
| 22 | **Agentes de IA** (voz o WhatsApp) para mora temprana. Recomendado solo como piloto y con las explicaciones que exige la norma SPDP | 10 o más |

## 4. Recomendación

1. Hacer la **prioridad 1 completa antes de dar acceso a las 20 empresas de cobranza**: son ellas
   quienes más pueden exponer a la entidad a multas, y el CRM es la prueba de que la entidad las controló.
2. Luego **"Mi lista de hoy" (7), plazos judiciales (8) y comparativo de empresas (10)**: son las tres
   funciones que más diferencian al CRM y que más usarán abogados, gestores y supervisores todos los días.
3. Dejar WhatsApp (12) y el portal del socio (19) para cuando la entidad decida contratar el proveedor
   de mensajería y la pasarela de pagos, porque tienen costo mensual.

## Fuentes

- Comparadores: [ComparaSoftware – mejores CRM para cobranzas](https://www.comparasoftware.com/software-crm/articulos/mejores-crm-cobranzas-), [ComparaSoftware Ecuador – gestión de cobranzas](https://www.comparasoftware.ec/gestion-de-cobranzas), [Capterra Ecuador – Collect!](https://www.capterra.ec/software/66949/collect), [HES FinTech – mejores software de cobranza](https://hesfintech.com/blog/best-debt-collection-software), [Moonflow – mejores software de cobranza LATAM](https://www.moonflow.ai/blog/los-6-mejores-software-de-cobranzas) (comparativo hecho por un proveedor).
- Proveedores: [Latitude by Genesys](https://www.genesys.com/es-mx/solutions/latitude-collections), [Émerix (Infobip)](https://www.infobip.com/es/blog/emerix-transformando-la-cobranza-digital), [Kleva – cartera morosa en Ecuador](https://www.kleva.co/post/ia-gestion-cartera-morosa-ecuador-retail/), [Kleva – microcrédito en Ecuador](https://www.kleva.co/post/cobranza-automatizada-microcredito-ecuador), [Kobra S.A.](https://www.kobra.ec/), [LEXIS – monitoreo procesal SATJE](https://www.lexis.com.ec/blog/legaltech/monitoreo-procesal-por-que-los-abogados-litigantes-ya-no-deberian-consultar-el-satje-caso-por-caso).
- Normativa: [Vistazo – límites de las llamadas de cobranza (oct. 2026)](https://www.vistazo.com/negocios/economia/2026-10-11-llamadas-cobranza-ecuador-limites-deben-respetar-deudas-multas-HE11267167), [Primicias – norma SPDP sobre datos crediticios (nov. 2026)](https://www.primicias.ec/economia/empresas-cobros-ecuador-deudas-proteccion-datos-familiares-norma-138147/).
