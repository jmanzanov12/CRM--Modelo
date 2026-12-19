"""Integración con el core sin programar y en línea.

Tres caminos, del más simple al más moderno, para que sirva con cualquier core:

1. **Carpeta de intercambio** (cores antiguos o sin API: COBOL, AS/400, FoxPro, Informix…).
   El core deja sus reportes en `entrada/` y el CRM los procesa solo cada pocos minutos:
     cartera_extrajudicial*.csv | .txt | .xls | .xlsx | .dbf | .xml   -> carga completa de ese tipo
     cartera_judicial*.*                                              -> carga completa judicial
     (si el nombre contiene "parcial", solo agrega o actualiza)
     pagos*.*        columnas numero_operacion, monto, fecha, referencia
   Lo procesado pasa a `procesados/` con un .log del resultado; lo que falla pasa a `errores/`.
   El CRM deja en `salida/` lo que el core puede leer: gestiones nuevas (con promesas de pago) y el
   estado de los acuerdos. La carpeta puede ser compartida de Windows, SFTP o una unidad de red.

2. **API REST** (docs/API.md y /api/v1/openapi.json).

3. **Eventos en línea** (patrón *outbox*): cada gestión, acuerdo o pago crea un evento que el core
   puede leer por la API (`GET /api/v1/eventos?desde=<id>`) o recibir al instante por *webhook*
   firmado con HMAC-SHA256. Si el core no responde, el evento se reintenta; nada se pierde.
"""
import csv
import hashlib
import hmac
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request

from flask import current_app
from sqlalchemy import event, inspect

from .models import Acuerdo, Configuracion, EventoIntegracion, Gestion, Operacion, Pago, db
from .utils import a_fecha, ahora

TIPOS_EVENTO = {
    "gestion.creada": "Gestión registrada (incluye promesas de pago)",
    "acuerdo.creado": "Acuerdo o acta registrada",
    "acuerdo.estado": "Acuerdo cumplido, incumplido o anulado",
    "pago.registrado": "Pago registrado",
}
CODIFICACIONES = {"utf-8-sig": "UTF-8 (recomendado)", "cp1252": "Windows-1252 / ANSI (sistemas antiguos)",
                  "latin-1": "ISO-8859-1 / Latin-1"}


def conf(clave, defecto=""):
    fila = db.session.get(Configuracion, clave)
    return fila.valor if fila and fila.valor not in (None, "") else defecto


def guardar_conf(clave, valor):
    fila = db.session.get(Configuracion, clave)
    if not fila:
        fila = Configuracion(clave=clave)
        db.session.add(fila)
    fila.valor = valor


# --------------------------------------------------------------------------
# Eventos (outbox)
# --------------------------------------------------------------------------
def _num(v):
    return float(v) if v is not None else None


def _f(v):
    return v.isoformat() if v else None


def datos_evento(tipo, obj):
    from .api import _acuerdo_json, _gestion_json

    if tipo == "gestion.creada":
        return _gestion_json(obj)
    if tipo.startswith("acuerdo."):
        d = _acuerdo_json(obj)
        if tipo == "acuerdo.estado":
            d.pop("cuotas", None)
        return d
    if tipo == "pago.registrado":
        return {"id": obj.id, "numero_operacion": obj.operacion.numero if obj.operacion else None,
                "fecha": _f(obj.fecha), "monto": _num(obj.monto), "origen": obj.origen, "referencia": obj.referencia}
    return {"id": obj.id}


def _en_flush(session, _contexto):
    pendientes = session.info.setdefault("eventos_crm", [])
    for obj in session.new:
        if isinstance(obj, Gestion):
            pendientes.append(("gestion.creada", obj))
        elif isinstance(obj, Acuerdo):
            pendientes.append(("acuerdo.creado", obj))
        elif isinstance(obj, Pago):
            # Los pagos que informa el propio core no se le devuelven como evento.
            if obj.origen != "core":
                pendientes.append(("pago.registrado", obj))
    for obj in session.dirty:
        if isinstance(obj, Acuerdo) and obj not in session.new:
            hist = inspect(obj).attrs.estado.history
            if hist.has_changes():
                pendientes.append(("acuerdo.estado", obj))


def _antes_de_confirmar(session):
    if session.new or session.dirty:
        session.flush()  # para conocer los id y detectar lo que se va a guardar
    pendientes = session.info.pop("eventos_crm", [])
    if not pendientes:
        return
    vistos = set()
    for tipo, obj in pendientes:
        if obj.id is None or (tipo, obj.id) in vistos:
            continue
        vistos.add((tipo, obj.id))
        try:
            datos = datos_evento(tipo, obj)
        except Exception:  # nunca impedir la operación del usuario por la integración
            datos = {"id": obj.id}
        session.add(EventoIntegracion(tipo=tipo, referencia_id=obj.id,
                                      datos=json.dumps(datos, ensure_ascii=False, default=str)))


def _al_revertir(session):
    session.info.pop("eventos_crm", None)


def registrar_eventos():
    """Conecta los eventos de SQLAlchemy (una sola vez por proceso)."""
    from sqlalchemy.orm import Session

    if getattr(registrar_eventos, "_hecho", False):
        return
    event.listen(Session, "after_flush", _en_flush)
    event.listen(Session, "before_commit", _antes_de_confirmar)
    event.listen(Session, "after_rollback", _al_revertir)
    registrar_eventos._hecho = True


def evento_json(e):
    return {"id": e.id, "tipo": e.tipo, "fecha": _f(e.creado), "datos": json.loads(e.datos or "{}")}


def firmar(secreto, cuerpo):
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


def purgar_eventos():
    """Los eventos se guardan 90 días (configurable): suficiente para que un core apagado se ponga al día."""
    from datetime import timedelta

    dias = int(conf("eventos_dias_conservar", "90") or 90)
    borrados = EventoIntegracion.query.filter(EventoIntegracion.creado < ahora() - timedelta(days=dias)) \
        .delete(synchronize_session=False)
    db.session.commit()
    return borrados


def enviar_webhooks(limite=200):
    """Envía en orden los eventos pendientes a la dirección configurada. Se detiene en el primer error para
    no desordenar los eventos; el siguiente ciclo reintenta."""
    url = conf("webhook_url")
    if not url:
        return {"enviados": 0, "pendientes": 0, "error": None}
    secreto = conf("webhook_secreto")
    tipos = set(filter(None, conf("webhook_eventos", ",".join(TIPOS_EVENTO)).split(",")))
    pendientes = EventoIntegracion.query.filter(EventoIntegracion.enviado.is_(None)) \
        .order_by(EventoIntegracion.id).limit(limite).all()
    enviados, error = 0, None
    for e in pendientes:
        if e.tipo not in tipos:
            e.enviado = ahora()
            continue
        cuerpo = json.dumps(evento_json(e), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=cuerpo, method="POST", headers={
            "Content-Type": "application/json; charset=utf-8", "X-CRM-Evento": e.tipo, "X-CRM-Id": str(e.id),
            "X-CRM-Firma": firmar(secreto, cuerpo) if secreto else "", "User-Agent": "CRM-Cobranza/1"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status >= 300:
                    raise urllib.error.HTTPError(url, resp.status, "respuesta no exitosa", resp.headers, None)
            e.enviado = ahora()
            enviados += 1
        except Exception as exc:  # red caída, core apagado, certificado, etc.
            e.intentos = (e.intentos or 0) + 1
            e.ultimo_error = str(exc)[:300]
            error = e.ultimo_error
            break
    db.session.commit()
    restantes = EventoIntegracion.query.filter(EventoIntegracion.enviado.is_(None)).count()
    return {"enviados": enviados, "pendientes": restantes, "error": error}


# --------------------------------------------------------------------------
# Carpeta de intercambio
# --------------------------------------------------------------------------
def carpeta_base():
    ruta = conf("intercambio_carpeta") or os.path.join(os.path.dirname(current_app.config["UPLOAD_FOLDER"]),
                                                        "intercambio")
    for sub in ("entrada", "procesados", "errores", "salida"):
        os.makedirs(os.path.join(ruta, sub), exist_ok=True)
    return ruta


def _tipo_archivo(nombre):
    n = nombre.lower()
    if n.startswith("pagos"):
        return "pagos"
    if n.startswith(("cartera_extrajudicial", "extrajudicial")):
        return "extrajudicial"
    if n.startswith(("cartera_judicial", "judicial")):
        return "judicial"
    return None


ALIAS_PAGOS = {"numero_operacion": "numero_operacion", "operacion": "numero_operacion", "nro_operacion":
               "numero_operacion", "credito": "numero_operacion", "numero_credito": "numero_operacion",
               "monto": "monto", "valor": "monto", "valor_pagado": "monto", "monto_pago": "monto", "importe": "monto",
               "fecha": "fecha", "fecha_pago": "fecha", "fecha_transaccion": "fecha", "referencia": "referencia",
               "comprobante": "referencia", "numero_transaccion": "referencia", "transaccion": "referencia",
               "secuencial": "referencia"}


def procesar_pagos(filas_crudas, perfil_conf=None):
    from .conectores import aplicar_perfil
    from .servicios import aplicar_pago

    encabezado, filas = aplicar_perfil(filas_crudas, perfil_conf, ALIAS_PAGOS, ("numero_operacion", "monto"))
    if not encabezado:
        raise ValueError("No se encontraron las columnas numero_operacion y monto.")
    aplicados, errores = 0, []
    for f in filas:
        op = Operacion.query.filter_by(numero=str(f.get("numero_operacion") or "").strip()).first()
        try:
            if not op:
                raise ValueError("operación no encontrada")
            with db.session.begin_nested():
                aplicar_pago(op, f.get("monto"), a_fecha(f.get("fecha")), str(f.get("referencia") or "") or None,
                             "core")
            aplicados += 1
        except ValueError as exc:
            errores.append(f"fila {f['_fila']}: {exc}")
    db.session.commit()
    return aplicados, errores


def _estable(ruta, segundos=20):
    """Evita leer un archivo que el core todavía está copiando."""
    return time.time() - os.path.getmtime(ruta) >= segundos


def procesar_entrada(esperar=20):
    from .conectores import EXTENSIONES, leer_tabla, perfil
    from .importer import CargaError, leer_excel, procesar_carga

    base = carpeta_base()
    entrada = os.path.join(base, "entrada")
    conf_perfil = perfil(conf("intercambio_perfil"))
    resultados = []
    for nombre in sorted(os.listdir(entrada), key=lambda n: os.path.getmtime(os.path.join(entrada, n))):
        ruta = os.path.join(entrada, nombre)
        if not os.path.isfile(ruta) or nombre.startswith((".", "~")) or not _estable(ruta, esperar):
            continue
        sello = ahora().strftime("%Y%m%d_%H%M%S")
        tipo = _tipo_archivo(nombre)
        lineas, destino = [], "errores"
        try:
            if not nombre.lower().endswith(EXTENSIONES):
                raise ValueError("formato no aceptado")
            if not tipo:
                raise ValueError("el nombre debe empezar con cartera_extrajudicial, cartera_judicial o pagos")
            if tipo == "pagos":
                aplicados, errores = procesar_pagos(leer_tabla(ruta, nombre, conf_perfil), conf_perfil)
                lineas = [f"Pagos aplicados: {aplicados}"] + [f"Error {e}" for e in errores]
            else:
                filas = leer_excel(ruta, nombre, conf_perfil)
                # Sin una persona que autorice, las dobles asignaciones se EXCLUYEN (igual que por la API).
                carga = procesar_carga(filas, tipo, None, "carpeta", nombre, retirar="parcial" not in nombre.lower())
                lineas = [f"Carga {carga.id}: nuevos {carga.nuevos}, continúan {carga.continuan}, reingresos "
                          f"{carga.reingresos}, cambios de tipo {carga.cambios_tipo}, retirados {carga.retirados}, "
                          f"sin asignar {carga.sin_asignar}"]
                lineas += [f"Fila {d.fila} {d.numero_operacion}: {d.mensaje}"
                           for d in carga.detalles.filter(db.text("resultado in ('error', 'excluido')"))]
            destino = "procesados"
        except (CargaError, ValueError) as exc:
            db.session.rollback()
            lineas = [f"No se procesó: {exc}"]
        except Exception as exc:  # archivo dañado u otro problema: no detener el ciclo
            db.session.rollback()
            lineas = [f"No se procesó (error inesperado): {exc}"]
        final = os.path.join(base, destino, f"{sello}_{nombre}")
        shutil.move(ruta, final)
        with open(final + ".log", "w", encoding="utf-8") as fh:
            fh.write("\n".join(lineas) + "\n")
        resultados.append({"archivo": nombre, "destino": destino, "detalle": lineas[0] if lineas else ""})
    return resultados


def _escribir_csv(ruta, encabezados, filas, codificacion):
    with open(ruta, "w", newline="", encoding=codificacion, errors="replace") as fh:
        w = csv.writer(fh, delimiter=conf("intercambio_separador", ";"))
        w.writerow(encabezados)
        for f in filas:
            w.writerow(["" if v is None else v for v in f])


def generar_salida():
    """Deja en salida/ las gestiones nuevas desde la última vez y el estado actual de los acuerdos."""
    base = carpeta_base()
    codificacion = conf("intercambio_codificacion", "utf-8-sig")
    ultima = int(conf("intercambio_ultima_gestion", "0") or 0)
    gestiones = Gestion.query.filter(Gestion.id > ultima).order_by(Gestion.id).all()
    sello = ahora().strftime("%Y%m%d_%H%M%S")
    archivos = []
    if gestiones:
        ruta = os.path.join(base, "salida", f"gestiones_{sello}.csv")
        _escribir_csv(ruta, ["id", "fecha", "cedula", "numero_operacion", "categoria", "tipo", "resultado",
                             "estado_procesal", "monto_promesa", "fecha_promesa", "usuario", "observacion"],
                      [[g.id, g.fecha.strftime("%Y-%m-%d %H:%M") if g.fecha else "", g.socio.cedula,
                        g.operacion.numero if g.operacion else "", g.categoria, g.tipo, g.resultado,
                        g.estado_procesal, g.monto_promesa, _f(g.fecha_promesa), g.usuario.usuario,
                        (g.observacion or "").replace("\n", " ")] for g in gestiones], codificacion)
        guardar_conf("intercambio_ultima_gestion", str(gestiones[-1].id))
        archivos.append(os.path.basename(ruta))
    acuerdos = Acuerdo.query.filter(Acuerdo.estado.in_(("vigente", "incumplido"))).order_by(Acuerdo.id).all()
    ruta = os.path.join(base, "salida", "acuerdos_vigentes.csv")
    _escribir_csv(ruta, ["id", "tipo", "cedula", "numero_operacion", "fecha", "estado", "monto_total", "pagado",
                         "saldo", "proxima_cuota", "valor_proxima_cuota"],
                  [[a.id, a.tipo, a.socio.cedula, a.operacion.numero if a.operacion else "", _f(a.fecha), a.estado,
                    a.monto_total, a.total_pagado, a.saldo,
                    *next(([_f(c.fecha_vencimiento), c.monto] for c in a.cuotas if not c.pagada), ["", ""])]
                   for a in acuerdos], codificacion)
    archivos.append(os.path.basename(ruta))
    db.session.commit()
    return archivos


def ciclo_integracion(forzar=False):
    """Una vuelta: carpeta de intercambio (si está activa) y envío de eventos por webhook."""
    resumen = {}
    if forzar or conf("intercambio_activo") == "1":
        resumen["entrada"] = procesar_entrada(esperar=0 if forzar else 20)
        resumen["salida"] = generar_salida()
    resumen["webhooks"] = enviar_webhooks()
    return resumen


def iniciar_integracion(app):
    """Hilo que corre el ciclo cada minuto mientras el CRM está encendido (cada entidad, el suyo)."""
    def ciclo():
        contador = 0
        while True:
            try:
                with app.app_context():
                    minutos = int(conf("intercambio_minutos", "5") or 5)
                    if contador % max(minutos, 1) == 0 and conf("intercambio_activo") == "1":
                        procesar_entrada()
                        generar_salida()
                    enviar_webhooks()
                    if contador % 10 == 0:  # corte diario de cartera desde la carpeta compartida
                        from .corte_diario import revisar_corte

                        revisar_corte()
                    if contador % 1440 == 0:
                        purgar_eventos()
            except Exception as exc:  # nunca detener el servidor por la integración
                app.logger.error(f"Error en la integración con el core: {exc}")
            contador += 1
            time.sleep(60)

    hilo = threading.Thread(target=ciclo, name="integracion-core", daemon=True)
    hilo.start()
    return hilo
