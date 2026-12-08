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
