import shutil
from pathlib import Path

import pytest

from app.core.config import settings
from app.domain import schema_factory
from app.domain.registry import (
    clear_profile_cache,
    domain_context,
    get_profile,
    list_domains,
)

DOMAIN_ROOT = Path(__file__).resolve().parents[1] / "config" / "domains"


@pytest.fixture
def configured_domain_root(tmp_path, monkeypatch):
    profile_root = tmp_path / "domains"
    profile_root.mkdir()
    shutil.copytree(DOMAIN_ROOT.parent / "defaults", tmp_path / "defaults")
    for name in ("default", "liturgy", "medical"):
        shutil.copytree(DOMAIN_ROOT / name, profile_root / name)
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(profile_root))
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "default")
    clear_profile_cache()
    schema_factory.clear_model_caches()
    yield profile_root
    clear_profile_cache()
    schema_factory.clear_model_caches()


def test_list_domains_returns_valid_profiles_and_skips_invalid(
    configured_domain_root,
    caplog,
):
    broken_profile = configured_domain_root / "broken"
    broken_profile.mkdir()
    (broken_profile / "profile.yaml").write_text("invalid: [", encoding="utf-8")

    assert list_domains() == ["default", "liturgy", "medical"]
    assert "Skipping invalid domain profile 'broken'" in caplog.text


def test_get_profile_uses_domain_context_and_explicit_name(
    configured_domain_root,
):
    assert get_profile().name == "default"
    assert get_profile("liturgy").name == "liturgy"

    with domain_context("medical") as medical_profile:
        assert medical_profile.name == "medical"
        assert get_profile().name == "medical"
        with domain_context("liturgy") as liturgy_profile:
            assert liturgy_profile.name == "liturgy"
            assert get_profile().name == "liturgy"
        assert get_profile().name == "medical"

    assert get_profile().name == "default"


def test_domain_context_resets_after_exception(configured_domain_root):
    with pytest.raises(RuntimeError, match="request failed"):
        with domain_context("medical"):
            raise RuntimeError("request failed")

    assert get_profile().name == "default"


def test_profile_specific_models_are_cached_by_domain(configured_domain_root):
    with domain_context("default"):
        default_model = schema_factory.get_answer_model()
    with domain_context("medical"):
        medical_model = schema_factory.get_answer_model()
        assert schema_factory.get_answer_model() is medical_model

    assert default_model is not medical_model
    assert "recommended_dosage" in medical_model.model_fields
