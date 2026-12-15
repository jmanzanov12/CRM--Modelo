# Utilidad de pruebas (no es parte del CRM).
"""Utilidad de pruebas: crea una CA, un certificado de firmante y un PDF firmado."""
import io
import warnings
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def _nombre(cn):
    return x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME, "EC"), x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def crear_ca_y_firmante(nombre="JUAN PEREZ"):
    ahora = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca = (x509.CertificateBuilder().subject_name(_nombre("CA DE PRUEBA")).issuer_name(_nombre("CA DE PRUEBA"))
          .public_key(ca_key.public_key()).serial_number(1).not_valid_before(ahora - timedelta(days=1))
          .not_valid_after(ahora + timedelta(days=365))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                                       encipher_only=False, decipher_only=False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (x509.CertificateBuilder().subject_name(_nombre(nombre)).issuer_name(ca.subject)
            .public_key(key.public_key()).serial_number(2).not_valid_before(ahora - timedelta(days=1))
            .not_valid_after(ahora + timedelta(days=365))
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .sign(ca_key, hashes.SHA256()))
    return ca, key, cert


def pdf_simple():
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (200, 100), "white").save(b, "PDF")
    return b.getvalue()


def pdf_firmado(key, cert, ca):
    from asn1crypto import keys as akeys, x509 as ax509
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.sign import signers
        from pyhanko_certvalidator.registry import SimpleCertificateStore

    der_key = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    firmante = signers.SimpleSigner(
        signing_cert=ax509.Certificate.load(cert.public_bytes(serialization.Encoding.DER)),
        signing_key=akeys.PrivateKeyInfo.load(der_key),
        cert_registry=SimpleCertificateStore.from_certs([ax509.Certificate.load(ca.public_bytes(serialization.Encoding.DER))]))
    w = IncrementalPdfFileWriter(io.BytesIO(pdf_simple()), strict=False)
    out = signers.sign_pdf(w, signers.PdfSignatureMetadata(field_name="Firma1"), signer=firmante)
    return out.getvalue()
