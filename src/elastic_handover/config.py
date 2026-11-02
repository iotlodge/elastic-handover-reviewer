"""Runtime configuration. Secrets are read from the environment / .env files, never from code.

Two profiles share all business logic and fixtures (PROJECT.md §16):
- local: docker compose stack; API keys created by `ehr bootstrap-local` into .env.local.
- cloud: Elastic Cloud deployment; endpoint/Cloud ID and API keys supplied in .env.
"""

from __future__ import annotations

import base64
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]

Identity = Literal["app", "setup"]


class ConfigError(RuntimeError):
    pass


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT / ".env", ROOT / ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    profile: Literal["local", "cloud"] = Field("local", validation_alias="EHR_PROFILE")

    # local profile
    local_es_url: str = Field("http://localhost:9200", validation_alias="EHR_LOCAL_ES_URL")
    local_es_api_key: SecretStr | None = Field(None, validation_alias="EHR_LOCAL_ES_API_KEY")
    local_es_setup_api_key: SecretStr | None = Field(None, validation_alias="EHR_LOCAL_ES_SETUP_API_KEY")
    elastic_password: SecretStr | None = Field(None, validation_alias="ELASTIC_PASSWORD")

    # cloud profile
    es_url: str | None = Field(None, validation_alias="EHR_ES_URL")
    es_cloud_id: str | None = Field(None, validation_alias="EHR_ES_CLOUD_ID")
    es_api_key: SecretStr | None = Field(None, validation_alias="EHR_ES_API_KEY")
    es_setup_api_key: SecretStr | None = Field(None, validation_alias="EHR_ES_SETUP_API_KEY")
    # Elastic-native variant (Phase 6): Kibana API key with the ehr_native role; URL derived from the Cloud ID if unset
    kibana_api_key: SecretStr | None = Field(None, validation_alias="EHR_KIBANA_API_KEY")
    cloud_kibana_url: str | None = Field(None, validation_alias="EHR_CLOUD_KIBANA_URL")

    # model providers (used from Phase 2)
    anthropic_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("ANTHROPIC_API_KEY", "EHR_ANTHROPIC_API_KEY")
    )
    openai_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("OPENAI_API_KEY", "EHR_OPENAI_API_KEY")
    )

    clock: datetime = Field(datetime.fromisoformat("2026-06-30T12:00:00+00:00"), validation_alias="EHR_CLOCK")
    fixtures_dir: Path = Field(ROOT / "fixtures" / "synthetic", validation_alias="EHR_FIXTURES_DIR")
    data_dir: Path = Field(ROOT / "data", validation_alias="EHR_DATA_DIR")
    # Signs local demonstration session cookies/tokens. If unset, a random per-process secret is used.
    session_secret: SecretStr | None = Field(None, validation_alias="EHR_SESSION_SECRET")

    # Assessor model; one of the specs in elastic_handover.llm.MODELS
    assessor_model: str = Field("claude-haiku-5-5", validation_alias="EHR_ASSESSOR_MODEL")
    # Critic runs on a different provider than the assessor (D5)
    critic_model: str = Field("gpt-5.4-nano", validation_alias="EHR_CRITIC_MODEL")
    # Critic models a person may choose per run (UI, API, CLI, change request); same list locally and on Elastic Cloud
    critic_models_allowed: list[str] = Field(
        ["gpt-5.4-nano", "gpt-5.4-mini"], validation_alias="EHR_CRITIC_MODELS_ALLOWED"
    )
    # flag: critic-only concerns mark a claim disputed for the reviewer; remove: drop it (D30)
    critic_policy: Literal["flag", "remove"] = Field("flag", validation_alias="EHR_CRITIC_POLICY")
    # Elastic-native variant: Elastic-hosted models (llm.MODELS keys), different providers (D5, D33)
    native_assessor_model: str = Field("claude-sonnet-5@elastic", validation_alias="EHR_NATIVE_ASSESSOR_MODEL")
    native_critic_model: str = Field("glm-5.3@elastic", validation_alias="EHR_NATIVE_CRITIC_MODEL")
    export_dir_name: str = "exports"

    @property
    def checkpoint_path(self) -> Path:
        return self.data_dir / "checkpoints.sqlite"

    def es_connection(self, identity: Identity) -> dict[str, object]:
        """Keyword arguments for `Elasticsearch(...)` for the requested identity."""
        if self.profile == "local":
            key = self.local_es_api_key if identity == "app" else self.local_es_setup_api_key
            if key is None:
                raise ConfigError(f"no local {identity} API key; run `make bootstrap` after `make up`")
            return {"hosts": [self.local_es_url], "api_key": key.get_secret_value()}
        key = self.es_api_key if identity == "app" else self.es_setup_api_key
        if key is None:
            raise ConfigError(f"cloud profile: EHR_ES_{'' if identity == 'app' else 'SETUP_'}API_KEY not set")
        if self.es_cloud_id:
            return {"cloud_id": self.es_cloud_id, "api_key": key.get_secret_value()}
        if not self.es_url or not self.es_url.startswith("https://"):
            raise ConfigError("cloud profile needs EHR_ES_CLOUD_ID or an https:// EHR_ES_URL")
        return {"hosts": [self.es_url], "api_key": key.get_secret_value()}

    def kibana_connection(self) -> tuple[str, str]:
        """(base URL, API key) for the Elastic-native variant. Cloud profile only."""
        if self.profile != "cloud":
            raise ConfigError("the Elastic-native variant runs against Elastic Cloud; set EHR_PROFILE=cloud")
        if self.kibana_api_key is None:
            raise ConfigError("EHR_KIBANA_API_KEY not set (create it from schemas/elasticsearch/native-role.json)")
        url = self.cloud_kibana_url
        if not url and self.es_cloud_id:
            # Cloud ID = "<name>:" + base64("<host>[:port]$<es uuid>$<kibana uuid>")
            host, _es, kb = [*base64.b64decode(self.es_cloud_id.split(":", 1)[1]).decode().split("$"), "", ""][:3]
            if kb:
                url = f"https://{kb}.{host.split(':')[0]}"
        if not url or not url.startswith("https://"):
            raise ConfigError("cannot derive the Kibana URL; set EHR_CLOUD_KIBANA_URL")
        return url.rstrip("/"), self.kibana_api_key.get_secret_value()


@lru_cache
def get_settings() -> Settings:
    return Settings()


def check_critic(settings: Settings, critic_key: str | None, assessor_key: str | None = None) -> str:
    """Server-side guard for a human-chosen critic: allow-listed, and independent of the assessor (D5)."""
    from elastic_handover.llm import get_spec

    critic_key = critic_key or settings.critic_model
    if critic_key not in settings.critic_models_allowed:
        raise ConfigError(f"critic {critic_key!r} is not allowed; choose one of {settings.critic_models_allowed}")
    if get_spec(critic_key).provider == get_spec(assessor_key or settings.assessor_model).provider:
        raise ConfigError("the critic must use a different provider than the assessor")
    return critic_key
