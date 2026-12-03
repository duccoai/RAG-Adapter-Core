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


def test_get_answer_model_caches_active_profile_model(monkeypatch):
    profile = _profile_for_schema()
    schema_factory.get_answer_model.cache_clear()
    monkeypatch.setattr(schema_factory, "get_profile", lambda: profile)

    try:
        first = schema_factory.get_answer_model()
        second = schema_factory.get_answer_model()
    finally:
        schema_factory.get_answer_model.cache_clear()

    assert first is second
