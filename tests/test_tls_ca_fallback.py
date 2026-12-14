"""Regression tests for packaged HTTPS CA bundle fallback (`platform_adapters/tls_ca.py`)."""
from __future__ import annotations

import ssl

import pytest

from collector import sender, usage_online_probes
from desktop_runtime import diagnostics
from platform_adapters import tls_ca


class _FakeContext:
    def __init__(self, x509_ca: int):
        self._x509_ca = x509_ca
        self.loaded_cafiles: list[str] = []

    def cert_store_stats(self) -> dict[str, int]:
        return {"x509": self._x509_ca, "crl": 0, "x509_ca": self._x509_ca}

    def load_verify_locations(self, *, cafile=None, capath=None, cadata=None):
        if cafile is not None:
            self.loaded_cafiles.append(cafile)


def test_create_https_client_context_falls_back_to_certifi_when_default_store_empty(monkeypatch, tmp_path):
    ca_file = tmp_path / "cacert.pem"
    ca_file.write_text("dummy", encoding="utf-8")
    fake_ctx = _FakeContext(x509_ca=0)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setattr(ssl, "create_default_context", lambda: fake_ctx)
    monkeypatch.setattr(tls_ca, "resolve_bundled_ca_file", lambda: str(ca_file))

    ctx = tls_ca.create_https_client_context()
    assert ctx is fake_ctx
    assert fake_ctx.loaded_cafiles == [str(ca_file)]


def test_create_https_client_context_preserves_nonempty_or_custom_env_store(monkeypatch, tmp_path):
    ca_file = tmp_path / "cacert.pem"
    ca_file.write_text("dummy", encoding="utf-8")
    monkeypatch.setattr(tls_ca, "resolve_bundled_ca_file", lambda: str(ca_file))

    # 1. Existing system CA store (>0 certs) is kept untouched.
    populated = _FakeContext(x509_ca=42)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setattr(ssl, "create_default_context", lambda: populated)
    assert tls_ca.create_https_client_context() is populated
    assert populated.loaded_cafiles == []

    # 2. Explicit user SSL_CERT_FILE is respected even when fake store reports 0.
    empty = _FakeContext(x509_ca=0)
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "custom-ca.pem"))
    monkeypatch.setattr(ssl, "create_default_context", lambda: empty)
    assert tls_ca.create_https_client_context() is empty
    assert empty.loaded_cafiles == []


def test_configure_frozen_ca_env_sets_env_only_when_frozen_and_missing_default_ca(monkeypatch, tmp_path):
    ca_file = tmp_path / "cacert.pem"
    ca_file.write_text("dummy", encoding="utf-8")
    monkeypatch.setattr(tls_ca, "resolve_bundled_ca_file", lambda: str(ca_file))
    monkeypatch.setattr(ssl, "create_default_context", lambda: _FakeContext(x509_ca=0))
    monkeypatch.setattr(
        ssl,
        "get_default_verify_paths",
        lambda: ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/nonexistent/cert.pem", "SSL_CERT_DIR", "/nonexistent/certs"),
    )

    # Non-frozen mode does not mutate env.
    dev_env: dict[str, str] = {}
    assert tls_ca.configure_frozen_ca_env(environ=dev_env, frozen=False) is None
    assert "SSL_CERT_FILE" not in dev_env

    # Frozen mode with missing default CA sets SSL_CERT_FILE to bundled certifi.
    frozen_env: dict[str, str] = {}
    assert tls_ca.configure_frozen_ca_env(environ=frozen_env, frozen=True) == str(ca_file)
    assert frozen_env["SSL_CERT_FILE"] == str(ca_file)

    # Existing SSL_CERT_FILE is preserved verbatim.
    custom_env = {"SSL_CERT_FILE": "/corp/ca.pem"}
    assert tls_ca.configure_frozen_ca_env(environ=custom_env, frozen=True) is None
    assert custom_env["SSL_CERT_FILE"] == "/corp/ca.pem"


def test_sender_and_online_probes_wire_create_https_client_context(monkeypatch):
    sentinel = _FakeContext(x509_ca=1)
    calls: list[str] = []

    def fake_ctx_factory():
        calls.append("ctx")
        return sentinel

    monkeypatch.setattr(sender, "create_https_client_context", fake_ctx_factory)
    monkeypatch.setattr(usage_online_probes, "create_https_client_context", fake_ctx_factory)
    monkeypatch.setattr(diagnostics, "create_https_client_context", fake_ctx_factory)

    captured: list[object] = []

    class FakeHTTPS:
        def __init__(self, host, port=None, *, timeout=None, context=None):
            captured.append((host, context))

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return type("Resp", (), {"status": 200, "read": lambda self, n=-1: b'{"ok":true}'})()

        def close(self):
            pass

    monkeypatch.setattr(sender.http.client, "HTTPSConnection", FakeHTTPS)
    post = sender.http_transport("https://relay.example.test/api/v1/events", bearer="amc_test")
    assert post({"events": []}) == 200
    assert captured[-1] == ("relay.example.test", sentinel)

    monkeypatch.setattr(usage_online_probes.http.client, "HTTPSConnection", FakeHTTPS)
    status, data = usage_online_probes.default_https_get_json("https://api.kimi.com/coding/v1/usages", {})
    assert (status, data) == (200, {"ok": True})
    assert captured[-1] == ("api.kimi.com", sentinel)
    assert len(calls) == 2
