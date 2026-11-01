"""Elasticsearch client construction for the app (runtime) and setup (maintainer) identities."""

from __future__ import annotations

from elasticsearch import Elasticsearch

from elastic_handover.config import ConfigError, Identity, Settings, get_settings


def es_client(identity: Identity = "app", settings: Settings | None = None) -> Elasticsearch:
    settings = settings or get_settings()
    return Elasticsearch(**settings.es_connection(identity), request_timeout=30, retry_on_timeout=True, max_retries=2)  # type: ignore[arg-type]


def superuser_client(settings: Settings | None = None) -> Elasticsearch:
    """Local profile only: used once by bootstrap-local to create least-privilege API keys."""
    settings = settings or get_settings()
    if settings.profile != "local":
        raise ConfigError("superuser access is only used for the local demonstration profile")
    if settings.elastic_password is None:
        raise ConfigError("ELASTIC_PASSWORD missing; run `make init-local`")
    return Elasticsearch(
        settings.local_es_url,
        basic_auth=("elastic", settings.elastic_password.get_secret_value()),
        request_timeout=30,
    )
