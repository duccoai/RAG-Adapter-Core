from types import SimpleNamespace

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
