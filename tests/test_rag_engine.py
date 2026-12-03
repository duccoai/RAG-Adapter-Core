import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import httpx2
import pytest
from google.genai import errors

from app.core.exceptions import NonRetryableError, TransientServiceException
from app.domain.profile import get_profile
from app.domain.schema_factory import build_answer_model
from app.schemas.answer import AnswerBase
from app.schemas.medical import MedicalResponseSchema
from app.services import embedding, rag_engine


@pytest.mark.parametrize("parsed_kind", ["stale_model", "base_model", "dict"])
def test_call_gemini_validates_parsed_from_another_schema(parsed_kind):
    answer_model = build_answer_model(get_profile())
    parsed_data = {
        "answer": "Nên nghỉ ngơi và uống đủ nước, hỏi ý kiến bác sĩ nếu triệu chứng kéo dài."
    }
    if parsed_kind == "stale_model":
        parsed = MedicalResponseSchema(**parsed_data)
    elif parsed_kind == "base_model":
        parsed = AnswerBase(**parsed_data)
    else:
        parsed = parsed_data

    response = MagicMock(parsed=parsed, text=None)
    mock_generate = AsyncMock(return_value=response)
    with (
        patch.object(rag_engine, "get_answer_model", return_value=answer_model),
        patch.object(rag_engine.client.aio.models, "generate_content", mock_generate),
    ):
        result = asyncio.run(rag_engine._call_gemini("gemini-3.8-flash", "context"))

    assert isinstance(result, answer_model)
    assert result.answer == parsed_data["answer"]


def _api_error(code: int) -> errors.APIError:
    return errors.APIError(
        code,
        {"error": {"code": code, "message": "mock error", "status": "UNAVAILABLE"}},
    )


def _ok_response() -> MagicMock:
    response = MagicMock()
    response.parsed = MedicalResponseSchema(
        answer="Nên nghỉ ngơi và uống đủ nước, hỏi ý kiến bác sĩ nếu triệu chứng kéo dài.",
        recommended_dosage=None,
        sources=["tài liệu test"],
        urgency_flag=False,
    )
    return response


@pytest.fixture
def instant_retry_sleep(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(rag_engine.asyncio, "sleep", sleep)
    return sleep


@pytest.mark.parametrize("code", [503, 504])
def test_falls_back_to_next_model_on_overload(code, instant_retry_sleep):
    mock_generate = AsyncMock(
        side_effect=[_api_error(code), _api_error(code), _ok_response()]
    )
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.generate_medical_answer("đau đầu", ["ctx"]))

    assert result.answer.startswith("Nên nghỉ ngơi")
    models_called = [c.kwargs["model"] for c in mock_generate.call_args_list]
    assert models_called == [
        rag_engine.LLM_MODELS[0],
        rag_engine.LLM_MODELS[0],
        rag_engine.LLM_MODELS[1],
    ]


def test_raises_when_all_models_overloaded(instant_retry_sleep):
    mock_generate = AsyncMock(
        side_effect=[_api_error(503)] * (len(rag_engine.LLM_MODELS) * 2)
    )
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        with pytest.raises(TransientServiceException):
            asyncio.run(rag_engine.generate_medical_answer("đau đầu", ["ctx"]))

    assert mock_generate.call_count == len(rag_engine.LLM_MODELS) * 2


@pytest.mark.parametrize("code", [400, 401, 403])
def test_raises_non_retryable_error_for_permanent_api_errors(code):
    mock_generate = AsyncMock(side_effect=[_api_error(code), _ok_response()])
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        with pytest.raises(NonRetryableError):
            asyncio.run(rag_engine.generate_medical_answer("đau đầu", ["ctx"]))

    assert mock_generate.call_count == 1


def test_rate_limit_falls_back_without_retrying_same_model():
    mock_generate = AsyncMock(side_effect=[_api_error(429), _ok_response()])
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.generate_medical_answer("đau đầu", ["ctx"]))

    assert result.answer.startswith("Nên nghỉ ngơi")
    models_called = [c.kwargs["model"] for c in mock_generate.call_args_list]
    assert models_called == [rag_engine.LLM_MODELS[0], rag_engine.LLM_MODELS[1]]


def test_invalid_response_schema_raises_non_retryable_error():
    response = MagicMock(parsed=None, text="{}")
    mock_generate = AsyncMock(return_value=response)
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        with pytest.raises(NonRetryableError):
            asyncio.run(rag_engine.generate_medical_answer("đau đầu", ["ctx"]))

    assert mock_generate.call_count == 1


@pytest.mark.parametrize(
    "transport_error",
    [httpx.ConnectTimeout, httpx2.ConnectTimeout],
)
def test_falls_back_to_next_model_on_transport_error(
    transport_error,
    instant_retry_sleep,
):
    mock_generate = AsyncMock(
        side_effect=[
            transport_error("connection timed out"),
            transport_error("connection timed out"),
            _ok_response(),
        ]
    )
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.generate_medical_answer("đau đầu", ["ctx"]))

    assert result.answer.startswith("Nên nghỉ ngơi")
    models_called = [c.kwargs["model"] for c in mock_generate.call_args_list]
    assert models_called == [
        rag_engine.LLM_MODELS[0],
        rag_engine.LLM_MODELS[0],
        rag_engine.LLM_MODELS[1],
    ]


def test_raises_retryable_error_when_all_models_time_out(instant_retry_sleep):
    mock_generate = AsyncMock(
        side_effect=[httpx2.ConnectTimeout("connection timed out")]
        * (len(rag_engine.LLM_MODELS) * 2)
    )
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        with pytest.raises(TransientServiceException):
            asyncio.run(rag_engine.generate_medical_answer("đau đầu", ["ctx"]))

    assert mock_generate.call_count == len(rag_engine.LLM_MODELS) * 2


def test_gemini_config_uses_low_thinking_level():
    mock_generate = AsyncMock(return_value=_ok_response())
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        asyncio.run(rag_engine._call_gemini("gemini-3.8-flash", "context"))

    config = mock_generate.call_args.kwargs["config"]
    assert config.thinking_config.thinking_level.value == "LOW"
    assert config.thinking_config.thinking_budget is None
    assert config.temperature is None


def test_generate_client_disables_sdk_retries_for_fallback_control():
    http_options = rag_engine.client._api_client._http_options

    assert http_options.timeout == rag_engine.LLM_TIMEOUT_MS
    assert http_options.retry_options.attempts == 1


def test_embedding_recognizes_httpx2_transport_error_as_transient():
    assert embedding._is_transient_error(
        httpx2.ConnectTimeout("connection timed out")
    )


def test_embedding_client_timeout_matches_longest_request_deadline(monkeypatch):
    mock_client = MagicMock()
    monkeypatch.setattr(embedding, "_client", None)
    with patch.object(embedding.genai, "Client", return_value=mock_client) as factory:
        embedding.get_genai_client()

    http_options = factory.call_args.kwargs["http_options"]
    timeout = http_options.timeout
    expected_timeout = int(
        max(
            embedding.settings.EMBEDDING_QUERY_TIMEOUT,
            embedding.settings.EMBEDDING_BATCH_TIMEOUT,
        )
        * 1000
    )
    assert timeout == expected_timeout
    assert http_options.retry_options.attempts == 1
