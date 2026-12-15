"""Web UI certificate: validation, self-signed generation, storage, API, redirect, live apply hook."""
import base64
import datetime as dt

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app import webtls
from app.db import AppSetting, SessionLocal

NOW = dt.datetime.now(dt.timezone.utc)


def make_cert(cn, issuer_cn, pub, signer, ca=False, days=90, start=-1, san=None, eku=ExtendedKeyUsageOID.SERVER_AUTH):
    b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
         .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn)])).public_key(pub)
         .serial_number(x509.random_serial_number())
         .not_valid_before(NOW + dt.timedelta(days=start)).not_valid_after(NOW + dt.timedelta(days=days))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if san:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(s) for s in san]), critical=False)
    if eku and not ca:
        b = b.add_extension(x509.ExtendedKeyUsage([eku]), critical=False)
    return b.sign(signer, hashes.SHA256())


def pem(c):
    return c.public_bytes(serialization.Encoding.PEM).decode()


def key_pem(k, password=None):
    enc = serialization.BestAvailableEncryption(password.encode()) if password else serialization.NoEncryption()
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc).decode()


@pytest.fixture(scope="module")
def pki():
    root_k, inter_k, leaf_k = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1()), \
        rsa.generate_private_key(65537, 2048)
    root = make_cert("Root", "Root", root_k.public_key(), root_k, ca=True, days=3650)
    inter = make_cert("Inter", "Root", inter_k.public_key(), root_k, ca=True, days=1000)
    leaf = make_cert("ui.example.test", "Inter", leaf_k.public_key(), inter_k, san=["ui.example.test", "localhost"])
    return {"root": root, "inter": inter, "leaf": leaf, "leaf_k": leaf_k, "inter_k": inter_k, "root_k": root_k}


@pytest.fixture(autouse=True)
def reset_runtime():
    rt = webtls.runtime
    saved = (rt.managed, rt.https_running, rt.redirect_http, rt.apply_cb, rt.https_public_port)
    yield
    rt.managed, rt.https_running, rt.redirect_http, rt.apply_cb, rt.https_public_port = saved


# ---------------------------------------------------------------- validation
def test_validate_orders_chain_and_strips_passphrase(pki):
    chain_pem, kpem, info = webtls.validate(pem(pki["inter"]) + pem(pki["leaf"]),  # wrong order on purpose
                                            key_pem(pki["leaf_k"], "s3cret"), "s3cret")
    certs = x509.load_pem_x509_certificates(chain_pem.encode())
    assert [c.subject for c in certs] == [pki["leaf"].subject, pki["inter"].subject]
    assert "ENCRYPTED" not in kpem
    assert info["common_name"] == "ui.example.test" and info["names"] == ["ui.example.test", "localhost"]
    assert info["key"] == "RSA 2048" and not info["self_signed"] and info["chain"][0]["subject"] == "CN=Inter"
    assert 88 <= info["days_left"] <= 90 and len(info["sha256"]) == 64


def test_unrelated_certificates_are_dropped_from_chain(pki):
    other = make_cert("Other", "Other", pki["root_k"].public_key(), pki["root_k"], ca=True)
    chain_pem, _, info = webtls.validate(pem(pki["leaf"]) + pem(other) + pem(pki["inter"]), key_pem(pki["leaf_k"]))
    assert [c["subject"] for c in info["chain"]] == ["CN=Inter"]
    assert chain_pem.count("BEGIN CERTIFICATE") == 2


@pytest.mark.parametrize("case,msg", [
    ("missing", "Both"), ("swapped", "swapped"), ("garbage", "Could not read the certificate"),
    ("no_pass", "encrypted"), ("wrong_pass", "wrong passphrase"), ("extra_pass", "not encrypted"),
    ("mismatch", "does not match"), ("expired", "expired"), ("client_only", "server authentication"),
])
def test_validate_rejects(pki, case, msg):
    k = pki["leaf_k"]
    cert = pem(pki["leaf"])
    args = {
        "missing": ("", key_pem(k)), "swapped": (key_pem(k), cert), "garbage": ("hello", key_pem(k)),
        "no_pass": (cert, key_pem(k, "pw")), "wrong_pass": (cert, key_pem(k, "pw"), "nope"),
        "extra_pass": (cert, key_pem(k), "pw"), "mismatch": (cert, key_pem(pki["inter_k"])),
        "expired": (pem(make_cert("x", "Inter", k.public_key(), pki["inter_k"], days=-1, start=-30)), key_pem(k)),
        "client_only": (pem(make_cert("x", "Inter", k.public_key(), pki["inter_k"], eku=ExtendedKeyUsageOID.CLIENT_AUTH)),
                        key_pem(k)),
    }[case]
    with pytest.raises(webtls.CertError, match=msg):
        webtls.validate(*args)


def test_pkcs12(pki):
    data = pkcs12.serialize_key_and_certificates(b"ui", pki["leaf_k"], pki["leaf"], [pki["inter"]],
                                                 serialization.BestAvailableEncryption(b"pfxpw"))
    _, _, info = webtls.from_pkcs12(data, "pfxpw")
    assert info["common_name"] == "ui.example.test" and len(info["chain"]) == 1
    with pytest.raises(webtls.CertError, match="wrong password"):
        webtls.from_pkcs12(data, "nope")


def test_self_signed():
    chain, kpem, info = webtls.generate_self_signed(["rcm.local", "10.1.2.3"], days=30)
    assert info["self_signed"] and info["names"] == ["rcm.local", "10.1.2.3"] and info["key"] == "EC secp256r1"
    assert 29 <= info["days_left"] <= 30
    for bad, msg in [([], "at least one"), (["has space"], "Invalid host"), (["ok"], "between")]:
        with pytest.raises(webtls.CertError, match=msg):
            webtls.generate_self_signed(bad, days=0 if bad == ["ok"] else 30)


# ---------------------------------------------------------------- API
def test_api_requires_admin(admin):
    from .conftest import CSRF, login, make_user
    from fastapi.testclient import TestClient
    from app.main import app
    make_user(admin, "op", role="operator")
    op = TestClient(app)
    op.headers.update(CSRF)
    login(op, "op", "Str0ng-Password!")
    assert op.get("/api/admin/certificate").status_code == 403
    assert op.post("/api/admin/certificate/self-signed", json={"names": ["x"]}).status_code == 403


def test_install_check_replace_remove(admin, pki):
    st = admin.get("/api/admin/certificate").json()
    assert st["installed"] is False and st["runtime"]["managed"] is False

    body = {"cert_pem": pem(pki["leaf"]) + pem(pki["inter"]), "key_pem": key_pem(pki["leaf_k"], "pw"), "passphrase": "pw"}
    r = admin.put("/api/admin/certificate", json={**body, "check_only": True})
    assert r.json()["valid"] and not admin.get("/api/admin/certificate").json()["installed"]

    r = admin.put("/api/admin/certificate", json=body)
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["installed"] and st["source"] == "PEM" and st["info"]["common_name"] == "ui.example.test"
    assert "PRIVATE KEY" not in r.text and "key_pem" not in st
    with SessionLocal() as db:  # stored encrypted
        raw = db.get(AppSetting, "web_tls").value
        assert "PRIVATE KEY" not in raw and "key_enc" in raw
        assert "PRIVATE KEY" in webtls.load(db)["key_pem"]

    r = admin.post("/api/admin/certificate/self-signed", json={"names": ["localhost"], "days": 10})
    assert r.json()["source"] == "Self-signed" and r.json()["info"]["self_signed"]

    assert admin.put("/api/admin/certificate", json={"cert_pem": "x", "key_pem": "y"}).status_code == 400
    assert admin.get("/api/admin/certificate").json()["source"] == "Self-signed"  # failed upload changes nothing

    st = admin.delete("/api/admin/certificate").json()
    assert st["installed"] is False
    actions = [a["action"] for a in admin.get("/api/audit").json()]
    assert actions[:3] == ["certificate_removed", "certificate_installed", "certificate_installed"]


def test_pkcs12_upload(admin, pki):
    data = pkcs12.serialize_key_and_certificates(b"ui", pki["leaf_k"], pki["leaf"], None,
                                                 serialization.BestAvailableEncryption(b"pfxpw"))
    r = admin.put("/api/admin/certificate", json={"pkcs12_b64": base64.b64encode(data).decode(), "passphrase": "pfxpw"})
    assert r.status_code == 200 and r.json()["source"] == "PKCS#12 upload"
    r = admin.put("/api/admin/certificate", json={"pkcs12_b64": "!!notbase64", "passphrase": "x"})
    assert r.status_code == 400


def test_apply_hook_receives_certificate_changes(admin):
    calls = []

    async def fake_apply(cert, key):
        calls.append((cert is not None, key is not None))
        webtls.runtime.https_running = cert is not None

    webtls.runtime.managed, webtls.runtime.apply_cb = True, fake_apply
    admin.post("/api/admin/certificate/self-signed", json={"names": ["localhost"]})
    assert admin.get("/api/admin/certificate").json()["runtime"]["https_running"] is True
    admin.delete("/api/admin/certificate")
    assert calls == [(True, True), (False, False)]


def test_failed_listener_start_rolls_back(admin):
    async def broken(cert, key):
        if cert:
            raise webtls.CertError("Could not start the HTTPS listener on port 8443")

    webtls.runtime.managed, webtls.runtime.apply_cb = True, broken
    r = admin.post("/api/admin/certificate/self-signed", json={"names": ["localhost"]})
    assert r.status_code == 400 and "8443" in r.json()["detail"]
    assert admin.get("/api/admin/certificate").json()["installed"] is False


def test_redirect_needs_https_and_running_listener(admin):
    assert admin.patch("/api/admin/certificate", json={"redirect_http": True}).status_code == 400  # none installed
    admin.post("/api/admin/certificate/self-signed", json={"names": ["localhost"]})
    r = admin.patch("/api/admin/certificate", json={"redirect_http": True})
    assert r.status_code == 400 and "HTTPS first" in r.json()["detail"]
    assert admin.patch("/api/admin/certificate", json={"redirect_http": False}).status_code == 200


def test_http_redirect_middleware(client):
    rt = webtls.runtime
    rt.https_running, rt.redirect_http, rt.https_public_port = True, True, 8443
    r = client.get("/some/page?x=1", follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == "https://testserver:8443/some/page?x=1"
    assert client.get("/healthz").status_code == 200
    assert client.post("/api/auth/login", json={"username": "a", "password": "b"}).status_code != 308  # only GET/HEAD
    rt.https_public_port = 443
    assert client.get("/", follow_redirects=False).headers["location"] == "https://testserver/"
    rt.https_running = False
    assert client.get("/", follow_redirects=False).status_code == 200


def test_session_cookie_secure_over_https():
    from fastapi.testclient import TestClient
    from app.main import app
    from .conftest import ADMIN_PW, CSRF
    c = TestClient(app, base_url="https://testserver")
    c.headers.update(CSRF)
    r = c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert "secure" in r.headers["set-cookie"].lower()
    r2 = TestClient(app).post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW}, headers=CSRF)
    assert "secure" not in r2.headers["set-cookie"].lower()


def test_context_swap_serves_new_key_type(pki):
    """Regression: a fresh context per certificate (EC -> RSA) instead of reloading one in place."""
    c1, k1, _ = webtls.generate_self_signed(["localhost"])
    c2, k2, _ = webtls.validate(pem(pki["leaf"]), key_pem(pki["leaf_k"]))
    a, b = webtls._context(c1, k1), webtls._context(c2, k2)
    assert a is not b
