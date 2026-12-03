from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import app.schemas.answer as answer_module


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
