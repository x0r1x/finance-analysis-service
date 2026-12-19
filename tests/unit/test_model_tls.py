"""Проверка TLS на локальном HTTPS-сервере с отдельным тестовым центром сертификации."""

import ssl
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from finance_analysis.adapters.ml import build_models, close_models
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from finance_analysis.settings import Settings


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "TLS_CERT_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.lower(), raising=False)


@pytest.fixture
def model_server(tmp_path):
    now = datetime.now(UTC)
    issuer = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test CA")])
    ca = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (
        x509.CertificateBuilder()
        .issuer_name(issuer)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
    )
    root = (
        builder.subject_name(issuer)
        .serial_number(1)
        .public_key(ca.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca.public_key()), critical=False
        )
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .sign(ca, hashes.SHA256())
    )
    leaf = (
        builder.subject_name(
            x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
        )
        .serial_number(2)
        .public_key(key.public_key())
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .sign(ca, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    bundle, cert = tmp_path / "ca.pem", tmp_path / "server.pem"
    bundle.write_bytes(root.public_bytes(pem))
    cert.write_bytes(
        key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        + leaf.public_bytes(pem)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                b'{"data":[{"embedding":[1]}],"results":[{"index":0,"relevance_score":1}],'
                b'"answers":{"q":{"choice":"a"}},"choices":[{"message":{"content":"ok"}}]}'
            )

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield f"https://localhost:{server.server_port}", str(bundle)
        finally:
            server.shutdown()
            thread.join()


async def test_custom_ca_for_all_models_only(monkeypatch, model_server):
    url, bundle = model_server
    monkeypatch.setenv("TLS_CERT_PATH", bundle)
    models = build_models(
        Settings(
            _env_file=None,
            EMBED_BASE_URL=url,
            EMBED_MODEL="e",
            RERANK_BASE_URL=url,
            RERANK_MODEL="r",
            CLM_BASE_URL=url,
            CLM_MODEL="c",
            LLM_BASE_URL=url,
            LLM_MODEL="l",
        )
    )
    try:
        deadline = Deadline.after_ms(5000)
        assert await models.embed.embed(["a"], deadline=deadline) == [[1]]
        assert await models.rerank.rerank("q", ["a"], deadline=deadline, top_n=1) == [
            (0, 1)
        ]
        answers = await models.clm.choose(
            "s", {"q": {"criteria": {"a": "", "b": ""}}}, deadline=deadline
        )
        assert answers["q"]["choice"] == "a"
        assert await models.llm.complete([], deadline=deadline) == "ok"
        async with httpx.AsyncClient() as unrelated:
            with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                await unrelated.post(url, json={})
    finally:
        await close_models(models)


async def test_default_trust_and_hostname_are_still_checked(monkeypatch, model_server):
    url, bundle = model_server

    async def call(base_url):
        models = build_models(
            Settings(_env_file=None, LLM_BASE_URL=base_url, LLM_MODEL="test")
        )
        try:
            return await models.llm.complete([], deadline=Deadline.after_ms(5000))
        finally:
            await close_models(models)

    with pytest.raises(ModelDegraded):
        await call(url)
    monkeypatch.setenv("SSL_CERT_FILE", bundle)
    assert await call(url) == "ok"
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setenv("TLS_CERT_PATH", bundle)
    assert await call(url) == "ok"
    with pytest.raises(ModelDegraded):
        await call(url.replace("localhost", "127.0.0.1"))


@pytest.mark.parametrize("exists", [True, False], ids=["malformed", "missing"])
def test_bad_ca_fails_before_sending_requests(tmp_path, monkeypatch, exists):
    path = tmp_path / "bundle.pem"
    if exists:
        path.write_bytes(b"not a certificate")
    monkeypatch.setenv("TLS_CERT_PATH", str(path))
    with pytest.raises(ValueError, match="TLS_CERT_PATH"):
        build_models(
            Settings(_env_file=None, LLM_BASE_URL="https://localhost", LLM_MODEL="test")
        )
