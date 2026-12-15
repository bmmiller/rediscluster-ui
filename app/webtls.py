"""HTTPS for the web UI itself: certificate validation, self-signed generation,
encrypted storage, and the live TLS context used by the HTTPS listener (app.serve)."""
import datetime as dt
import hashlib
import ipaddress
import logging
import os
import ssl
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from . import security as sec
from .db import get_setting, put_setting

log = logging.getLogger("rcm.tls")
SETTING_KEY = "web_tls"
MAX_PEM = 256 * 1024


class CertError(ValueError):
    pass


# ------------------------------------------------------------------ parsing / validation
def _load_key(pem: bytes, passphrase: str | None):
    try:
        return serialization.load_pem_private_key(pem, password=passphrase.encode() if passphrase else None)
    except TypeError as e:  # encrypted key without passphrase, or passphrase for a plain key
        raise CertError("The private key is encrypted: enter its passphrase" if not passphrase
                        else "The private key is not encrypted: leave the passphrase empty") from e
    except ValueError as e:
        raise CertError("Could not read the private key (wrong passphrase, or not a PEM private key)") from e


def _key_desc(key) -> str:
    if isinstance(key, rsa.RSAPrivateKey | rsa.RSAPublicKey):
        return f"RSA {key.key_size}"
    if isinstance(key, ec.EllipticCurvePrivateKey | ec.EllipticCurvePublicKey):
        return f"EC {key.curve.name}"
    if isinstance(key, ed25519.Ed25519PrivateKey | ed25519.Ed25519PublicKey):
        return "Ed25519"
    if isinstance(key, ed448.Ed448PrivateKey | ed448.Ed448PublicKey):
        return "Ed448"
    return type(key).__name__


def _pub_bytes(key) -> bytes:
    pub = key.public_key() if hasattr(key, "private_bytes") else key
    return pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _name(n: x509.Name) -> str:
    return n.rfc4514_string() or "(empty)"


def _cn(n: x509.Name) -> str | None:
    attrs = n.get_attributes_for_oid(NameOID.COMMON_NAME)
    return attrs[0].value if attrs else None


def cert_info(cert: x509.Certificate, chain: list[x509.Certificate] | None = None) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    try:
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = [str(v) for v in sans.get_values_for_type(x509.DNSName)] + \
                [str(v) for v in sans.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        names = []
    not_after, not_before = cert.not_valid_after_utc, cert.not_valid_before_utc
    return {
        "subject": _name(cert.subject), "common_name": _cn(cert.subject), "issuer": _name(cert.issuer),
        "names": names, "serial": format(cert.serial_number, "x"),
        "not_before": not_before.isoformat(), "not_after": not_after.isoformat(),
        "days_left": (not_after - now).days, "expired": now > not_after, "not_yet_valid": now < not_before,
        "self_signed": cert.issuer == cert.subject,
        "key": _key_desc(cert.public_key()),
        "sha256": hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
        "chain": [{"subject": _name(c.subject), "issuer": _name(c.issuer),
                   "not_after": c.not_valid_after_utc.isoformat()} for c in (chain or [])],
    }


def _order_chain(leaf: x509.Certificate, others: list[x509.Certificate]) -> list[x509.Certificate]:
    """Intermediates in issuing order from the leaf; unrelated certificates are dropped."""
    ordered, current, pool = [], leaf, list(others)
    while current.issuer != current.subject:  # stop at a self-signed root
        nxt = next((c for c in pool if c.subject == current.issuer), None)
        if nxt is None:
            break
        ordered.append(nxt)
        pool.remove(nxt)
        current = nxt
    return ordered


def validate(cert_pem: str, key_pem: str, passphrase: str | None = None) -> tuple[str, str, dict]:
    """Check a certificate (optionally followed by its chain) and private key.

    Returns (fullchain_pem, unencrypted_key_pem, info). Raises CertError with a readable message."""
    if not cert_pem.strip() or not key_pem.strip():
        raise CertError("Both the certificate and the private key are required")
    if len(cert_pem) > MAX_PEM or len(key_pem) > MAX_PEM:
        raise CertError("Certificate or key is too large")
    if "PRIVATE KEY" in cert_pem and "CERTIFICATE" not in cert_pem:
        raise CertError("The certificate field contains a private key; the two fields look swapped")
    try:
        certs = x509.load_pem_x509_certificates(cert_pem.encode())
    except ValueError as e:
        raise CertError("Could not read the certificate: paste PEM text starting with "
                        "-----BEGIN CERTIFICATE-----") from e
    key = _load_key(key_pem.encode(), passphrase)
    return _finish(certs, key)


def from_pkcs12(data: bytes, passphrase: str | None) -> tuple[str, str, dict]:
    """Accept a .pfx/.p12 bundle."""
    try:
        key, cert, extra = pkcs12.load_key_and_certificates(data, passphrase.encode() if passphrase else None)
    except ValueError as e:
        raise CertError("Could not open the PKCS#12 file (wrong password or not a .pfx/.p12 file)") from e
    if key is None or cert is None:
        raise CertError("The PKCS#12 file must contain both a certificate and its private key")
    return _finish([cert, *extra], key)


def _finish(certs: list[x509.Certificate], key) -> tuple[str, str, dict]:
    if not certs:
        raise CertError("No certificate found")
    kpub = _pub_bytes(key)
    leaf = next((c for c in certs if _pub_bytes(c.public_key()) == kpub), None)
    if leaf is None:
        raise CertError("The private key does not match the certificate")
    chain = _order_chain(leaf, [c for c in certs if c is not leaf])
    info = cert_info(leaf, chain)
    if info["expired"]:
        raise CertError(f"The certificate expired on {info['not_after'][:10]}")
    try:
        eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if ExtendedKeyUsageOID.SERVER_AUTH not in eku and ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE not in eku:
            raise CertError("The certificate is not valid for server authentication (extended key usage)")
    except x509.ExtensionNotFound:
        pass
    fullchain = b"".join(c.public_bytes(serialization.Encoding.PEM) for c in [leaf, *chain]).decode()
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    # Make sure OpenSSL accepts the pair exactly as it will be served.
    _context(fullchain, key_pem)
    return fullchain, key_pem, info


def generate_self_signed(names: list[str], days: int = 365) -> tuple[str, str, dict]:
    names = [n.strip() for n in names if n.strip()]
    if not names:
        raise CertError("Enter at least one host name or IP address")
    if not 1 <= days <= 825:
        raise CertError("Validity must be between 1 and 825 days")
    alt = []
    for n in names:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            if len(n) > 253 or any(ch.isspace() for ch in n):
                raise CertError(f"Invalid host name: {n}") from None
            alt.append(x509.DNSName(n))
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0][:64]),
                         x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Redis Cluster Manager (self-signed)")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256()))
    return _finish([cert], key)


# ------------------------------------------------------------------ storage
def load(db) -> dict | None:
    """Stored certificate: {cert_pem, key_pem, info, redirect_http, source}. Key decrypted."""
    s = get_setting(db, SETTING_KEY)
    if not s:
        return None
    return {**s, "key_pem": sec.decrypt(s["key_enc"])}


def save(db, cert_pem: str, key_pem: str, info: dict, source: str, username: str, redirect_http: bool) -> None:
    put_setting(db, SETTING_KEY, {"cert_pem": cert_pem, "key_enc": sec.encrypt(key_pem), "info": info,
                                  "source": source, "redirect_http": redirect_http}, username)


def set_redirect(db, enabled: bool, username: str) -> None:
    s = get_setting(db, SETTING_KEY)
    if not s:
        raise CertError("Install a certificate first")
    s["redirect_http"] = enabled
    put_setting(db, SETTING_KEY, s, username)


def delete(db, username: str) -> None:
    put_setting(db, SETTING_KEY, None, username)


# ------------------------------------------------------------------ live TLS context
def _context(cert_pem: str, key_pem: str, ctx: ssl.SSLContext | None = None) -> ssl.SSLContext:
    """Load a cert/key pair into a (new or existing) server context. Existing contexts switch
    to the new certificate for every new connection, without restarting the listener."""
    ctx = ctx or new_server_context()
    fd, path = tempfile.mkstemp(prefix="rcm-web-", suffix=".pem")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(key_pem + "\n" + cert_pem)
        ctx.load_cert_chain(path)
    except ssl.SSLError as e:
        raise CertError(f"OpenSSL rejected the certificate or key: {e.reason or e}") from e
    finally:
        os.unlink(path)
    return ctx


def new_server_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


class Runtime:
    """Set by app.serve when it manages the listeners; absent under a plain `uvicorn` command."""
    managed = False
    https_port: int | None = None
    https_public_port: int | None = None
    https_running = False
    redirect_http = False
    apply_cb = None  # async callable(cert_pem | None, key_pem | None)

    def status(self) -> dict:
        return {"managed": self.managed, "https_running": self.https_running, "https_port": self.https_port,
                "https_public_port": self.https_public_port, "redirect_http": self.redirect_http}


runtime = Runtime()


async def apply(stored: dict | None) -> None:
    """Make the running HTTPS listener match the stored certificate (start, swap or stop)."""
    runtime.redirect_http = bool(stored and stored.get("redirect_http"))
    if runtime.managed and runtime.apply_cb:
        await runtime.apply_cb(stored["cert_pem"] if stored else None, stored["key_pem"] if stored else None)
