"""Validación de firmas electrónicas en documentos PDF (estados de cuenta, actas, certificados…).

Revisa cada firma del PDF con pyHanko y responde, en lenguaje sencillo:
  * si el documento NO fue alterado después de firmarse (integridad),
  * quién lo firmó, con qué certificado, quién lo emitió y cuándo se firmó,
  * si el certificado pertenece a una entidad de certificación de confianza (las raíces que el administrador
    cargó en "Firma electrónica": Banco Central, Security Data, ANF, Consejo de la Judicatura, Uanataca…),
  * si estaba revocado (consulta en línea a la entidad emisora, si el servidor tiene salida a Internet).

Estados que se guardan en Documento.firma_estado:
  valida     → íntegro y firmado con un certificado de una entidad de confianza, vigente al firmar.
  integra    → íntegro, pero no se pudo confirmar la cadena de confianza (falta cargar la raíz del emisor o
               no hubo conexión para revisar revocación). Revise el detalle.
  invalida   → el documento fue modificado después de firmar o la firma no corresponde.
  sin_firma  → el PDF no tiene firmas electrónicas.
  error      → el archivo no se pudo leer como PDF.

Para tener certeza legal plena, el resultado puede contrastarse con el validador oficial del Estado
(FirmaEC, Ministerio de Telecomunicaciones).
"""
import io
import json
import logging
import warnings

from flask import current_app

from .models import Configuracion, db
from .utils import ahora

log = logging.getLogger(__name__)
# pyHanko registra con traza completa cada cadena que no puede armar; el resultado ya lo explica.
logging.getLogger("pyhanko").setLevel(logging.CRITICAL)
logging.getLogger("pyhanko_certvalidator").setLevel(logging.CRITICAL)

ESTADOS = {
    "valida": ("Firma válida", "success", "bi-patch-check-fill"),
    "integra": ("Firmado, revisar emisor", "warning", "bi-patch-exclamation"),
    "invalida": ("Firma NO válida", "danger", "bi-patch-minus-fill"),
    "sin_firma": ("Sin firma electrónica", "secondary", "bi-file-earmark"),
    "error": ("No se pudo revisar", "secondary", "bi-question-circle"),
}
CLAVE_RAICES = "firma_raices_pem"


# --------------------------------------------------------------------------
# Certificados de confianza (los carga el administrador)
# --------------------------------------------------------------------------
def _leer_certificados(datos):
    """Lee uno o varios certificados en PEM o DER. Devuelve lista de asn1crypto.x509.Certificate."""
    from asn1crypto import pem, x509

    certs = []
    if pem.detect(datos):
        for _tipo, _cab, der in pem.unarmor(datos, multiple=True):
            certs.append(x509.Certificate.load(der))
    else:
        cert = x509.Certificate.load(datos)
        cert.native  # fuerza la lectura: si no es un certificado, falla aquí
        certs.append(cert)
    return certs


def raices_confianza():
    reg = db.session.get(Configuracion, CLAVE_RAICES)
    if not reg or not reg.valor:
        return []
    try:
        return _leer_certificados(reg.valor.encode())
    except Exception:  # texto dañado: mejor validar sin raíces que fallar
        log.exception("Certificados de confianza ilegibles")
        return []


def describir_certificado(cert):
    from datetime import timezone

    nat = cert.native["tbs_certificate"]
    sujeto, emisor = cert.subject.native, cert.issuer.native
    return {
        "nombre": sujeto.get("common_name") or cert.subject.human_friendly,
        "identificacion": sujeto.get("serial_number") or "",
        "organizacion": sujeto.get("organization_name") or "",
        "sujeto": cert.subject.human_friendly,
        "emisor": emisor.get("common_name") or emisor.get("organization_name") or cert.issuer.human_friendly,
        "desde": nat["validity"]["not_before"].astimezone(timezone.utc).strftime("%d/%m/%Y"),
        "hasta": nat["validity"]["not_after"].astimezone(timezone.utc).strftime("%d/%m/%Y"),
        "huella": cert.sha256.hex()[:16],
    }


def agregar_raices(datos):
    """Agrega certificados (archivo .cer/.crt/.pem) a la lista de confianza. Devuelve cuántos se agregaron."""
    from asn1crypto import pem

    nuevos = _leer_certificados(datos)
    actuales = raices_confianza()
    huellas = {c.sha256 for c in actuales}
    agregados = [c for c in nuevos if c.sha256 not in huellas]
    todos = actuales + agregados
    texto = b"".join(pem.armor("CERTIFICATE", c.dump()) for c in todos).decode()
    db.session.merge(Configuracion(clave=CLAVE_RAICES, valor=texto))
    return agregados


def quitar_raiz(huella):
    from asn1crypto import pem

    restantes = [c for c in raices_confianza() if not c.sha256.hex().startswith(huella)]
    texto = b"".join(pem.armor("CERTIFICATE", c.dump()) for c in restantes).decode()
    db.session.merge(Configuracion(clave=CLAVE_RAICES, valor=texto))


# --------------------------------------------------------------------------
# Validación
# --------------------------------------------------------------------------
def _contexto():
    from pyhanko_certvalidator import ValidationContext

    en_linea = current_app.config.get("FIRMA_REVISAR_REVOCACION", True)
    return ValidationContext(trust_roots=raices_confianza(), allow_fetching=en_linea,
                             revocation_mode="soft-fail")


def _fecha(dt):
    if not dt:
        return None
    from .utils import _tz

    try:
        return dt.astimezone(_tz()).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(dt)


def validar_pdf(datos):
    """Valida las firmas de un PDF (bytes). Devuelve dict con estado, resumen y firmas."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.validation import validate_pdf_signature
    try:
        lector = PdfFileReader(io.BytesIO(datos), strict=False)
        firmas = list(lector.embedded_signatures)
    except Exception as exc:
        return {"estado": "error", "resumen": f"No se pudo leer el PDF ({exc.__class__.__name__}).", "firmas": []}
    if not firmas:
        return {"estado": "sin_firma", "resumen": "El PDF no tiene firmas electrónicas.", "firmas": []}

    resultado = []
    for i, firma in enumerate(firmas, 1):
        item = {"numero": i, "campo": firma.field_name}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                st = validate_pdf_signature(firma, _contexto())
            cert = st.signing_cert
            item.update(describir_certificado(cert))
            item["fecha_firma"] = _fecha(st.signer_reported_dt)
            if getattr(st, "timestamp_validity", None) is not None:
                item["sello_tiempo"] = _fecha(st.timestamp_validity.timestamp)
            item["integra"] = bool(st.intact and st.valid)
            item["confiable"] = bool(st.trusted)
            item["revocado"] = bool(getattr(st, "revoked", False))
            cobertura = getattr(st.coverage, "name", str(st.coverage))
            item["cubre_todo"] = cobertura == "ENTIRE_FILE"
            nivel = getattr(st.modification_level, "name", None) if st.modification_level is not None else None
            item["cambios_posteriores"] = nivel not in (None, "NONE")
            obs = []
            if not item["integra"]:
                obs.append("El documento fue modificado después de firmar o la firma no corresponde al contenido.")
            if item["revocado"]:
                obs.append("El certificado del firmante está REVOCADO.")
            if item["integra"] and not item["confiable"]:
                obs.append("No se pudo confirmar que el emisor del certificado sea una entidad de confianza "
                           "(cargue su certificado raíz en Firma electrónica) o no hubo conexión para revisarlo.")
            if item["integra"] and item["cambios_posteriores"]:
                obs.append("Después de esta firma se agregó contenido permitido (otra firma, anotaciones o campos).")
            item["observaciones"] = obs
            if not item["integra"] or item["revocado"]:
                item["estado"] = "invalida"
            elif item["confiable"]:
                item["estado"] = "valida"
            else:
                item["estado"] = "integra"
        except Exception as exc:  # firma con estructura dañada
            log.info("Firma ilegible: %s", exc)
            item.update(estado="invalida", integra=False, confiable=False,
                        observaciones=[f"La firma no se pudo verificar ({exc.__class__.__name__})."])
        resultado.append(item)

    estados = {f["estado"] for f in resultado}
    estado = "invalida" if "invalida" in estados else ("integra" if "integra" in estados else "valida")
    nombres = ", ".join(f.get("nombre", "?") for f in resultado)
    resumen = {
        "valida": f"{len(resultado)} firma(s) válida(s): {nombres}.",
        "integra": f"Documento íntegro, firmado por {nombres}. Falta confirmar la entidad emisora.",
        "invalida": "Al menos una firma NO es válida o el documento fue alterado después de firmar.",
    }[estado]
    return {"estado": estado, "resumen": resumen, "firmas": resultado}


def revisar_documento(doc, ruta):
    """Valida el PDF guardado en `ruta` y guarda el resultado en el Documento."""
    if not doc.es_pdf:
        return None
    try:
        with open(ruta, "rb") as fh:
            res = validar_pdf(fh.read())
    except OSError:
        res = {"estado": "error", "resumen": "No se encontró el archivo.", "firmas": []}
    doc.firma_estado = res["estado"]
    doc.firma_detalle = json.dumps(res, ensure_ascii=False)
    doc.firma_revisada = ahora()
    return res
