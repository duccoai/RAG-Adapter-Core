from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import app.domain.schema_factory as schema_factory
import app.schemas.answer as answer_module
from app.domain.profile import get_profile
from app.schemas.medical import MedicalResponseSchema


def _profile_for_schema(type_spec="str | None"):
    return SimpleNamespace(
        name="medical",
        messages=SimpleNamespace(disclaimer="Profile disclaimer"),
        answer_schema={
            "recommended_dosage": {
                "type": type_spec,
                "default": None,
                "description": "Recommended dosage",
            }
        },
    )


def test_answer_base_uses_profile_minimum_and_preserves_core_fields(monkeypatch):
    monkeypatch.setattr(
        answer_module,
        "get_profile",
        lambda: SimpleNamespace(
            messages=SimpleNamespace(min_answer_chars=4)
        ),
    )

    answer = answer_module.AnswerBase(answer="  fine ")

    assert answer.answer == "fine"
    assert answer.model_dump() == {
        "answer": "fine",
        "sources": [],
        "urgency_flag": False,
        "notices": [],
    }


def test_answer_base_rejects_answer_shorter_than_profile_minimum(monkeypatch):
    monkeypatch.setattr(
        answer_module,
        "get_profile",
        lambda: SimpleNamespace(
            messages=SimpleNamespace(min_answer_chars=5)
        ),
    )

    with pytest.raises(ValidationError, match="at least 5"):
        answer_module.AnswerBase(answer="fine")


@pytest.mark.parametrize("type_spec", ["str | None", "string | null"])
def test_build_answer_model_adds_profile_fields_and_disclaimer(type_spec):
    model = schema_factory.build_answer_model(_profile_for_schema(type_spec))

    answer = model(answer="A valid answer.", recommended_dosage=None)

    assert answer.notices == ["Profile disclaimer"]
    assert answer.model_dump() == {
        "answer": "A valid answer.",
        "sources": [],
        "urgency_flag": False,
        "notices": ["Profile disclaimer"],
        "recommended_dosage": None,
    }


def test_get_answer_model_caches_active_profile_model():
    first = schema_factory.get_answer_model()
    second = schema_factory.get_answer_model()

    assert first is second


def test_build_response_model_adds_profile_fields_and_uses_base_disclaimer():
    profile = _profile_for_schema()
    profile.answer_schema["disclaimer"] = {
        "type": "string",
        "default": "Profile disclaimer",
    }

    model = schema_factory.build_response_model(profile)
    response = model(reply="A valid answer.", recommended_dosage=None)

    assert response.disclaimer == ""
    assert set(response.model_dump()) == {
        "reply",
        "sources",
        "disclaimer",
        "urgency_flag",
        "is_mock",
        "recommended_dosage",
    }


def test_get_response_model_caches_active_profile_model():
    first = schema_factory.get_response_model()
    second = schema_factory.get_response_model()

    assert first is second


def test_response_extra_fields_returns_profile_fields_without_disclaimer():
    assert schema_factory.response_extra_fields() == ("recommended_dosage",)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (SimpleNamespace(disclaimer="Direct", notices=["Fallback"]), "Direct"),
        (SimpleNamespace(disclaimer="", notices=["Fallback"]), ""),
        (SimpleNamespace(disclaimer=None, notices=["Fallback"]), ""),
        (SimpleNamespace(notices=["First", "", "Second"]), "First\nSecond"),
    ],
)
def test_get_disclaimer_uses_notices_only_without_explicit_disclaimer(result, expected):
    assert schema_factory.get_disclaimer(result) == expected


def test_get_disclaimer_uses_profile_fallback_without_disclaimer_or_notices():
    assert schema_factory.get_disclaimer(SimpleNamespace()) == (
        get_profile().messages.disclaimer
    )


def test_medical_schema_alias_preserves_legacy_disclaimer_json():
    answer = MedicalResponseSchema(answer="A valid medical answer.")

    assert answer.disclaimer == get_profile().messages.disclaimer
    assert set(answer.model_dump()) == {
        "answer",
        "recommended_dosage",
        "sources",
        "disclaimer",
        "urgency_flag",
    }
