"""Persistence and auth switches: explicit env gating, loud misconfiguration."""

import pytest

from prete_chat import config


class TestDatabaseUrl:
    def test_postgres_url_enables_persistence(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://chainlit:pw@prete-chat-db:5432/chainlit")
        assert config.persistence_enabled() is True
        assert config.database_url().startswith("postgresql+asyncpg://")

    def test_legacy_file_url_is_treated_as_disabled(self, monkeypatch):
        """The repository .env carries the retiring frontend's Prisma URL."""
        monkeypatch.setenv("DATABASE_URL", "file:./dev.db")
        assert config.database_url() is None
        assert config.persistence_enabled() is False

    def test_missing_url_disables_persistence(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        assert config.database_url() is None

    @pytest.mark.parametrize("database_url", ["", "   "])
    def test_explicit_empty_url_fails_instead_of_disabling_persistence(self, monkeypatch, database_url):
        monkeypatch.setenv("DATABASE_URL", database_url)
        with pytest.raises(config.ConfigurationError):
            config.database_url()

    @pytest.mark.parametrize(
        "database_url",
        [
            "postgres://chainlit:pw@db:5432/chainlit",
            "postgresql+asyncpg://chainlit@db:5432/chainlit",
            "postgresql+asyncpg://:pw@db:5432/chainlit",
            "postgresql+asyncpg://chainlit:pw@:5432/chainlit",
            "postgresql+asyncpg://chainlit:pw@db:5432/",
            "postgresql+asyncpg://chainlit:pw@db:invalid/chainlit",
            "postgresql+asyncpg://chainlit:pw@db:0/chainlit",
        ],
    )
    def test_malformed_postgres_url_fails_instead_of_disabling_persistence(self, monkeypatch, database_url):
        monkeypatch.setenv("DATABASE_URL", database_url)
        with pytest.raises(config.ConfigurationError):
            config.database_url()


class TestValidate:
    def test_persistence_without_auth_secret_fails_loudly(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://chainlit:pw@db:5432/chainlit")
        monkeypatch.delenv("CHAINLIT_AUTH_SECRET", raising=False)
        with pytest.raises(config.ConfigurationError):
            config.validate()

    def test_persistence_with_auth_secret_is_valid(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://chainlit:pw@db:5432/chainlit")
        monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "a" * 64)
        config.validate()

    @pytest.mark.parametrize("secret", ["secret", "change-this-secret", "a" * 31])
    def test_persistence_with_short_auth_secret_fails_loudly(self, monkeypatch, secret):
        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://chainlit:pw@db:5432/chainlit")
        monkeypatch.setenv("CHAINLIT_AUTH_SECRET", secret)
        with pytest.raises(config.ConfigurationError):
            config.validate()

    def test_poc_mode_needs_no_auth_secret(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("CHAINLIT_AUTH_SECRET", raising=False)
        config.validate()
