"""Web addresses are checked like in a browser, also with an old certificate on the PC."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import logging
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import threading
from urllib.error import URLError
import urllib.request

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import pytest

from app.services import update_service as update_service_module
from app.services.update_service import UpdateService
from app.utils import https_utils

ROOT, INTERMEDIATE = "NetOps Suite Test Root", "NetOps Suite Test Intermediate"


def _certificate(subject, key, issuer, issuer_key, first_day, last_day, *, authority):
    now = datetime.now(timezone.utc)

    def name(text):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])

    builder = (
        x509.CertificateBuilder()
        .subject_name(name(subject)).issuer_name(name(issuer))
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now + timedelta(days=first_day)).not_valid_after(now + timedelta(days=last_day))
        .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
    )
    if not authority:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


def _pem(certificate) -> str:
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def server(tmp_path):
    """A server with a valid chain; ``expired`` is an old copy of its intermediate."""
    root_key, middle_key, leaf_key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
    root = _certificate(ROOT, root_key, ROOT, root_key, -900, 900, authority=True)
    middle = _certificate(INTERMEDIATE, middle_key, ROOT, root_key, -10, 300, authority=True)
    expired = _certificate(INTERMEDIATE, middle_key, ROOT, root_key, -900, -2, authority=True)
    leaf = _certificate("localhost", leaf_key, INTERMEDIATE, middle_key, -1, 30, authority=False)
    chain = tmp_path / "chain.pem"
    chain.write_text(_pem(leaf) + _pem(middle) + leaf_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode(), encoding="ascii")

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    listener = HTTPServer(("127.0.0.1", 0), Answer)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain)
    listener.socket = context.wrap_socket(listener.socket, server_side=True)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    yield f"https://localhost:{listener.server_port}/", root, expired
    listener.shutdown()
    listener.server_close()


def _read(url, context) -> bytes:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )
    with opener.open(url, timeout=20) as response:
        return response.read()


def test_python_itself_stumbles_over_an_expired_leftover(server):
    """The failure of the installed 1.7.0: the server is fine, the PC's store is not."""
    url, root, expired = server
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=_pem(root))
    assert _read(url, context) == b"ok"
    context.load_verify_locations(cadata=_pem(expired))
    with pytest.raises(URLError, match="certificate has expired") as failure:
        _read(url, context)
    assert https_utils.is_certificate_problem(failure.value)


def test_an_unknown_server_is_still_refused(server):
    url, _root, _expired = server
    context = https_utils.https_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    with pytest.raises(URLError) as failure:
        _read(url, context)
    assert https_utils.is_certificate_problem(failure.value)


@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true",
    reason="adds test certificates to Windows, so only on the build machine",
)
def test_windows_accepts_the_server_despite_the_expired_leftover(server, tmp_path):
    url, root, expired = server
    # Computer store: no question on the screen. The build machine is thrown away afterwards.
    stores = [("Root", root, ROOT), ("CA", expired, INTERMEDIATE)]
    try:
        for store, certificate, _name in stores:
            file = tmp_path / f"{store}.cer"
            file.write_bytes(certificate.public_bytes(serialization.Encoding.DER))
            subprocess.run(["certutil", "-f", "-addstore", store, str(file)], check=True, capture_output=True)
        with pytest.raises(URLError, match="certificate has expired"):
            _read(url, ssl.create_default_context())
        assert _read(url, https_utils.https_context()) == b"ok"
    finally:
        for store, _certificate_, name in stores:
            subprocess.run(["certutil", "-delstore", store, name], check=False, capture_output=True)


def test_windows_is_asked_on_windows(monkeypatch):
    pytest.importorskip("truststore")
    monkeypatch.setattr(https_utils.sys, "platform", "win32")
    context = https_utils.https_context()
    assert type(context).__module__.startswith("truststore")
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_every_web_address_goes_through_the_same_check():
    direct = re.compile(r"\burlopen\(|\bcreate_default_context\(")
    root = Path(__file__).parents[1]
    files = [path for folder in ("app", "netops_suite") for path in (root / folder).rglob("*.py")]
    found = [path.name for path in files if direct.search(path.read_text(encoding="utf-8"))]
    assert found == ["https_utils.py"]


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        (ssl.SSLCertVerificationError("certificate has expired"), "날짜와 시간"),
        (OSError("no route"), "인터넷 연결"),
    ],
)
def test_a_failed_update_check_says_where_to_get_the_new_version(monkeypatch, reason, words):
    def fail(_request, timeout):
        raise URLError(reason)

    monkeypatch.setattr(update_service_module, "open_url", fail)
    with pytest.raises(ValueError) as failure:
        UpdateService(logging.getLogger("test")).check_for_updates("1.0.0", {})
    assert words in str(failure.value)
    assert "github.com/nowthatscomedy/netops-suite/releases/latest" in str(failure.value)


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="asks GitHub itself")
def test_the_real_release_list_can_be_read():
    request = urllib.request.Request(
        "https://api.github.com/repos/nowthatscomedy/netops-suite",
        headers={"User-Agent": "NetOpsSuite-Test"},
    )
    try:
        with https_utils.open_url(request, timeout=20) as response:
            assert json.loads(response.read())["name"] == "netops-suite"
    except URLError as exc:
        assert not https_utils.is_certificate_problem(exc), exc  # 403 when asked too often
