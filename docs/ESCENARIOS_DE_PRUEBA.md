# Escenarios de prueba de «Mi lista de hoy»

Socios ficticios que se cargan en la versión de prueba (`crm/seed_escenarios.py`). Cada uno lleva en su historial la nota
«Escenario de prueba N.º …». Las fechas se calculan desde el día de la carga, así que los plazos cortos («mañana», «en 3 días»)
cambian con el paso de los días.


## Mora y provisión

| N.º | Operación | Socio ficticio | Qué representa | Dónde sale | Qué debe indicar |
| --- | --- | --- | --- | --- | --- |
| 1 | OP-3001 | ABAD RUALES NORMA | Al día, con cuota en 3 días | Preventiva | Recordar fecha y valor |
| 2 | OP-3002 | ACOSTA VERA PABLO | 12 días de mora; en 4 días pasa de A2 a A3 | Vigente / temprana | Cobrar antes del cambio |
| 3 | OP-3003 | AGUIRRE MONTALVO INES | 27 días de mora; en 4 días pasa de A3 a B1 | Vigente / temprana | Cobrar antes del cambio |
| 4 | OP-3004 | ALARCON SEVILLA RAUL | 118 días de mora y saldo alto; en 3 días pasa de D a E | En resolución | Cobrar antes del cambio |
| 5 | OP-3005 | ALMEIDA GRIJALVA NANCY | 95 días de mora y 20 días sin gestión | En resolución | Contactar al socio |
| 6 | OP-3006 | ARCOS VILLOTA OSCAR | 176 días de mora; en 5 días pasa a vencida | En resolución | Cobrar antes del cambio |
| 7 | OP-3007 | AYALA BURBANO TERESA | 240 días de mora, sin juicio y nunca gestionada | Vencida | Contactar al socio |
| 8 | OP-3008 | BASTIDAS ORTIZ WILSON | Castigada; en 4 meses cumple 5 años del vencimiento | Castigada | Evaluar la demanda |
| 9 | OP-3009 | BOLAÑOS CADENA LORENA | Garantía hipotecaria, 62 días de mora: provisión sobre el 60 % del saldo | En resolución | Cobrar antes del cambio |
| 10 | OP-3010 | CAICEDO LUNA FREDDY | Garantía autoliquidable que cubre todo, 62 días de mora: sin provisión | En resolución | Cobrar antes del cambio |
| 11 | OP-3011 | CALDERON ERAZO MIRIAM | Refinanciada; la tercera cuota seguida vence mañana | En resolución | Recordar la cuota |
| 12 | OP-3012 | CARRERA NOBOA HECTOR | Dos operaciones: una al día y otra con 60 días de mora (una sola fila) | En resolución | Cobrar antes del cambio |
| 13 | OP-3013 | CASTRO MIÑO OLGA | Sin teléfono ni correo, 95 días de mora | En resolución | Actualizar datos o visitar |
| 14 | OP-3014 | CEVALLOS IBARRA MANUEL | Socio fallecido | Fuera de la lista | No contactar; revisar seguro y herederos con el administrador |

## Promesas y acuerdos

| N.º | Operación | Socio ficticio | Qué representa | Dónde sale | Qué debe indicar |
| --- | --- | --- | --- | --- | --- |
| 15 | OP-3015 | CHILES PUETATE ROCIO | Primera promesa incumplida, 62 días de mora | En resolución | Reclamar la promesa |
| 16 | OP-3016 | CORAL NARVAEZ EDISON | Segunda promesa incumplida, 62 días de mora | En resolución | Pasar a un acuerdo firmado |
| 17 | OP-3017 | CUASTUMAL REINA BLANCA | Prometió $ 100 y pagó $ 40, 62 días de mora | En resolución | Pedir los $ 60.00 restantes |
| 18 | OP-3018 | DAVILA PONCE GERMAN | Promesa cumplida completa, 62 días de mora | En resolución | Cobrar antes del cambio |
| 19 | OP-3019 | DE LA CRUZ TULCAN ALBA | Compromiso verbal incumplido, 62 días de mora | En resolución | Formalizar por escrito |
| 20 | OP-3020 | ERAZO FLORES MILTON | Acuerdo firmado con 1 cuota vencida, 95 días de mora | En resolución | Exigir la cuota |
| 21 | OP-3021 | ESPINOZA LARA CARMEN | Acuerdo firmado con 2 cuotas vencidas, 214 días de mora | Vencida | Exigir el acuerdo o renegociar |
| 22 | OP-3022 | ESTRADA VACA RUBEN | Acuerdo marcado como incumplido, 214 días de mora | Vencida | Exigir el acuerdo o renegociar |
| 23 | OP-3023 | FIERRO JATIVA MARTHA | Castigada, con acuerdo y 2 cuotas vencidas | Castigada | Exigir el acuerdo o renegociar |
| 24 | OP-3024 | FLORES CHUGA RAMIRO | Acuerdo al día con cuota mañana, 95 días de mora | En resolución | Recordar la cuota |
| 25 | OP-3025 | FUERTES ORBE SILVIA | Acuerdo al día, próxima cuota en 25 días | Fuera de la lista | Nada que cobrar hoy |
| 26 | OP-3026 | GARZON PULE VICTOR | Acta transaccional sin reclamo, con condonación y 1 cuota vencida | Vencida | Exigir la cuota |
| 27 | OP-3027 | GODOY ALMEIDA ROSARIO | Acta cumplida por completo, con condonación | Fuera de la lista | No cobrar lo condonado; pedir que se aplique en el sistema |

## Reclamos

| N.º | Operación | Socio ficticio | Qué representa | Dónde sale | Qué debe indicar |
| --- | --- | --- | --- | --- | --- |
| 28 | OP-3028 | GRIJALVA TERAN MARCELO | Novación no autorizada, con pedido de no gestión: cobranza suspendida | Fuera de la lista | No llamar, escribir ni visitar |
| 29 | OP-3029 | GUERRON VACA PIEDAD | El mismo reclamo, con audiencia pendiente en el juicio | Con fecha fija | Preparar y asistir; no contactar al socio |
| 30 | OP-3030 | HARO BENITEZ JORGE | Novación sin firma, con acta: capital fijado, condonación y cuotas al día | Fuera de la lista | Nada que cobrar hoy |
| 31 | OP-3031 | HERNANDEZ PABON LIGIA | La misma acta, con cuota mañana | En resolución | Recordar solo la cuota pactada |
| 32 | OP-3032 | HURTADO CORDOVA ANGEL | La misma acta, con 1 cuota vencida | En resolución | Cobrar solo la cuota pactada, no el saldo del sistema |
| 33 | OP-3033 | IBARRA TAPIA GLORIA | La misma acta, cumplida por completo | Fuera de la lista | No cobrar lo condonado; pedir que se aplique en el sistema |
| 34 | OP-3034 | JACOME VELA SEGUNDO | Reclamo en trámite, con precaución, 62 días de mora | En resolución | Leer el aviso del reclamo y gestionar |
| 35 | OP-3035 | JURADO MONTENEGRO ELSA | La autoridad ordenó volver a las condiciones originales | Fuera de la lista | Leer y respetar lo establecido |
| 36 | OP-3036 | LARA QUELAL FAUSTO | Reclamo atendido con resolución | Fuera de la lista | No se recomienda gestionar |
| 37 | OP-3037 | LEON PASPUEL AIDA | Reclamo atendido sin resolución | Fuera de la lista | No se recomienda gestionar |
| 38 | OP-3038 | LOMAS CHULDE BYRON | Reclamo improcedente, 95 días de mora | En resolución | Proponer un acuerdo de pago |
| 39 | OP-3039 | MAFLA ENRIQUEZ DIANA | Reclamo sobre una de sus dos operaciones; la otra con 62 días de mora | En resolución | Cobrar antes del cambio |
| 40 | OP-3040 | MEDINA ROSAS CRISTIAN | Suplantación de identidad: dice que no pidió el crédito | Fuera de la lista | No llamar, escribir ni visitar |

## Judicial

| N.º | Operación | Socio ficticio | Qué representa | Dónde sale | Qué debe indicar |
| --- | --- | --- | --- | --- | --- |
| 41 | OP-3041 | MONTENEGRO PAZ HILDA | Audiencia mañana | Con fecha fija | Preparar y asistir |
| 42 | OP-3042 | MORILLO CANO ALEX | Escrito vencido y sin revisar | Con fecha fija | Indicar si se cumplió o justificar |
| 43 | OP-3043 | MUÑOZ REVELO JANETH | 5 meses y 12 días sin avance procesal | Con fecha fija | Impulsar el juicio |
| 44 | OP-3044 | NARANJO TIPAZ CESAR | 3 meses sin avance procesal | Vencida | Impulsar el juicio |
| 45 | OP-3045 | ORTEGA VILLARREAL ANITA | Con sentencia, en ejecución: no aplica el abandono | Vencida | Revisar los bienes y la ejecución |
| 46 | OP-3046 | PASTAZ GUAMA LUIS | Acta de mediación incumplida, con 1 cuota vencida | Vencida | Exigir la cuota |
| 47 | OP-3047 | PAVON SALAS ESTHER | Castigada, con juicio en ejecución | Castigada | Revisar los bienes y la ejecución |

## Alivios, gracia y trabajo del usuario

| N.º | Operación | Socio ficticio | Qué representa | Dónde sale | Qué debe indicar |
| --- | --- | --- | --- | --- | --- |
| 48 | OP-3048 | POZO YANDUN MARIO | Alivio financiero vigente, con sustento | Fuera de la lista | Sin cobranza de mora |
| 49 | OP-3049 | PUPIALES ROSERO ELVA | Alivio que termina en 5 días, con cuota ese día | Preventiva | Recordar la próxima cuota |
| 50 | OP-3050 | QUELAL MORA PATRICIO | Alivio registrado sin documento | Fuera de la lista | Conseguir el sustento; sin cobranza de mora |
| 51 | OP-3051 | REVELO ARTEAGA SUSANA | Novación en gracia, primera cuota en 5 días | Preventiva | Recordar fecha y valor |
| 52 | OP-3052 | RUANO CHAMORRO IVAN | Pidió que lo llamen hoy a las 10:00 | Con fecha fija | Hacer lo agendado a la hora acordada |
| 53 | OP-3053 | SALAZAR BRAVO MONICA | Hoy solo recibió avisos automáticos, 95 días de mora | En resolución | Proponer un acuerdo de pago |
| 54 | OP-3054 | TERAN IMBAQUINGO LUIS | Gestionado hoy por una persona | Gestionados hoy | Proponer un acuerdo de pago |
| 55 | OP-3055 | VACA PORTILLA JENNY | Reasignado hoy, 95 días de mora | En resolución | Proponer un acuerdo de pago |
