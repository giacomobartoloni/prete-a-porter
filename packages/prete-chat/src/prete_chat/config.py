"""Environment access for the Chainlit service: persistence and auth switches.

Everything the chat core needs (LLM keys, A2A URLs, timeouts, quota limits) is
read by the core from the same environment. This module owns the settings that
belong to this service, plus the validation that makes a misconfigured
deployment fail at startup instead of at the first login.
"""

import os
from urllib.parse import urlsplit

DATABASE_URL_ENV = "DATABASE_URL"
AUTH_SECRET_ENV = "CHAINLIT_AUTH_SECRET"


class ConfigurationError(RuntimeError):
    """The service cannot run with this environment."""


def database_url() -> str | None:
    """PostgreSQL URL for Chainlit's SQLAlchemy data layer, or ``None``.

    Persistence is opt-in and explicit: a valid ``postgresql+asyncpg://`` URL
    enables it. An unset value or the legacy frontend's ``file:…`` URL keeps
    the standalone POC mode available. An explicitly empty value, any other
    unsupported URL, or a PostgreSQL URL missing connection credentials fails
    closed instead of silently starting without persistence or authentication.
    """
    configured = os.environ.get(DATABASE_URL_ENV)
    if configured is None:
        return None
    raw = configured.strip()
    if not raw:
        raise ConfigurationError(f"{DATABASE_URL_ENV} must be unset, a legacy file: URL, or a valid PostgreSQL URL.")
    if raw.startswith("file:"):
        return None

    try:
        url = urlsplit(raw)
        hostname = url.hostname
        # Accessing port validates its syntax and range; urlsplit is otherwise lazy.
        port = url.port
        if port == 0:
            raise ValueError("port zero is not a usable PostgreSQL port")
    except ValueError as exc:
        raise ConfigurationError(f"{DATABASE_URL_ENV} is not a valid PostgreSQL URL.") from exc

    if url.scheme != "postgresql+asyncpg":
        raise ConfigurationError(
            f"{DATABASE_URL_ENV} must use postgresql+asyncpg://, or be unset for the standalone POC."
        )
    if not url.username or not url.password or not hostname or url.path in {"", "/"} or url.fragment:
        raise ConfigurationError(
            f"{DATABASE_URL_ENV} must include a PostgreSQL username, password, host, and database name."
        )
    return raw


def persistence_enabled() -> bool:
    """True when a data layer (and therefore authentication) is configured."""
    return database_url() is not None


def auth_secret() -> str | None:
    """Session-signing secret with enough bytes for production use."""
    secret = (os.environ.get(AUTH_SECRET_ENV) or "").strip()
    if len(secret.encode("utf-8")) < 32:
        return None
    return secret


def google_oauth_enabled() -> bool:
    """Enable the Google button only for a complete provider credential pair."""
    return all(
        (os.getenv(key) or "").strip()
        for key in (
            "OAUTH_GOOGLE_CLIENT_ID",
            "OAUTH_GOOGLE_CLIENT_SECRET",
        )
    )


def google_allowed_emails() -> set[str]:
    """Return the explicit, normalized invitation list; an empty list denies all."""
    return {
        value.strip().lower() for value in os.getenv("PRETE_CHAT_GOOGLE_ALLOWED_EMAILS", "").split(",") if value.strip()
    }


def rate_limit_exempt_emails() -> set[str]:
    """Return the normalized emails exempt from this shell's message quota."""
    return {
        value.strip().lower()
        for value in os.getenv("PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS", "").split(",")
        if value.strip()
    }


def _is_explicit_email(email: str) -> bool:
    return (
        email.count("@") == 1
        and all(email.split("@"))
        and "*" not in email
        and not any(c.isspace() for c in email)
    )


def validate() -> None:
    """Fail loudly on a configuration that cannot work at runtime.

    Raises:
        ConfigurationError: the database URL is malformed, persistence is
            enabled but no session secret is present, optional Google login
            lacks its credential pair, persistence, invitations or callback
            origin, or the quota exemption list contains an invalid email.
    """
    if persistence_enabled() and auth_secret() is None:
        raise ConfigurationError(
            f"{AUTH_SECRET_ENV} is required when {DATABASE_URL_ENV} enables persistence and "
            "authentication, and must contain at least 32 bytes. Generate one with `openssl rand -hex 32`."
        )
    if any(not _is_explicit_email(email) for email in rate_limit_exempt_emails()):
        raise ConfigurationError("PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS must contain explicit email addresses.")
    credentials = [
        (os.getenv(key) or "").strip()
        for key in (
            "OAUTH_GOOGLE_CLIENT_ID",
            "OAUTH_GOOGLE_CLIENT_SECRET",
        )
    ]
    if not any(credentials):
        return
    if not all(credentials) or not persistence_enabled():
        raise ConfigurationError("Google OAuth requires both client credentials and PostgreSQL persistence.")
    allowed = google_allowed_emails()
    if not allowed or any(not _is_explicit_email(email) for email in allowed):
        raise ConfigurationError("PRETE_CHAT_GOOGLE_ALLOWED_EMAILS must contain explicit email addresses.")
    raw_url = os.getenv("CHAINLIT_URL") or ""
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in raw_url):
        raise ConfigurationError(
            "Google OAuth requires CHAINLIT_URL as a valid public HTTPS origin (HTTP allowed on localhost)."
        )
    try:
        url = urlsplit(raw_url)
        hostname = url.hostname
        # urlsplit validates a port only when this property is accessed.
        port = url.port
        if port == 0 or "?" in raw_url or "#" in raw_url:
            raise ValueError("port zero is not a usable callback port")
    except ValueError as exc:
        raise ConfigurationError(
            "Google OAuth requires CHAINLIT_URL as a valid public HTTPS origin (HTTP allowed on localhost)."
        ) from exc
    local = hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or url.path not in {"", "/"}
        or not (url.scheme == "https" or (local and url.scheme == "http"))
    ):
        raise ConfigurationError(
            "Google OAuth requires CHAINLIT_URL as a public HTTPS origin (HTTP allowed on localhost)."
        )
