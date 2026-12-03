from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.domain import profile as profile_module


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
