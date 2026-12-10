from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import app.domain.schema_factory as schema_factory
import app.schemas.answer as answer_module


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
def test_build_answer_model_adds_profile_fields_and_core_notices(type_spec):
    model = schema_factory.build_answer_model(_profile_for_schema(type_spec))

    answer = model(answer="A valid answer.", recommended_dosage=None)

    assert answer.model_dump() == {
        "answer": "A valid answer.",
        "sources": [],
        "urgency_flag": False,
        "notices": [],
        "recommended_dosage": None,
    }
    assert "notices" in model.model_json_schema()["properties"]
    assert "disclaimer" not in model.model_fields


def test_build_answer_model_treats_disclaimer_as_regular_profile_field():
    profile = _profile_for_schema()
    profile.answer_schema["disclaimer"] = {"type": "string"}

    model = schema_factory.build_answer_model(profile)

    assert model.model_fields["disclaimer"].is_required()


def test_get_answer_model_caches_active_profile_model():
    first = schema_factory.get_answer_model()
    second = schema_factory.get_answer_model()

    assert first is second


def test_build_response_model_adds_all_profile_fields():
    profile = _profile_for_schema()
    profile.answer_schema["disclaimer"] = {
        "type": "string",
        "default": "Configured field",
    }

    model = schema_factory.build_response_model(profile)
    response = model(
        reply="A valid answer.",
        recommended_dosage=None,
        disclaimer="Configured field",
    )

    assert response.disclaimer == "Configured field"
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


def test_response_extra_fields_returns_profile_fields(monkeypatch):
    profile = _profile_for_schema()
    profile.answer_schema["disclaimer"] = {"type": "string"}
    monkeypatch.setattr(schema_factory, "get_profile", lambda: profile)

    assert schema_factory.response_extra_fields() == (
        "recommended_dosage",
        "disclaimer",
    )


def test_get_disclaimer_always_uses_profile(monkeypatch):
    monkeypatch.setattr(
        schema_factory,
        "get_profile",
        lambda: SimpleNamespace(
            messages=SimpleNamespace(disclaimer=" Profile disclaimer\n ")
        ),
    )

    assert schema_factory.get_disclaimer() == " Profile disclaimer\n "
