"""Web addresses, with certificates checked the way browsers on this PC do."""
from __future__ import annotations

import ssl
import sys
from urllib.request import Request, urlopen


def https_context() -> ssl.SSLContext:
    """A context that lets Windows check the server's certificate.

    Python reads the certificates out of the Windows store and checks by itself.
    It then takes an expired certificate that was left in the store over the
    valid one the server sends, and misses roots that Windows fetches only when
    they are needed. Windows' own check has neither problem.
    """
    if sys.platform == "win32":
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return ssl.create_default_context()


def open_url(request: Request, timeout: float):
    return urlopen(request, timeout=timeout, context=https_context())


def is_certificate_problem(error: BaseException) -> bool:
    """The server was reached, but its certificate was not accepted."""
    return isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError)


__all__ = ["https_context", "is_certificate_problem", "open_url"]
