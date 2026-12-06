"""Persistent LAN device identity and its verified TLS server context."""
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from secrets import compare_digest, token_bytes
import ssl
from uuid import uuid4

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from platform_adapters.atomic_fs import atomic_write
from platform_adapters.locks import ProcessLock, RoutingLock
from platform_adapters.secrets import SecretStore
from .pairing_uri import base64url, uuid4_string


def _spki(key):
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def certificate_fingerprint(cert):
    return "sha256:" + base64url(hashlib.sha256(_spki(cert.public_key())).digest())


def _check_certificate(cert, device_id, key):
    public = cert.public_key()
    if (cert.version != x509.Version.v3 or not isinstance(public, ec.EllipticCurvePublicKey)
            or not isinstance(public.curve, ec.SECP256R1)
            or not isinstance(key, ec.EllipticCurvePrivateKey)
            or not isinstance(key.curve, ec.SECP256R1)
            or not compare_digest(_spki(public), _spki(key.public_key()))):
        raise ValueError("LAN identity certificate and key do not match")
    cert.verify_directly_issued_by(cert)
    extensions = cert.extensions
    cons = extensions.get_extension_for_class(x509.BasicConstraints).value
    usage = extensions.get_extension_for_class(x509.KeyUsage).value
    eku = extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    san = extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    now = datetime.now(timezone.utc)
    if (cons.ca or cons.path_length is not None or not usage.digital_signature
            or usage.key_cert_sign or usage.crl_sign or list(eku) != [ExtendedKeyUsageOID.SERVER_AUTH]
            or list(san) != [x509.UniformResourceIdentifier(f"urn:uuid:{device_id}")]
            or not cert.not_valid_before_utc <= now < cert.not_valid_after_utc):
        raise ValueError("Invalid LAN device certificate extensions or validity")


def _issue(device_id):
    now = datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Agent Monitor LAN")])
    start = now - timedelta(minutes=5)
    try:
        end = now.replace(year=now.year + 10)
    except ValueError:  # February 29.
        end = now.replace(year=now.year + 10, day=28)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(start).not_valid_after(end)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False),
                           critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(f"urn:uuid:{device_id}")]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    return key, cert


@dataclass(frozen=True)
class DeviceIdentity:
    device_id: str
    fp: str
    certificate: x509.Certificate
    _secrets: SecretStore
    _key_ref: str
    _data_dir: Path

    @property
    def cert_der(self):
        return self.certificate.public_bytes(serialization.Encoding.DER)

    def ssl_context(self):
        pem = self._secrets.load(self._key_ref)
        if pem is None:
            raise RuntimeError("LAN identity private key unavailable")
        key = serialization.load_pem_private_key(pem.encode(), None)
        _check_certificate(self.certificate, self.device_id, key)
        password = token_bytes(32)
        encrypted = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.BestAvailableEncryption(password))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        with self._secrets.temporary_private_file(encrypted) as key_file:
            with self._secrets.temporary_private_file(self.certificate.public_bytes(serialization.Encoding.PEM)) as cert_file:
                context.load_cert_chain(cert_file, key_file, password=password)
        return context


def _load(path, secrets):
    info = path.lstat()
    if path.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400 or info.st_size > 8192:
        raise ValueError("Unsafe LAN identity metadata")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {"device_id", "cert_der", "fp", "key_ref"}:
        raise ValueError("Invalid LAN identity metadata")
    device_id, ref = data["device_id"], data["key_ref"]
    if not uuid4_string(device_id) or not isinstance(ref, str) or not ref.startswith("lan-key-"):
        raise ValueError("Invalid LAN identity reference")
    if not uuid4_string(ref.removeprefix("lan-key-")):
        raise ValueError("Invalid LAN identity reference")
    cert = x509.load_der_x509_certificate(base64.b64decode(data["cert_der"], validate=True))
    fp = certificate_fingerprint(cert)
    if not isinstance(data["fp"], str) or not compare_digest(data["fp"], fp):
        raise ValueError("Invalid LAN identity fingerprint")
    pem = secrets.load(ref)
    if pem is None:
        raise ValueError("Missing LAN device key")
    _check_certificate(cert, device_id, serialization.load_pem_private_key(pem.encode("ascii"), None))
    return DeviceIdentity(device_id, fp, cert, secrets, ref, path.parent)


def _save(path, secrets, device_id):
    key, cert = _issue(device_id)
    fp = certificate_fingerprint(cert)
    ref = f"lan-key-{uuid4()}"
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    secrets.store(ref, pem.decode("ascii"))
    atomic_write(path, json.dumps({
        "device_id": device_id, "cert_der": base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii"),
        "fp": fp, "key_ref": ref,
    }))
    return _load(path, secrets)


def _has_existing_pairings(directory, pairing_store=None):
    if pairing_store is not None:
        return pairing_store.has_established_credentials()
    import sqlite3
    for candidate in (directory / "pairings.sqlite", directory / "relay.sqlite.pairings.sqlite"):
        if not candidate.is_file():
            continue
        try:
            with sqlite3.connect(candidate) as db:
                row = db.execute("SELECT 1 FROM paired_phones WHERE revoked_at IS NULL LIMIT 1").fetchone()
                if row:
                    return True
                row = db.execute("SELECT 1 FROM pairing_offers LIMIT 1").fetchone()
                if row:
                    return True
        except sqlite3.Error:
            return True
    return False


def load_or_create_identity(data_dir, *, secret_store=None, pairing_store=None):
    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = directory / "identity.json"
    secrets = secret_store if secret_store is not None else SecretStore(directory)
    with RoutingLock(directory / "identity.lock"):
        try:
            path.lstat()
        except FileNotFoundError:
            if _has_existing_pairings(directory, pairing_store):
                raise RuntimeError("Established LAN identity is missing; explicit reset required") from None
            return _save(path, secrets, str(uuid4()))
        try:
            return _load(path, secrets)
        except (OSError, ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm, x509.ExtensionNotFound):
            raise RuntimeError("LAN identity verification failed") from None


def identity_session_lock(data_dir):
    return ProcessLock(Path(data_dir) / "lan-identity-session.lock")


def reset_identity(data_dir, pairing_store, *, secret_store=None):
    """Rotate the identity while the LAN service is stopped and revoke all stored pairings."""
    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = directory / "identity.json"
    secrets = secret_store if secret_store is not None else SecretStore(directory)
    with identity_session_lock(directory), RoutingLock(directory / "identity.lock"):
        try:
            old = _load(path, secrets)
        except (OSError, ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm, x509.ExtensionNotFound):
            old = None
        pairing_store.invalidate_credentials()
        new = _save(path, secrets, old.device_id if old else str(uuid4()))
        if old is not None:
            secrets.delete(old._key_ref)
        return new
