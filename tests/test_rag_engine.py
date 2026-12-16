import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import httpx2
import pytest
from google.genai import errors

from app.core.exceptions import NonRetryableError, TransientServiceException
from app.domain.profile import get_profile
from app.domain.schema_factory import build_answer_model, get_answer_model
from app.schemas.answer import AnswerBase
from app.services import embedding, rag_engine


@pytest.mark.parametrize("parsed_kind", ["stale_model", "base_model", "dict"])
def test_call_gemini_validates_parsed_from_another_schema(parsed_kind):
    answer_model = build_answer_model(get_profile())
    parsed_data = {
        "answer": "Nên nghỉ ngơi và uống đủ nước, hỏi ý kiến bác sĩ nếu triệu chứng kéo dài."
    }
    if parsed_kind == "stale_model":
        parsed = get_answer_model()(**parsed_data)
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
    response.parsed = get_answer_model()(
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
        result = asyncio.run(rag_engine.generate_answer("đau đầu", ["ctx"]))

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
            asyncio.run(rag_engine.generate_answer("đau đầu", ["ctx"]))

    assert mock_generate.call_count == len(rag_engine.LLM_MODELS) * 2


@pytest.mark.parametrize("code", [400, 401, 403])
def test_raises_non_retryable_error_for_permanent_api_errors(code):
    mock_generate = AsyncMock(side_effect=[_api_error(code), _ok_response()])
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        with pytest.raises(NonRetryableError):
            asyncio.run(rag_engine.generate_answer("đau đầu", ["ctx"]))

    assert mock_generate.call_count == 1


def test_rate_limit_falls_back_without_retrying_same_model():
    mock_generate = AsyncMock(side_effect=[_api_error(429), _ok_response()])
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.generate_answer("đau đầu", ["ctx"]))

    assert result.answer.startswith("Nên nghỉ ngơi")
    models_called = [c.kwargs["model"] for c in mock_generate.call_args_list]
    assert models_called == [rag_engine.LLM_MODELS[0], rag_engine.LLM_MODELS[1]]


def test_rewrite_query_returns_original_when_disabled_or_without_history(monkeypatch):
    mock_generate = AsyncMock()
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", False)

    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result_disabled_with_history = asyncio.run(
            rag_engine.rewrite_query(
                "Câu hỏi gốc",
                [{"role": "user", "content": "trước đó"}],
            )
        )
        result_disabled_without_history = asyncio.run(
            rag_engine.rewrite_query("Câu hỏi gốc", [])
        )
        monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
        result_without_history = asyncio.run(
            rag_engine.rewrite_query("Câu hỏi gốc", [])
        )

    assert result_disabled_with_history == "trước đó Câu hỏi gốc"
    assert result_disabled_without_history == "Câu hỏi gốc"
    assert result_without_history == "Câu hỏi gốc"
    mock_generate.assert_not_awaited()


def test_rewrite_query_timeout_is_bounded_by_remaining_deadline(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_TIMEOUT_S", 0.2)

    async def hang(*_args, **_kwargs):
        await asyncio.Event().wait()

    mock_generate = AsyncMock(side_effect=hang)
    started = rag_engine.time.monotonic()
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(
            rag_engine.rewrite_query(
                "Câu hỏi gốc",
                [{"role": "user", "content": "lịch sử"}],
                deadline=rag_engine.time.monotonic() + 0.03,
            )
        )
    elapsed = rag_engine.time.monotonic() - started

    assert result == "lịch sử Câu hỏi gốc"
    assert elapsed < 0.15
    mock_generate.assert_awaited_once()


def test_answer_query_retrieves_with_rewrite_and_generates_with_original(
    monkeypatch,
    caplog,
):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    history = [{"role": "user", "content": "Bệnh nhân tên An."}]
    mock_rewrite = AsyncMock(return_value="Câu hỏi đã viết lại")
    mock_retrieve = AsyncMock(
        return_value=[
            {
                "content": "Nội dung truy xuất",
                "similarity": 0.9,
                "metadata": {"source": "test.pdf"},
            }
        ]
    )
    mock_generate = AsyncMock(return_value=_ok_response())
    with (
        caplog.at_level("INFO", logger=rag_engine.__name__),
        patch.object(rag_engine, "rewrite_query", mock_rewrite),
        patch.object(rag_engine, "retrieve_contexts", mock_retrieve),
        patch.object(rag_engine, "generate_answer", mock_generate),
    ):
        asyncio.run(
            rag_engine.answer_query("Câu hỏi gốc", history=history)
        )

    mock_rewrite.assert_awaited_once()
    assert mock_rewrite.call_args.args[:2] == ("Câu hỏi gốc", history)
    assert mock_retrieve.call_args.kwargs["query"] == "Câu hỏi đã viết lại"
    assert mock_generate.call_args.kwargs["query"] == "Câu hỏi gốc"
    assert mock_generate.call_args.kwargs["history"] == history
    assert "status=rewritten" in caplog.text
    assert "has_history=True" in caplog.text
    assert "original='Câu hỏi gốc'" in caplog.text
    assert "rewritten='Câu hỏi đã viết lại'" in caplog.text


@pytest.mark.parametrize(
    ("enabled", "history", "llm_effect", "expected_status", "expected_has_history"),
    [
        (False, [{"role": "user", "content": "Lượt trước"}], None, "disabled", True),
        (True, None, None, "unchanged", False),
        (True, [{"role": "user", "content": "Lượt trước"}], MagicMock(text="Câu hỏi gốc"), "unchanged", True),
        (True, [{"role": "user", "content": "Lượt trước"}], MagicMock(text="Câu hỏi mới"), "rewritten", True),
        (True, [{"role": "user", "content": "Lượt trước"}], TimeoutError("timed out"), "timeout", True),
        (True, [{"role": "user", "content": "Lượt trước"}], _api_error(429), "error", True),
        (True, [{"role": "user", "content": "Lượt trước"}], MagicMock(text="   "), "error", True),
    ],
)
def test_answer_query_logs_rewrite_status_and_has_history(
    monkeypatch,
    caplog,
    enabled,
    history,
    llm_effect,
    expected_status,
    expected_has_history,
):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", enabled)
    mock_generate_rewrite = (
        AsyncMock(side_effect=llm_effect)
        if isinstance(llm_effect, Exception)
        else AsyncMock(return_value=llm_effect)
    )
    mock_retrieve = AsyncMock(
        return_value=[
            {
                "content": "Nội dung truy xuất",
                "similarity": 0.9,
                "metadata": {"source": "test.pdf"},
            }
        ]
    )
    mock_generate_answer = AsyncMock(return_value=_ok_response())

    with (
        caplog.at_level("INFO", logger=rag_engine.__name__),
        patch.object(rag_engine.client.aio.models, "generate_content", mock_generate_rewrite),
        patch.object(rag_engine, "retrieve_contexts", mock_retrieve),
        patch.object(rag_engine, "generate_answer", mock_generate_answer),
    ):
        asyncio.run(rag_engine.answer_query("Câu hỏi gốc", history=history))

    assert f"status={expected_status}" in caplog.text
    assert f"has_history={expected_has_history}" in caplog.text


def test_rewrite_query_falls_back_when_deadline_has_expired(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    mock_generate = AsyncMock()
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(
            rag_engine.rewrite_query(
                "Câu hỏi gốc",
                [{"role": "user", "content": "lịch sử"}],
                deadline=rag_engine.time.monotonic() - 1,
            )
        )

    assert result == "lịch sử Câu hỏi gốc"
    mock_generate.assert_not_awaited()


def test_rewrite_query_defaults_to_primary_model_and_preserves_vietnamese(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_MODEL", "")
    monkeypatch.setattr(
        rag_engine,
        "LLM_MODELS",
        ["current-primary", "secondary-lite"],
    )
    response = MagicMock(text="  Anh ấy bị sốt xuất huyết thì nên làm gì?  ")
    mock_generate = AsyncMock(return_value=response)
    history = [{"role": "user", "content": "Bệnh nhân tên An."}]
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.rewrite_query("Anh ấy bị sao?", history))

    assert result == "Anh ấy bị sốt xuất huyết thì nên làm gì?"
    assert mock_generate.call_args.kwargs["model"] == "current-primary"
    assert "Bệnh nhân tên An." in mock_generate.call_args.kwargs["contents"]
    assert "Giữ nguyên dấu tiếng Việt." in (
        mock_generate.call_args.kwargs["config"].system_instruction
    )


def test_rewrite_query_uses_configured_model_override(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_MODEL", "rewrite-model")
    mock_generate = AsyncMock(return_value=MagicMock(text="Câu hỏi độc lập"))

    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        asyncio.run(
            rag_engine.rewrite_query(
                "Câu hỏi tiếp theo",
                [{"role": "user", "content": "Lịch sử"}],
            )
        )

    assert mock_generate.call_args.kwargs["model"] == "rewrite-model"


@pytest.mark.parametrize(
    "response_text",
    ["   ", "x" * (rag_engine.MAX_REWRITTEN_QUERY_CHARS + 1)],
)
def test_rewrite_query_falls_back_for_empty_or_long_output(monkeypatch, response_text):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    mock_generate = AsyncMock(return_value=MagicMock(text=response_text))
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(
            rag_engine.rewrite_query("Câu hỏi gốc", [{"role": "user", "content": "lịch sử"}])
        )

    assert result == "lịch sử Câu hỏi gốc"


@pytest.mark.parametrize("error", [_api_error(429), TimeoutError("timed out")])
def test_rewrite_query_falls_back_immediately_on_error(monkeypatch, error):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    mock_generate = AsyncMock(side_effect=error)
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(
            rag_engine.rewrite_query("Câu hỏi gốc", [{"role": "user", "content": "lịch sử"}])
        )

    assert result == "lịch sử Câu hỏi gốc"
    mock_generate.assert_awaited_once()


def test_rewrite_fallback_combines_latest_user_question_with_current_query(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    history = [
        {"role": "user", "content": "Nhà thờ Đức Bà có lễ tiếng Anh lúc mấy giờ?"},
        {"role": "assistant", "content": "Chúa Nhật lúc 09:30."},
    ]
    mock_generate = AsyncMock(side_effect=TimeoutError("timed out"))
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.rewrite_query("Còn giờ lễ Chúa Nhật ở đó?", history))

    assert result == (
        "Nhà thờ Đức Bà có lễ tiếng Anh lúc mấy giờ? Chúa Nhật lúc 09:30. "
        "Còn giờ lễ Chúa Nhật ở đó?"
    )


def test_rewrite_prompt_includes_assistant_entity_for_pronoun_follow_up(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    history = [
        {"role": "user", "content": "Tôi ở quận 1, muốn dự lễ tiếng Anh, nên chọn nhà thờ nào?"},
        {"role": "assistant", "content": "Nhà thờ Đức Bà Sài Gòn có lễ tiếng Anh lúc 09:30."},
    ]
    mock_generate = AsyncMock(return_value=MagicMock(text="Nhà thờ Đức Bà Sài Gòn có lễ buổi tối không?"))
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(
            rag_engine.rewrite_query("Nhà thờ đó có lễ buổi tối không?", history)
        )

    assert result == "Nhà thờ Đức Bà Sài Gòn có lễ buổi tối không?"
    assert "Trợ lý: Nhà thờ Đức Bà Sài Gòn có lễ tiếng Anh lúc 09:30." in (
        mock_generate.call_args.kwargs["contents"]
    )


def test_rewrite_fallback_keeps_entity_from_assistant_answer_and_drops_overlong_answer(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    history = [
        {"role": "user", "content": "Gợi ý nhà thờ quận 1 có lễ tiếng Anh sáng Chúa Nhật?"},
        {"role": "assistant", "content": "Nhà thờ Đức Bà Sài Gòn."},
    ]
    mock_generate = AsyncMock(side_effect=TimeoutError("timed out"))
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(
            rag_engine.rewrite_query("Nhà thờ đó có lễ buổi tối không?", history)
        )
    assert "Nhà thờ Đức Bà Sài Gòn." in result
    assert result.endswith("Nhà thờ đó có lễ buổi tối không?")

    # Câu hỏi trước rất dài: ghép cả câu trả lời sẽ vượt giới hạn nên chỉ giữ câu hỏi trước + câu hiện tại
    long_question = "q" * (rag_engine.MAX_REWRITTEN_QUERY_CHARS - 50)
    long_history = [
        {"role": "user", "content": long_question},
        {"role": "assistant", "content": "Nhà thờ Đức Bà Sài Gòn. " * 20},
    ]
    with patch.object(rag_engine.client.aio.models, "generate_content", AsyncMock(side_effect=TimeoutError())):
        long_result = asyncio.run(rag_engine.rewrite_query("Còn giờ lễ?", long_history))
    assert long_result == f"{long_question} Còn giờ lễ?"
    assert "Nhà thờ Đức Bà" not in long_result


def test_rewrite_fallback_uses_assistant_answer_when_history_has_no_user_message(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    history = [{"role": "assistant", "content": "Xin chào."}]
    mock_generate = AsyncMock(side_effect=TimeoutError("timed out"))
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.rewrite_query("Câu hỏi gốc", history))

    assert result == "Xin chào. Câu hỏi gốc"


def test_rewrite_fallback_keeps_earlier_turn_entity_across_multiturn_history(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    history = [
        {"role": "user", "content": "Tôi ở quận 1, muốn dự lễ tiếng Anh, nên chọn nhà thờ nào?"},
        {"role": "assistant", "content": "Nhà thờ Đức Bà Sài Gòn có thánh lễ tiếng Anh vào Chúa Nhật lúc 09:30."},
        {"role": "user", "content": "Nhà thờ đó có lễ buổi tối không? Tôi chỉ rảnh sau 18h"},
        {"role": "assistant", "content": "Chúa nhật có lễ lúc 19:00; các giờ 17:30 và 16:00 không sau 18h."},
    ]
    with patch.object(
        rag_engine.client.aio.models,
        "generate_content",
        AsyncMock(side_effect=TimeoutError("timed out")),
    ):
        result = asyncio.run(
            rag_engine.rewrite_query("Còn nếu tôi đi thứ Bảy thì sao?", history)
        )

    assert "Nhà thờ Đức Bà Sài Gòn" in result
    assert "sau 18h" in result
    assert result.endswith("Còn nếu tôi đi thứ Bảy thì sao?")


def test_answer_query_retrieval_contracts_for_history_and_rewrite_outcomes(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    mock_retrieve = AsyncMock(
        return_value=[
            {
                "content": "Nội dung truy xuất",
                "similarity": 0.9,
                "metadata": {"source": "test.pdf"},
            }
        ]
    )
    mock_generate_answer = AsyncMock(return_value=_ok_response())
    history = [
        {"role": "user", "content": "Nhà thờ Đức Bà ở đâu?"},
        {"role": "assistant", "content": "Ở Quận 1."},
    ]

    with (
        patch.object(rag_engine, "retrieve_contexts", mock_retrieve),
        patch.object(rag_engine, "generate_answer", mock_generate_answer),
    ):
        # 1. Không có lịch sử: retrieve_contexts nhận đúng câu gốc
        asyncio.run(rag_engine.answer_query("Câu hỏi đơn lẻ", history=None))
        assert mock_retrieve.call_args.kwargs["query"] == "Câu hỏi đơn lẻ"
        assert mock_generate_answer.call_args.kwargs["query"] == "Câu hỏi đơn lẻ"

        # 2. Có lịch sử và rewrite lỗi: retrieve_contexts nhận câu ghép lịch sử, generate nhận câu gốc
        with patch.object(
            rag_engine.client.aio.models,
            "generate_content",
            AsyncMock(side_effect=RuntimeError("rewrite failed")),
        ):
            asyncio.run(rag_engine.answer_query("Giờ lễ thế nào?", history=history))
        assert "Nhà thờ Đức Bà ở đâu?" in mock_retrieve.call_args.kwargs["query"]
        assert mock_retrieve.call_args.kwargs["query"].endswith("Giờ lễ thế nào?")
        assert mock_generate_answer.call_args.kwargs["query"] == "Giờ lễ thế nào?"

        # 3. Có lịch sử và rewrite thành công: retrieve_contexts nhận câu đã viết lại
        with patch.object(
            rag_engine.client.aio.models,
            "generate_content",
            AsyncMock(return_value=MagicMock(text="Giờ lễ Nhà thờ Đức Bà thế nào?")),
        ):
            asyncio.run(rag_engine.answer_query("Giờ lễ thế nào?", history=history))
        assert mock_retrieve.call_args.kwargs["query"] == "Giờ lễ Nhà thờ Đức Bà thế nào?"
        assert mock_generate_answer.call_args.kwargs["query"] == "Giờ lễ thế nào?"


def test_rewrite_fallback_keeps_earliest_entity_and_latest_turn_when_history_exceeds_limit(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    filler = "x" * 260
    history = [
        {"role": "user", "content": "Tôi ở quận 1 nên chọn nhà thờ nào?"},
        {"role": "assistant", "content": "Nhà thờ Đức Bà Sài Gòn."},
        {"role": "user", "content": f"Lượt giữa 1 {filler}"},
        {"role": "assistant", "content": f"Trả lời giữa 1 {filler}"},
        {"role": "user", "content": f"Lượt giữa 2 {filler}"},
        {"role": "assistant", "content": f"Trả lời giữa 2 {filler}"},
        {"role": "user", "content": "Nhà thờ đó có lễ sau 18h không?"},
        {"role": "assistant", "content": "Chúa nhật có lễ 19:00."},
    ]
    with patch.object(
        rag_engine.client.aio.models,
        "generate_content",
        AsyncMock(side_effect=TimeoutError("timed out")),
    ):
        result = asyncio.run(rag_engine.rewrite_query("Còn thứ Bảy?", history))

    assert len(result) <= rag_engine.MAX_REWRITTEN_QUERY_CHARS
    assert "Nhà thờ Đức Bà Sài Gòn." in result
    assert "Nhà thờ đó có lễ sau 18h không?" in result
    assert result.endswith("Còn thứ Bảy?")


def test_rewrite_fallback_returns_query_when_history_content_is_blank(monkeypatch):
    monkeypatch.setattr(rag_engine.settings, "QUERY_REWRITE_ENABLED", True)
    history = [{"role": "user", "content": "   "}, {"role": "assistant", "content": ""}]
    mock_generate = AsyncMock(side_effect=TimeoutError("timed out"))
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        result = asyncio.run(rag_engine.rewrite_query("Câu hỏi gốc", history))

    assert result == "Câu hỏi gốc"


def test_invalid_response_schema_raises_non_retryable_error():
    response = MagicMock(parsed=None, text="{}")
    mock_generate = AsyncMock(return_value=response)
    with patch.object(rag_engine.client.aio.models, "generate_content", mock_generate):
        with pytest.raises(NonRetryableError):
            asyncio.run(rag_engine.generate_answer("đau đầu", ["ctx"]))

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
        result = asyncio.run(rag_engine.generate_answer("đau đầu", ["ctx"]))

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
            asyncio.run(rag_engine.generate_answer("đau đầu", ["ctx"]))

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
