from typing import Any

import pytest
from pydantic import ValidationError

from citeproof.core.settings import Settings
from tests.pilot import PILOT_REQUIRED

_PLACEHOLDER = "CHANGE_ME_x"


def pilot_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {**PILOT_REQUIRED, **overrides}
    return Settings(_env_file=None, env="pilot", **values)


def test_pilot_rejects_placeholder_secret() -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_ANTHROPIC_API_KEY"):
        pilot_settings(anthropic_api_key=_PLACEHOLDER)


def test_pilot_rejects_placeholder_in_urls_and_lists_all_names() -> None:
    with pytest.raises(ValidationError) as exc:
        pilot_settings(
            database_url="postgresql+psycopg://u:CHANGE_ME_db_password@db/x",
            eval_database_url="postgresql+psycopg://u:CHANGE_ME_db_password@db/y",
            openai_api_key=_PLACEHOLDER,
        )
    text = str(exc.value)
    for name in (
        "CITEPROOF_DATABASE_URL",
        "CITEPROOF_EVAL_DATABASE_URL",
        "CITEPROOF_OPENAI_API_KEY",
    ):
        assert name in text
    assert "CHANGE_ME_db_password" not in text


def test_pilot_without_placeholders_ok() -> None:
    pilot_settings(anthropic_api_key="sk-real")


@pytest.mark.parametrize("env", ["local", "test"])
def test_non_pilot_not_checked(env: str) -> None:
    settings = Settings(_env_file=None, env=env, anthropic_api_key=_PLACEHOLDER)  # type: ignore[arg-type]
    assert settings.env == env


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_pilot_requires_llm_provider_name(blank: str | None) -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_LLM_PROVIDER_NAME"):
        pilot_settings(llm_provider_name=blank)


def test_pilot_requires_llm_provider_policy_url() -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_LLM_PROVIDER_POLICY_URL"):
        pilot_settings(llm_provider_policy_url=None)


def test_pilot_requires_domain() -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_DOMAIN"):
        pilot_settings(domain=None)


def test_pilot_requires_postgres_password() -> None:
    with pytest.raises(ValidationError) as exc:
        pilot_settings(postgres_password=None)
    text = str(exc.value)
    assert "POSTGRES_PASSWORD" in text
    assert "CITEPROOF_POSTGRES_PASSWORD" not in text


def test_pilot_rejects_placeholder_domain() -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_DOMAIN"):
        pilot_settings(domain="CHANGE_ME_domain.example.org")


def test_pilot_rejects_placeholder_postgres_password_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "CHANGE_ME_db_password")
    values = {k: v for k, v in PILOT_REQUIRED.items() if k != "postgres_password"}
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, env="pilot", **values)
    text = str(exc.value)
    assert "POSTGRES_PASSWORD" in text
    assert "CITEPROOF_POSTGRES_PASSWORD" not in text
    assert "CHANGE_ME_db_password" not in text


def test_postgres_password_read_from_unprefixed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "real-password")
    settings = Settings(_env_file=None)
    assert settings.postgres_password is not None
    assert settings.postgres_password.get_secret_value() == "real-password"


def test_domain_read_from_prefixed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITEPROOF_DOMAIN", "citeproof.example.org")
    assert Settings(_env_file=None).domain == "citeproof.example.org"


def test_pilot_lists_every_missing_name_at_once() -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, env="pilot")
    text = str(exc.value)
    for name in (
        "CITEPROOF_LLM_PROVIDER_NAME",
        "CITEPROOF_LLM_PROVIDER_POLICY_URL",
        "CITEPROOF_DOMAIN",
        "POSTGRES_PASSWORD",
    ):
        assert name in text


def test_pilot_valid_config_passes() -> None:
    settings = pilot_settings()
    assert settings.env == "pilot"


def test_local_env_needs_none_of_these() -> None:
    settings = Settings(_env_file=None, env="local")
    assert settings.domain is None
    assert settings.postgres_password is None
