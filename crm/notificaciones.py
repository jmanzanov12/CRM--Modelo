"""Notificaciones al socio: cartera preventiva y temprana, por correo, SMS o WhatsApp.

- **Preventiva:** recordatorio amable de que su próximo pago se acerca (días antes de la fecha de
  pago que llega del core en la columna "Fecha próximo pago").
- **Temprana:** aviso amistoso de que el crédito está en mora, con los días de atraso y el valor
  vencido, en los días de mora que se configuren (por ejemplo 1, 5, 10, 20 y 30).

Se envían solas cada mañana con la agenda diaria, o a mano desde la ficha. Cada aviso respeta la
norma de contacto (horario, máximo diario por medio y medios que el socio pidió no usar), queda en
el historial del socio como gestión (sale en el informe para la SEPS) y no se repite.

Proveedores de SMS y WhatsApp: Twilio, WhatsApp Cloud API de Meta o cualquier proveedor con una
dirección web (webhook) que reciba el teléfono y el mensaje. Se configuran en pantalla; para cambiar
de proveedor no hay que tocar el código.

Llamadas con bot: el CRM llama al socio y una voz lee un guion preestablecido (con sus datos: nombre,
operación, días de mora, valor vencido…). Proveedor Twilio (voz) o cualquier central/IVR con dirección web.

Modo simulación: para probar sin proveedor; no envía nada pero registra todo como «simulado».
"""
import base64
import json
import re
import urllib.error
from xml.sax.saxutils import escape as escapar_xml
import urllib.parse
import urllib.request
from datetime import timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import exportar
from .auth import puede_ver_operacion, rol_requerido
from .cumplimiento import verificar_contacto
from .models import Configuracion, Gestion, Notificacion, Operacion, User, db
from .utils import ahora, auditar, hoy

bp = Blueprint("notificaciones", __name__)

CANALES = {"correo": "Correo", "whatsapp": "WhatsApp", "sms": "SMS", "llamada": "Llamada (bot)"}
MEDIO_DEL_CANAL = {"correo": "correo", "whatsapp": "mensaje", "sms": "mensaje", "llamada": "llamada"}
TIPOS = {"preventiva": "Recordatorio de pago (cartera preventiva)", "temprana": "Aviso de mora (cartera temprana)"}
NOMBRE_GESTION = {"preventiva": "Recordatorio de pago", "temprana": "Aviso de mora", "alivio": "Aviso de alivio financiero",
                  "gestion": "Gestión automática", "acuerdo_registro": "Aviso de acuerdo registrado",
                  "acuerdo_preventiva": "Recordatorio de pago del acuerdo", "acuerdo_dia": "Aviso de pago del acuerdo hoy",
                  "acuerdo_incumplido": "Aviso de acuerdo incumplido", "gracia_mensual": "Aviso de meses de gracia",
                  "gracia_capital": "Aviso de meses de gracia", "gracia_fin": "Aviso de primera cuota tras la gracia"}
PROVEEDORES = {
    "ninguno": "Sin proveedor (desactivado)",
    "twilio": "Twilio",
    "meta": "WhatsApp Cloud API (Meta)",
    "webhook": "Otro proveedor (dirección web / webhook)",
    "simulacion": "Simulación (prueba: no envía nada)",
}
TIPOS_GESTION = {**TIPOS, "alivio": "Aviso de alivio financiero", "gestion": "Gestión automática diaria",
                 "acuerdo_registro": "Acuerdo registrado", "acuerdo_preventiva": "Recordatorio de pago del acuerdo",
                 "acuerdo_dia": "Hoy vence el pago del acuerdo", "acuerdo_incumplido": "Acuerdo incumplido",
                 "gracia_mensual": "Mes de gracia", "gracia_capital": "Mes de gracia (solo capital)",
                 "gracia_fin": "Primera cuota tras la gracia"}
VERSION_META = "v26.0"
SECRETOS = {"notif_twilio_token", "notif_meta_token", "notif_webhook_sms_auth", "notif_webhook_whatsapp_auth",
            "notif_webhook_llamada_auth"}
CASILLAS = {"notif_simulacion"}

POR_DEFECTO = {
    "notif_preventiva_activa": "0",
    "notif_preventiva_dias": "5,3,1",
    "notif_preventiva_canales": "correo",
    "notif_preventiva_asunto": "Recordatorio: su cuota vence el {{fecha_proximo_pago}}",
    "notif_preventiva_texto": (
        "Estimado(a) {{nombre}}: le recordamos que la cuota de su crédito {{operacion}} por {{valor_cuota}} "
        "vence el {{fecha_proximo_pago}}. Pagar a tiempo mantiene su buen historial. {{institucion}}. "
        "Si ya pagó, por favor no considere este mensaje."),
    "notif_temprana_activa": "0",
    "notif_temprana_desde": "1",
    "notif_temprana_hasta": "30",
    "notif_temprana_dias": "1,5,10,20,30",
    "notif_temprana_canales": "correo",
    "notif_temprana_asunto": "Su crédito {{operacion}} tiene {{dias_mora}} días de atraso",
    "notif_temprana_texto": (
        "Estimado(a) {{nombre}}: su crédito {{operacion}} registra {{dias_mora}} días de atraso, con un valor "
        "vencido de {{valor_vencido}}. Le invitamos a ponerse al día para evitar recargos. Si necesita ayuda, "
        "comuníquese al {{institucion_telefono}}. {{institucion}}. Si ya pagó, por favor no considere este mensaje."),
    "notif_preventiva_guion": (
        "Buenos días. Le saluda el asistente virtual de {{institucion}}. Este mensaje es para {{nombre}}. "
        "Le recordamos que la cuota de su crédito, por {{valor_cuota}}, vence el {{fecha_proximo_pago}}. "
        "Pagar a tiempo mantiene su buen historial. Si ya pagó, por favor no considere esta llamada. Gracias."),
    "notif_temprana_guion": (
        "Buenos días. Le saluda el asistente virtual de {{institucion}}. Este mensaje es para {{nombre}}. "
        "Su crédito registra {{dias_mora}} días de atraso, con un valor vencido de {{valor_vencido}}. "
        "Le invitamos a ponerse al día. Para un acuerdo de pago comuníquese al {{institucion_telefono}}. "
        "Si ya pagó, por favor no considere esta llamada. Gracias."),
    "notif_simulacion": "0",
    "notif_llamada_proveedor": "ninguno",
    "notif_twilio_voz_desde": "",
    "notif_llamada_voz": "Polly.Mia",
    "notif_llamada_idioma": "es-MX",
    "notif_llamada_repetir": "2",
    "notif_webhook_llamada_url": "",
    "notif_webhook_llamada_auth": "",
    "notif_webhook_llamada_cuerpo": '{"to": "{{telefono}}", "script": "{{mensaje}}"}',
    # Alivio financiero (diferimiento): aviso mensual y antes de que concluya. Ver crm/alivios.py
    "notif_alivio_asunto": "Su alivio financiero concluye el {{alivio_fin}}",
    "notif_alivio_texto": (
        "Estimado(a) {{nombre}}: le recordamos que el {{alivio_tipo}} de su crédito {{operacion}} concluye el "
        "{{alivio_fin}}. Su próxima cuota es de {{alivio_valor_cuota}} y vence el {{alivio_proximo_pago}}; la última "
        "cuota de su crédito será el {{alivio_ultima_cuota}}. Pagar a tiempo mantiene su buen historial. "
        "{{institucion}}. Si ya pagó, por favor no considere este mensaje."),
    "notif_meta_plantilla_alivio": "",
    # Acuerdo de un reclamo (aparte de los saldos del CRM): cuota por vencer y cuota vencida. Ver crm/reclamos.py
    "notif_reclamo_canales": "correo,whatsapp,sms",
    "notif_reclamo_cuota_activa": "1",
    "notif_reclamo_cuota_asunto": "Recordatorio: el {{cuota_fecha}} vence su pago de {{cuota_valor}}",
    "notif_reclamo_cuota_texto": (
        "Estimado(a) {{nombre}}: le recordamos que el {{cuota_fecha}} vence el pago de {{cuota_valor}} según el "
        "{{acuerdo_tipo}} alcanzado en la atención de su reclamo. {{institucion}}. Si ya pagó, por favor no considere "
        "este mensaje."),
    "notif_reclamo_cuota_guion": (
        "Buenos días. Le saluda el asistente virtual de {{institucion}}. Este mensaje es para {{nombre}}. Le "
        "recordamos que el {{cuota_fecha}} vence el pago de {{cuota_valor}} según el acuerdo alcanzado en la atención "
        "de su reclamo. Si ya pagó, por favor no considere esta llamada."),
    "notif_reclamo_incumplido_activa": "1",
    "notif_reclamo_incumplido_asunto": "No registramos su pago de {{cuota_valor}} del {{cuota_fecha}}",
    "notif_reclamo_incumplido_texto": (
        "Estimado(a) {{nombre}}: no registramos el pago de {{cuota_valor}} que vencía el {{cuota_fecha}}, según el "
        "{{acuerdo_tipo}} alcanzado en la atención de su reclamo. Comuníquese al {{institucion_telefono}} para "
        "mantener vigente lo acordado. {{institucion}}. Si ya pagó, por favor no considere este mensaje."),
    "notif_reclamo_incumplido_guion": (
        "Buenos días. Le saluda el asistente virtual de {{institucion}}. Este mensaje es para {{nombre}}. No "
        "registramos el pago de {{cuota_valor}} que vencía el {{cuota_fecha}}, según el acuerdo alcanzado en la "
        "atención de su reclamo. Comuníquese al {{institucion_telefono}}. Si ya pagó, por favor no considere esta "
        "llamada."),
    "notif_sms_proveedor": "ninguno",
    "notif_whatsapp_proveedor": "ninguno",
    "notif_twilio_sid": "",
    "notif_twilio_token": "",
    "notif_twilio_sms_desde": "",
    "notif_twilio_whatsapp_desde": "",
    "notif_meta_token": "",
    "notif_meta_telefono_id": "",
    "notif_meta_version": VERSION_META,
    "notif_meta_idioma": "es",
    "notif_meta_plantilla_preventiva": "",
    "notif_meta_plantilla_temprana": "",
    "notif_meta_plantilla_gestion": "",
    "notif_webhook_sms_url": "",
    "notif_webhook_sms_auth": "",
    "notif_webhook_sms_cuerpo": '{"to": "{{telefono}}", "message": "{{mensaje}}"}',
    "notif_webhook_whatsapp_url": "",
    "notif_webhook_whatsapp_auth": "",
    "notif_webhook_whatsapp_cuerpo": '{"to": "{{telefono}}", "message": "{{mensaje}}"}',
}


def config():
    guardado = {k: v for k, v in Configuracion.valores().items() if k.startswith("notif_")}
    return {**POR_DEFECTO, **{k: v for k, v in guardado.items() if v is not None}}


def _lista_numeros(texto):
    return sorted({int(x) for x in re.split(r"[,\s;]+", texto or "") if x.strip().isdigit()})


def _canales(texto):
    return [c for c in (texto or "").split(",") if c in CANALES]


def telefono_e164(celular):
    """0991234567 → +593991234567 y 022345678 → +59322345678 (Ecuador). None si no parece un teléfono."""
    num = "".join(ch for ch in (celular or "") if ch.isdigit())
    if num.startswith("0") and len(num) in (9, 10):
        num = "593" + num[1:]
    return "+" + num if len(num) >= 11 else None


# --------------------------------------------------------------------------
# Mensajes
# --------------------------------------------------------------------------
def componer(op, tipo, c=None, extra=None):
    from .documentos import _reemplazar, datos_del_caso

    c = c or config()
    datos = {k: ("" if v is None else str(v)) for k, v in datos_del_caso(op).items() if not k.startswith("_")}
    datos.update({k: ("" if v is None else str(v)) for k, v in (extra or {}).items()})
    return _reemplazar(c[f"notif_{tipo}_asunto"], datos), _reemplazar(c[f"notif_{tipo}_texto"], datos), datos


def guion(op, tipo, c=None, datos=None):
    """Texto que lee el bot en la llamada."""
    from .documentos import _reemplazar

    c = c or config()
    if datos is None:
        datos = componer(op, tipo, c)[2]
    return _reemplazar(c.get(f"notif_{tipo}_guion") or "", datos)


# --------------------------------------------------------------------------
# Envío por canal
# --------------------------------------------------------------------------
class ErrorEnvio(Exception):
    pass


def _http(url, datos, encabezados, formato="json", usuario_clave=None, timeout=20):
    if formato == "json":
        cuerpo = datos if isinstance(datos, bytes) else json.dumps(datos).encode()
        encabezados = {"Content-Type": "application/json", **encabezados}
    else:
        cuerpo = urllib.parse.urlencode(datos).encode()
        encabezados = {"Content-Type": "application/x-www-form-urlencoded", **encabezados}
    if usuario_clave:
        encabezados["Authorization"] = "Basic " + base64.b64encode(usuario_clave.encode()).decode()
    req = urllib.request.Request(url, data=cuerpo, headers=encabezados, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(2000).decode(errors="replace")
    except urllib.error.HTTPError as exc:
        raise ErrorEnvio(f"El proveedor respondió {exc.code}: {exc.read(500).decode(errors='replace')}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ErrorEnvio(f"No se pudo conectar con el proveedor: {exc}") from exc


def _webhook(c, canal, telefono, mensaje):
    url = c[f"notif_webhook_{canal}_url"]
    if not url.startswith("https://") and not url.startswith("http://"):
        raise ErrorEnvio("Falta la dirección web del proveedor.")
    plantilla = c[f"notif_webhook_{canal}_cuerpo"] or POR_DEFECTO[f"notif_webhook_{canal}_cuerpo"]
    cuerpo = (plantilla.replace("{{telefono}}", json.dumps(telefono)[1:-1])
              .replace("{{telefono_local}}", "0" + telefono[4:] if telefono.startswith("+593") else telefono)
              .replace("{{mensaje}}", json.dumps(mensaje, ensure_ascii=False)[1:-1]))
    encabezados = {}
    if c[f"notif_webhook_{canal}_auth"]:
        encabezados["Authorization"] = c[f"notif_webhook_{canal}_auth"]
    try:
        json.loads(cuerpo)
        return _http(url, cuerpo.encode(), encabezados)
    except ValueError:  # cuerpo como formulario: clave=valor&clave=valor
        datos = dict(urllib.parse.parse_qsl(cuerpo, keep_blank_values=True))
        return _http(url, datos, encabezados, formato="form")


def _twilio(c, canal, telefono, mensaje):
    sid, token = c["notif_twilio_sid"], c["notif_twilio_token"]
    desde = c["notif_twilio_whatsapp_desde" if canal == "whatsapp" else "notif_twilio_sms_desde"]
    if not (sid and token and desde):
        raise ErrorEnvio("Complete la cuenta, el token y el número de envío de Twilio.")
    para = telefono
    if canal == "whatsapp":
        desde = desde if desde.startswith("whatsapp:") else "whatsapp:" + desde
        para = "whatsapp:" + telefono
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    return _http(url, {"To": para, "From": desde, "Body": mensaje}, {}, formato="form", usuario_clave=f"{sid}:{token}")


def _twilio_llamada(c, telefono, texto):
    sid, token = c["notif_twilio_sid"], c["notif_twilio_token"]
    desde = c["notif_twilio_voz_desde"] or c["notif_twilio_sms_desde"]
    if not (sid and token and desde):
        raise ErrorEnvio("Complete la cuenta, el token y el número de Twilio habilitado para voz.")
    voz = (c.get("notif_llamada_voz") or "").strip()
    idioma = (c.get("notif_llamada_idioma") or "es-MX").strip()
    atributos = f' language="{escapar_xml(idioma)}"' + (f' voice="{escapar_xml(voz)}"' if voz else "")
    try:
        repetir = min(3, max(1, int(c.get("notif_llamada_repetir") or 1)))
    except ValueError:
        repetir = 1
    decir = f"<Say{atributos}>{escapar_xml(texto)}</Say>"
    twiml = '<Response><Pause length="1"/>' + '<Pause length="2"/>'.join([decir] * repetir) + "</Response>"
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
    return _http(url, {"To": telefono, "From": desde, "Twiml": twiml}, {}, formato="form",
                 usuario_clave=f"{sid}:{token}")


def _meta(c, tipo, telefono, datos):
    token, telefono_id = c["notif_meta_token"], c["notif_meta_telefono_id"]
    plantilla = c.get(f"notif_meta_plantilla_{'gracia' if tipo.startswith('gracia_') else tipo}")
    if not (token and telefono_id and plantilla):
        raise ErrorEnvio("Complete el token, el identificador del número y el nombre de la plantilla aprobada en Meta.")
    # Meta exige plantillas aprobadas para escribir primero al socio. Variables en este orden:
    # preventiva {{1}} nombre, {{2}} operación, {{3}} valor de la cuota, {{4}} fecha de pago;
    # temprana   {{1}} nombre, {{2}} operación, {{3}} días de mora, {{4}} valor vencido;
    # alivio     {{1}} nombre, {{2}} operación, {{3}} fin del alivio, {{4}} valor de la próxima cuota, {{5}} su fecha.
    # gracia     {{1}} nombre, {{2}} operación, {{3}} fin de la gracia, {{4}} cuánto falta, {{5}} primera cuota.
    if tipo.startswith("gracia_"):
        valores = [datos["nombre"], datos["operacion"], datos.get("gracia_fin"), datos.get("gracia_falta"),
                   datos.get("gracia_primera_cuota")]
    elif tipo == "alivio":
        valores = [datos["nombre"], datos["operacion"], datos.get("alivio_fin"), datos.get("alivio_valor_cuota"),
                   datos.get("alivio_proximo_pago")]
    elif tipo == "preventiva":
        valores = [datos["nombre"], datos["operacion"], datos["valor_cuota"], datos["fecha_proximo_pago"]]
    else:
        valores = [datos["nombre"], datos["operacion"], datos["dias_mora"], datos["valor_vencido"]]
    cuerpo = {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": telefono.lstrip("+"),
        "type": "template",
        "template": {"name": plantilla, "language": {"code": c["notif_meta_idioma"] or "es"},
                     "components": [{"type": "body",
                                     "parameters": [{"type": "text", "text": v or "-"} for v in valores]}]},
    }
    version = c["notif_meta_version"] or VERSION_META
    return _http(f"https://graph.facebook.com/{version}/{telefono_id}/messages", cuerpo,
                 {"Authorization": f"Bearer {token}"})


def simulando(c=None):
    c = c or config()
    return c.get("notif_simulacion") == "1"


def enviar_mensaje(canal, telefono, mensaje, tipo="preventiva", datos=None, c=None):
    """Envía un SMS, un WhatsApp o hace una llamada con el bot. Devuelve (estado, detalle)."""
    c = c or config()
    proveedor = c[f"notif_{canal}_proveedor"]
    if simulando(c) or proveedor == "simulacion":
        current_app.extensions.setdefault("mensajes_enviados", []).append(
            {"canal": canal, "telefono": telefono, "mensaje": mensaje, "proveedor": "simulacion"})
        return "simulado", "Modo simulación: no se envió."
    if proveedor == "ninguno" or proveedor not in PROVEEDORES or (canal != "whatsapp" and proveedor == "meta"):
        return "omitido", f"No hay proveedor de {CANALES[canal]} configurado."
    if current_app.config.get("MAIL_SUPPRESS_SEND") or current_app.config.get("CRM_SIN_MENSAJES"):
        current_app.extensions.setdefault("mensajes_enviados", []).append(
            {"canal": canal, "telefono": telefono, "mensaje": mensaje, "proveedor": proveedor})
        return "simulado", f"Modo de prueba ({PROVEEDORES[proveedor]}): no se envió."
    try:
        if proveedor == "twilio" and canal == "llamada":
            _, respuesta = _twilio_llamada(c, telefono, mensaje)
        elif proveedor == "twilio":
            _, respuesta = _twilio(c, canal, telefono, mensaje)
        elif proveedor == "meta":
            _, respuesta = _meta(c, tipo if tipo in TIPOS_GESTION else "preventiva", telefono, datos or {})
        else:
            _, respuesta = _webhook(c, canal, telefono, mensaje)
        return "enviado", respuesta[:300]
    except ErrorEnvio as exc:
        return "error", str(exc)[:500]


# --------------------------------------------------------------------------
# Notificar a un socio
# --------------------------------------------------------------------------
def destino_para(socio, canal):
    """Correo o teléfono (+593…) del titular para el canal: el elegido en la ficha para notificaciones o, si no
    hay, el principal y luego otro de los entregados para avisos. None si no hay ninguno válido."""
    from .contactos import destino_aviso

    valor, _ = destino_aviso(socio, canal)
    if not valor or canal == "correo":
        return valor
    return telefono_e164(valor)


def intentar(op, tipo, canal, c, momento, usuario=None, clave=None, compuesto=None, observacion_extra=""):
    """Un contacto por un canal: revisa datos, norma y proveedor, lo envía y, si salió, lo registra como
    gestión en el historial del socio. Devuelve la Notificacion (estado enviado|simulado|error|omitido)."""
    from .correo import enviar, remitente_de
    from .documentos import texto_a_html
    from .servicios import registrar_gestion

    socio = op.socio
    asunto, texto, datos = compuesto or componer(op, tipo, c)
    if canal == "llamada":
        mensaje = guion(op, tipo, c, datos) or texto
    else:
        mensaje = texto if canal != "correo" else f"{asunto}\n\n{texto}"
    n = Notificacion(operacion_id=op.id, socio_id=socio.id, usuario_id=usuario.id if usuario else None,
                     tipo=tipo, canal=canal, mensaje=mensaje, clave=clave, fecha=momento)
    db.session.add(n)
    medio = MEDIO_DEL_CANAL[canal]
    n.destino = destino_para(socio, canal)
    if not n.destino:
        n.estado, n.detalle = "omitido", ("El socio no tiene correo." if canal == "correo"
                                          else "El socio no tiene un teléfono válido." if canal == "llamada"
                                          else "El socio no tiene un celular válido.")
        return n
    problemas = verificar_contacto(socio, medio, momento, "titular")
    if problemas:
        n.estado, n.detalle = "omitido", ("Norma de contacto: " + " ".join(problemas))[:500]
        return n
    if canal == "correo" and simulando(c):
        n.estado, n.detalle = "simulado", "Modo simulación: no se envió."
    elif canal == "correo":
        reg = enviar(n.destino, asunto, texto_a_html(texto), f"aviso_{tipo}", clave=clave, usuario=usuario,
                     remitente=remitente_de(op, usuario))
        reg.socio_id = socio.id
        n.estado = {"enviado": "enviado"}.get(reg.estado, "error" if reg.estado == "error" else "omitido")
        n.detalle = reg.detalle
    else:
        n.estado, n.detalle = enviar_mensaje(canal, n.destino, mensaje, tipo, datos, c)
    if n.estado in ("enviado", "simulado"):
        responsable = usuario or op.asignado_a or User.query.filter_by(rol="admin", activo=True).first()
        if responsable:
            if canal == "llamada":
                resultado = "Llamada del bot realizada" if n.estado == "enviado" else "Llamada simulada (prueba)"
            else:
                resultado = "Notificación enviada" if n.estado == "enviado" else "Notificación simulada (prueba)"
            registrar_gestion(
                op, responsable, categoria="prejudicial", tipo=f"{NOMBRE_GESTION.get(tipo, 'Aviso')} por {CANALES[canal]}",
                resultado=resultado, contacto=n.destino,
                observacion=(((Gestion.FRASE_AUTOMATICA + " " if not usuario else "") + observacion_extra
                              + ("Guion leído: " if canal == "llamada" else "") + n.mensaje)[:4000]),
                medio=medio, interlocutor="titular", fecha_contacto=momento, origen="automatico")
    return n


def notificar(op, tipo, canales, usuario=None, clave=None, c=None, momento=None, extra=None):
    """Envía el aviso `tipo` de la operación por los canales indicados. Devuelve las Notificacion creadas.

    WhatsApp y SMS cuentan como el mismo medio ("mensaje") para la norma: si se envía por WhatsApp,
    el SMS solo se usa cuando WhatsApp no fue posible.

    Si ninguno de los canales elegidos funciona (por ejemplo, no hay proveedor), sale por correo.
    """
    c = c or config()
    momento = momento or ahora()
    compuesto = componer(op, tipo, c, extra)
    creadas = []
    mensaje_enviado = salio = False
    orden = sorted(canales, key=lambda x: list(CANALES).index(x))
    for canal in orden + ([] if "correo" in orden else ["correo"]):
        if salio and canal == "correo" and "correo" not in orden:
            break  # el correo es el medio mínimo: solo si nada de lo elegido salió
        clave_canal = f"{clave}:{canal}" if clave else None
        if clave_canal and Notificacion.query.filter(Notificacion.clave == clave_canal,
                                                     Notificacion.estado.in_(("enviado", "simulado"))).first():
            mensaje_enviado = mensaje_enviado or MEDIO_DEL_CANAL[canal] == "mensaje"
            salio = True
            continue  # este aviso ya salió por este canal
        if clave_canal and Notificacion.query.filter(Notificacion.clave == clave_canal,
                                                     Notificacion.estado == "omitido").first():
            continue  # ya se revisó hoy y no correspondía; no se repite el registro
        if MEDIO_DEL_CANAL[canal] == "mensaje" and mensaje_enviado:
            n = Notificacion(operacion_id=op.id, socio_id=op.socio_id, usuario_id=usuario.id if usuario else None,
                             tipo=tipo, canal=canal, mensaje=compuesto[1], clave=clave_canal, fecha=momento,
                             estado="omitido", detalle="Ya se envió un mensaje por WhatsApp.")
            db.session.add(n)
            creadas.append(n)
            continue
        n = intentar(op, tipo, canal, c, momento, usuario=usuario, clave=clave_canal, compuesto=compuesto)
        creadas.append(n)
        if n.estado in ("enviado", "simulado"):
            salio = True
            mensaje_enviado = mensaje_enviado or MEDIO_DEL_CANAL[canal] == "mensaje"
    return creadas


def casos_del_dia(tipo, fecha=None, c=None):
    """Operaciones activas a las que hoy les corresponde el aviso `tipo`."""
    c = c or config()
    fecha = fecha or hoy()
    base = Operacion.query.filter(Operacion.estado == "activa", Operacion.tipo_cartera == "extrajudicial")
    if tipo == "preventiva":
        dias = _lista_numeros(c["notif_preventiva_dias"])
        fechas = [fecha + timedelta(days=d) for d in dias]
        return base.filter(Operacion.fecha_proximo_pago.in_(fechas),
                           db.or_(Operacion.dias_mora.is_(None), Operacion.dias_mora <= 0)).all()
    desde, hasta = int(c["notif_temprana_desde"] or 1), int(c["notif_temprana_hasta"] or 30)
    dias = [d for d in _lista_numeros(c["notif_temprana_dias"]) if desde <= d <= hasta]
    return base.filter(Operacion.dias_mora.in_(dias)).all() if dias else []


def enviar_automaticas(fecha=None):
    """Avisos del día (lo llama la agenda diaria). Devuelve {tipo: enviados}."""
    from .reclamos import frena_automaticos

    c = config()
    fecha = fecha or hoy()
    resumen = {}
    for tipo in TIPOS:
        if c[f"notif_{tipo}_activa"] != "1":
            continue
        canales = _canales(c[f"notif_{tipo}_canales"])
        enviados = 0
        for op in casos_del_dia(tipo, fecha, c):
            if frena_automaticos(op):
                continue  # reclamo con cobranza suspendida o «solo según lo establecido»: no salen avisos automáticos
            marca = op.fecha_proximo_pago.isoformat() if tipo == "preventiva" and op.fecha_proximo_pago else f"m{op.dias_mora}"
            clave = f"aviso:{tipo}:{op.id}:{marca}:{fecha.isoformat()}"
            enviados += sum(n.estado in ("enviado", "simulado") for n in notificar(op, tipo, canales, clave=clave, c=c))
        resumen[tipo] = enviados
    db.session.commit()
    return resumen


# --------------------------------------------------------------------------
# Pantallas
# --------------------------------------------------------------------------
@bp.route("/admin/notificaciones", methods=["GET", "POST"])
@rol_requerido("admin")
def configurar():
    c = config()
    if request.method == "POST":
        accion = request.form.get("accion", "guardar")
        if accion == "guardar":
            for clave in POR_DEFECTO:
                if clave.endswith("_activa") or clave in CASILLAS:
                    valor = "1" if request.form.get(clave) else "0"
                elif clave.endswith("_canales"):
                    valor = ",".join(_canales(",".join(request.form.getlist(clave))))
                else:
                    valor = request.form.get(clave)
                    if valor is None:
                        continue
                    valor = valor.strip()
                    if clave in SECRETOS and not valor:
                        continue  # vacío = conservar la clave guardada
                db.session.merge(Configuracion(clave=clave, valor=valor))
            auditar("configuracion", "Notificaciones al socio (preventiva, temprana y proveedores)")
            db.session.commit()
            flash("Configuración de notificaciones guardada.", "success")
        elif accion == "prueba":
            canal = request.form.get("canal_prueba")
            destino = (request.form.get("destino_prueba") or "").strip()
            texto = "Mensaje de prueba de ManzCore 360: la configuración funciona."
            if canal == "correo":
                from .correo import enviar
                reg = enviar(destino, "Prueba de notificaciones", f"<p>{texto}</p>", "prueba", usuario=current_user)
                estado, detalle = reg.estado, reg.detalle
            elif canal == "llamada" and telefono_e164(destino):
                estado, detalle = enviar_mensaje(canal, telefono_e164(destino), texto, "preventiva", {}, c)
            elif canal in ("sms", "whatsapp") and telefono_e164(destino):
                estado, detalle = enviar_mensaje(canal, telefono_e164(destino), texto, "preventiva",
                                                 {"nombre": "Prueba", "operacion": "0000", "valor_cuota": "$ 1.00",
                                                  "fecha_proximo_pago": hoy().strftime("%d/%m/%Y"), "dias_mora": "0",
                                                  "valor_vencido": "$ 0.00"}, c)
            else:
                estado, detalle = "error", "Escriba un correo o un celular válido."
            db.session.add(Notificacion(tipo="prueba", canal=canal, destino=destino[:200], mensaje=texto, estado=estado,
                                        detalle=(detalle or "")[:500], usuario_id=current_user.id))
            db.session.commit()
            flash(f"Prueba por {CANALES.get(canal, canal)}: {estado}. {detalle or ''}",
                  "success" if estado in ("enviado", "simulado") else "danger")
        elif accion == "enviar_hoy":
            resumen = enviar_automaticas()
            flash("Avisos de hoy: " + (", ".join(f"{TIPOS[t].split(' (')[0].lower()}: {n}" for t, n in resumen.items())
                                       or "no hay avisos activos") + ".", "success")
        return redirect(url_for("notificaciones.configurar"))
    hoy_ = {t: len(casos_del_dia(t, c=c)) for t in TIPOS}
    ultimas = Notificacion.query.order_by(Notificacion.id.desc()).limit(50).all()
    from .documentos import CAMPOS
    return render_template("notificaciones/configurar.html", c=c, CANALES=CANALES, TIPOS=TIPOS, TIPOS_GESTION=TIPOS_GESTION,
                           PROVEEDORES=PROVEEDORES, SECRETOS=SECRETOS, hoy_=hoy_, ultimas=ultimas, CAMPOS=CAMPOS)


@bp.route("/notificaciones")
@rol_requerido("admin", "lider")
def historial():
    q = Notificacion.query
    f = request.args
    if f.get("tipo"):
        q = q.filter(Notificacion.tipo == f["tipo"])
    if f.get("canal"):
        q = q.filter(Notificacion.canal == f["canal"])
    if f.get("estado"):
        q = q.filter(Notificacion.estado == f["estado"])
    q = q.order_by(Notificacion.id.desc())
    if f.get("exportar"):
        return exportar.excel("notificaciones", "Notificaciones", [
            "Fecha", "Socio", "Cédula", "Operación", "Aviso", "Canal", "Destino", "Estado", "Detalle", "Mensaje"],
            [[n.fecha, n.socio.nombre if n.socio else "", n.socio.cedula if n.socio else "",
              n.operacion.numero if n.operacion else "", TIPOS_GESTION.get(n.tipo, n.tipo), CANALES.get(n.canal, n.canal),
              n.destino, n.estado, n.detalle, n.mensaje] for n in q.limit(20000)])
    pagina = q.paginate(per_page=100, error_out=False)
    return render_template("notificaciones/historial.html", pagina=pagina, TIPOS=TIPOS_GESTION, CANALES=CANALES, f=f)


@bp.route("/operacion/<int:op_id>/notificar", methods=["POST"])
@login_required
def notificar_manual(op_id):
    from .reclamos import caso_reservado

    op = db.get_or_404(Operacion, op_id)
    if not puede_ver_operacion(current_user, op):
        return redirect(url_for("main.inicio"))
    tipo = request.form.get("tipo")
    canales = _canales(",".join(request.form.getlist("canal")))
    if tipo not in TIPOS or not canales:
        flash("Elija el aviso y al menos un canal.", "danger")
    elif caso_reservado(current_user, op):
        flash("Este socio tiene un reclamo con la cobranza suspendida: solo el administrador puede contactarlo.", "danger")
    else:
        creadas = notificar(op, tipo, canales, usuario=current_user)
        db.session.commit()
        partes = [f"{CANALES[n.canal]}: {n.estado}" + (f" ({n.detalle})" if n.estado not in ("enviado",) and n.detalle else "")
                  for n in creadas]
        ok = any(n.estado in ("enviado", "simulado") for n in creadas)
        flash("Aviso al socio. " + "; ".join(partes), "success" if ok else "warning")
    return redirect(url_for("main.ficha", socio_id=op.socio_id))
