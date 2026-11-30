"""Explicit TLS configuration for the trusted A2A transport.

Use normal certificate and hostname verification, never an insecure bypass.
The base HTTP setup is for local development; production uses the TLS overlay.
"""

import os
import ssl

import httpx


def server_tls_options(agent_url: str) -> dict[str, str]:
    """Require a certificate/key pair exactly when advertising HTTPS."""
    scheme = httpx.URL(agent_url).scheme
    cert = os.getenv("A2A_TLS_CERT_FILE")
    key = os.getenv("A2A_TLS_KEY_FILE")
    if scheme == "https":
        if not cert or not key:
            raise ValueError("HTTPS A2A requires both certificate and key files")
        return {"ssl_certfile": cert, "ssl_keyfile": key}
    if scheme != "http" or cert or key:
        raise ValueError("A2A TLS files and advertised URL scheme do not match")
    return {}


def client_tls_context(agent_url: str) -> ssl.SSLContext | bool:
    """Load an explicit private trust root without relying on environment proxies."""
    ca_file = os.getenv("A2A_TLS_CA_FILE")
    if not ca_file:
        return True
    if httpx.URL(agent_url).scheme != "https":
        raise ValueError("Configured A2A TLS trust requires an HTTPS endpoint")
    return ssl.create_default_context(cafile=ca_file)
