"""Verified HTTPS client SSLContext with safe certifi CA fallback for frozen apps."""
from __future__ import annotations

import os
from pathlib import Path
import ssl
import sys


def resolve_bundled_ca_file() -> str | None:
    """Return an existing certifi CA bundle path when available, else None."""
    try:
        import certifi
    except ImportError:
        return None
    try:
        ca_path = certifi.where()
    except Exception:
        return None
    return ca_path if isinstance(ca_path, str) and ca_path and Path(ca_path).is_file() else None


def _default_ca_present(ctx: ssl.SSLContext) -> bool:
    if ctx.cert_store_stats().get("x509_ca", 0) > 0:
        return True
    paths = ssl.get_default_verify_paths()
    return bool(paths.cafile and Path(paths.cafile).is_file())


def configure_frozen_ca_env(*, environ: dict[str, str] | None = None, frozen: bool | None = None) -> str | None:
    """Set SSL_CERT_FILE in frozen builds when no CA env var is set and default OpenSSL paths lack a CA bundle."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    env = os.environ if environ is None else environ
    if not is_frozen or env.get("SSL_CERT_FILE") or env.get("SSL_CERT_DIR"):
        return None
    if _default_ca_present(ssl.create_default_context()):
        return None
    ca_file = resolve_bundled_ca_file()
    if ca_file:
        env["SSL_CERT_FILE"] = ca_file
        return ca_file
    return None


def create_https_client_context() -> ssl.SSLContext:
    """Build a verified TLS client context, falling back to certifi if the default CA store is empty."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) > 0:
        return ctx
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return ctx
    ca_file = resolve_bundled_ca_file()
    if ca_file:
        ctx.load_verify_locations(cafile=ca_file)
    return ctx
