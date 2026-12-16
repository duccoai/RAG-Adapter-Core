from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.config import Settings, validate_sql_identifier
from app.domain import profile as profile_module


def test_vector_table_name_defaults_to_profile(monkeypatch):
    monkeypatch.delenv("VECTOR_TABLE_NAME", raising=False)
    monkeypatch.setattr(
        profile_module,
        "get_profile",
        lambda: SimpleNamespace(vector_table="medical_documents"),
    )

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.VECTOR_TABLE_NAME is None
    assert settings.vector_table_name == "medical_documents"


def test_database_and_domain_profile_defaults(monkeypatch):
    monkeypatch.delenv("POSTGRES_DB", raising=False)
    monkeypatch.delenv("DOMAIN_PROFILE", raising=False)

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.POSTGRES_DB == "rag_db"
    assert settings.DOMAIN_PROFILE == "default"


def test_vector_table_name_environment_override(monkeypatch):
    monkeypatch.setenv("VECTOR_TABLE_NAME", "custom_documents")

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.vector_table_name == "custom_documents"


@pytest.mark.parametrize(
    "name",
    ["medical_documents", "_documents2", "a" * 63],
)
def test_validate_sql_identifier_accepts_valid_identifiers(name):
    assert validate_sql_identifier(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        "Medical_Docs",
        "123_table",
        "documents; DROP TABLE users--",
        "a" * 64,
    ],
)
def test_validate_sql_identifier_rejects_invalid_identifiers(name):
    with pytest.raises(ValueError, match="Invalid SQL identifier"):
        validate_sql_identifier(name)


def test_settings_reject_invalid_vector_table_name(monkeypatch):
    monkeypatch.setenv("VECTOR_TABLE_NAME", "documents; DROP TABLE users")

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            GEMINI_API_KEY="test",
            POSTGRES_PASSWORD="test",
        )


def test_project_name_defaults_to_profile_display_name(monkeypatch):
    monkeypatch.delenv("PROJECT_NAME", raising=False)
    monkeypatch.setattr(
        profile_module,
        "get_profile",
        lambda: SimpleNamespace(display_name="Profile Display Name"),
    )

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.PROJECT_NAME == "Profile Display Name"


def test_project_name_environment_override_is_preserved(monkeypatch):
    monkeypatch.setenv("PROJECT_NAME", "Environment Override")

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.PROJECT_NAME == "Environment Override"


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [
        (" model-a, model-b ,  model-c ", ["model-a", "model-b", "model-c"]),
        ('[" model-a ", "model-b"]', ["model-a", "model-b"]),
    ],
)
def test_llm_models_parse_environment_formats(monkeypatch, env_value, expected):
    monkeypatch.setenv("LLM_MODELS", env_value)

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.LLM_MODELS == expected


def test_llm_models_default(monkeypatch):
    monkeypatch.delenv("LLM_MODELS", raising=False)

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.LLM_MODELS == [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
    ]


def test_query_rewrite_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("QUERY_REWRITE_ENABLED", raising=False)

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.QUERY_REWRITE_ENABLED is False


def test_query_rewrite_and_context_settings_have_expected_defaults(monkeypatch):
    for name in (
        "QUERY_REWRITE_TIMEOUT_S",
        "QUERY_REWRITE_MODEL",
        "CONTEXT_WINDOW_MINUTES",
        "CONTEXT_MAX_TURNS",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.QUERY_REWRITE_TIMEOUT_S == 6.0
    assert settings.QUERY_REWRITE_MODEL == ""
    assert settings.CONTEXT_WINDOW_MINUTES == 30
    assert settings.CONTEXT_MAX_TURNS == 10


def test_query_rewrite_and_context_settings_accept_environment_overrides(monkeypatch):
    monkeypatch.setenv("QUERY_REWRITE_TIMEOUT_S", "2.5")
    monkeypatch.setenv("QUERY_REWRITE_MODEL", "rewrite-model")
    monkeypatch.setenv("CONTEXT_WINDOW_MINUTES", "45")
    monkeypatch.setenv("CONTEXT_MAX_TURNS", "7")

    settings = Settings(
        _env_file=None,
        GEMINI_API_KEY="test",
        POSTGRES_PASSWORD="test",
    )

    assert settings.QUERY_REWRITE_TIMEOUT_S == 2.5
    assert settings.QUERY_REWRITE_MODEL == "rewrite-model"
    assert settings.CONTEXT_WINDOW_MINUTES == 45
    assert settings.CONTEXT_MAX_TURNS == 7
