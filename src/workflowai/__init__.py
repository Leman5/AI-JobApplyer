"""workflowAI — autonomous job application agent."""

__version__ = "0.1.0"


# ─── SSL bootstrap ────────────────────────────────────────────────────────
# Inject the OS-level certificate store (Windows cert store / macOS keychain /
# Linux ca-certificates) into Python's `ssl` module. Without this, httpx +
# certifi can't validate certs issued via a corporate MITM proxy that injects
# its own root CA, and every HTTPS call (Telegram, OpenAI, Gmail) fails with
# "SSL: CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain".
#
# Runs once per process at import time. Safe to call repeatedly. If truststore
# isn't installed (e.g. CI), we skip — bundled certifi is the fallback.
try:
    import truststore as _truststore
    _truststore.inject_into_ssl()
except ImportError:                                     # pragma: no cover
    pass
