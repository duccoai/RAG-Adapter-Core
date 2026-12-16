import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import worker
from app.channels.base import InboundMessage
from app.core.config import settings
from app.domain import schema_factory
from app.domain.registry import clear_profile_cache, domain_context, get_profile
from app.domain.schema_factory import get_answer_model
from app.services import chat_memory, chat_memory_service, inbound_dispatcher
from app.services.channel_commands import (
    ChannelCommand,
    load_command_texts,
    parse_command,
    run_channel_command,
)
from app.services.chat_domain import (
    chat_domain_key,
    resolve_chat_domain,
    set_chat_domain,
)
from app.services.inbound_dispatcher import prepare_inbound
from app.services.rag_engine import resolve_similarity_threshold

REPO_ROOT = Path(__file__).resolve().parents[1]
DOMAIN_ROOT = REPO_ROOT / "config" / "domains"
COMMANDS_FILE = REPO_ROOT / "config" / "defaults" / "channel_commands.yaml"


class FakeRedis:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.xack = AsyncMock(return_value=1)

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def exists(self, key):
        return int(key in self.values)

    async def expire(self, key, seconds):
        return True

    async def incr(self, key):
        return 1

    async def eval(self, script, numkeys, *args):
        return 1


@pytest.fixture
def repo_domains(monkeypatch):
    monkeypatch.setattr(settings, "DOMAIN_PROFILE_DIR", str(DOMAIN_ROOT))
    monkeypatch.setattr(settings, "DOMAIN_PROFILE", "default")
    monkeypatch.setattr(settings, "SIMILARITY_THRESHOLD", None)
    clear_profile_cache()
    schema_factory.clear_model_caches()
    yield
    clear_profile_cache()
    schema_factory.clear_model_caches()


def _message(chat_id: str, text: str, channel: str = "telegram") -> InboundMessage:
    return InboundMessage(
        channel=channel,
        sender_id=chat_id,
        message_id=f"update-{chat_id}",
        text=text,
        received_at=datetime.now(timezone.utc),
    )


def _use_adapter(monkeypatch):
    adapter = SimpleNamespace(name="telegram", max_message_chars=4000, send_text=AsyncMock())
    monkeypatch.setattr(inbound_dispatcher, "get_adapter", lambda _name: adapter)
    return adapter


# --- Lệnh /domains và /domain -------------------------------------------------


def test_parse_command_handles_bot_suffix_and_ignores_plain_text():
    assert parse_command("/domain@my_bot medical") == ChannelCommand("domain", "medical")
    assert parse_command("/DOMAINS") == ChannelCommand("domains", "")
    assert parse_command("/start") is None
    assert parse_command("bệnh tiểu đường là gì?") is None


def test_command_texts_are_loaded_from_defaults_file(repo_domains):
    texts = load_command_texts()
    raw = COMMANDS_FILE.read_text(encoding="utf-8")

    assert texts.domain_usage in raw
    assert texts.domain_unknown.split("'")[0] in raw


def test_domains_command_lists_profiles_and_marks_current_choice(repo_domains):
    redis = FakeRedis({chat_domain_key("telegram", "1"): "medical"})

    reply = asyncio.run(
        run_channel_command(ChannelCommand("domains", ""), "telegram", "1", redis)
    )

    assert "- medical:" in reply
    assert "- liturgy:" in reply
    assert "- default:" in reply
    assert "Miền đang dùng: Medical RAG Bot (medical)." in reply


def test_domain_command_stores_choice_for_the_chat(repo_domains):
    redis = FakeRedis()

    reply = asyncio.run(
        run_channel_command(ChannelCommand("domain", "liturgy"), "zalo", "user-9", redis)
    )

    assert redis.values[chat_domain_key("zalo", "user-9")] == "liturgy"
    assert reply == load_command_texts().domain_switched.format(
        name="liturgy", display_name="Trợ lý Phụng vụ"
    )


def test_unknown_domain_is_rejected_without_storing(repo_domains):
    redis = FakeRedis()

    reply = asyncio.run(
        run_channel_command(ChannelCommand("domain", "../etc"), "telegram", "1", redis)
    )

    assert reply == load_command_texts().domain_unknown.format(name="../etc")
    assert redis.values == {}


def test_domain_command_without_argument_shows_usage(repo_domains):
    redis = FakeRedis()

    reply = asyncio.run(
        run_channel_command(ChannelCommand("domain", ""), "telegram", "1", redis)
    )

    assert reply == load_command_texts().domain_usage
    assert redis.values == {}


def test_domain_switch_is_visible_to_dispatcher_on_next_message(repo_domains, monkeypatch):
    _use_adapter(monkeypatch)
    redis = FakeRedis()
    monkeypatch.setattr(
        inbound_dispatcher,
        "answer_with_memory",
        AsyncMock(
            return_value=get_answer_model()(
                answer="Câu trả lời đủ dài để kiểm tra.", sources=[], disclaimer=""
            )
        ),
    )

    asyncio.run(prepare_inbound(_message("1", "/domain medical"), redis=redis))
    asyncio.run(prepare_inbound(_message("1", "câu hỏi tiếp theo"), redis=redis))

    assert redis.values[chat_domain_key("telegram", "1")] == "medical"
    assert inbound_dispatcher.answer_with_memory.await_args.kwargs["user_id"] == "telegram:1"


# --- Khoá lưu miền và giá trị mặc định -----------------------------------------


def test_chat_domain_key_uses_project_prefix(repo_domains):
    assert chat_domain_key("telegram", "42") == (
        f"{settings.REDIS_KEY_PREFIX}:chat_domain:telegram:42"
    )


def test_missing_choice_falls_back_to_default_domain(repo_domains):
    assert asyncio.run(resolve_chat_domain(FakeRedis(), "telegram", "1")) == "default"


def test_stale_stored_domain_falls_back_to_default(repo_domains):
    redis = FakeRedis({chat_domain_key("telegram", "1"): "deleted_domain"})

    assert asyncio.run(resolve_chat_domain(redis, "telegram", "1")) == "default"


def test_set_then_resolve_round_trip(repo_domains):
    redis = FakeRedis()

    asyncio.run(set_chat_domain(redis, "telegram", "7", "liturgy"))

    assert asyncio.run(resolve_chat_domain(redis, "telegram", "7")) == "liturgy"


# --- (c) ContextVar reset sau lỗi, (d) miền lạ bị từ chối ----------------------


def test_domain_context_resets_after_rag_failure_in_dispatcher(repo_domains, monkeypatch):
    _use_adapter(monkeypatch)
    monkeypatch.setattr(
        inbound_dispatcher,
        "answer_with_memory",
        AsyncMock(side_effect=RuntimeError("RAG unavailable")),
    )
    redis = FakeRedis({chat_domain_key("telegram", "1"): "medical"})

    with pytest.raises(RuntimeError, match="RAG unavailable"):
        asyncio.run(prepare_inbound(_message("1", "câu hỏi hợp lệ"), redis=redis))

    assert get_profile().name == "default"


def test_unknown_domain_name_cannot_be_activated(repo_domains):
    with pytest.raises(RuntimeError):
        with domain_context("khong_ton_tai"):
            pass
    with pytest.raises(ValueError):
        with domain_context("../medical"):
            pass
    assert get_profile().name == "default"


# --- (e) khoá cache và bộ nhớ hội thoại chứa tên miền ---------------------------


def test_memory_and_cache_keys_contain_domain_name(repo_domains):
    prefix = settings.REDIS_KEY_PREFIX
    with domain_context("medical"):
        assert chat_memory._key("telegram:1") == "medical:telegram:1"
        assert chat_memory._memory_key("telegram:1") == (
            f"{prefix}:chat_ctx:v4:medical:telegram:1"
        )
        assert chat_memory_service._cache_key("câu hỏi", None, 3).startswith(
            f"{prefix}:cache:medical:"
        )
    with domain_context("liturgy"):
        assert chat_memory._key("telegram:1") == "liturgy:telegram:1"


# --- (f) medical và liturgy vẫn trả JSON như trước ----------------------------


def test_profile_specific_answer_models_keep_their_fields(repo_domains):
    with domain_context("medical"):
        medical_model = get_answer_model()
        medical_payload = medical_model(
            answer="Câu trả lời đủ dài.", sources=["Nguồn"], disclaimer="", recommended_dosage="5 mg"
        ).model_dump_json()
    with domain_context("liturgy"):
        liturgy_model = get_answer_model()
        liturgy_payload = liturgy_model(
            answer="Câu trả lời đủ dài.", sources=["Nguồn"], disclaimer=""
        ).model_dump_json()

    assert "recommended_dosage" in medical_model.model_fields
    assert "recommended_dosage" not in liturgy_model.model_fields
    assert "recommended_dosage" in json.loads(medical_payload)
    assert "recommended_dosage" not in json.loads(liturgy_payload)
    assert liturgy_model.model_validate_json(liturgy_payload).answer == "Câu trả lời đủ dài."


# --- Worker: lượt đã lưu dùng đúng miền -----------------------------------------


def test_worker_persists_turn_under_domain_saved_for_chat(repo_domains, monkeypatch):
    redis = FakeRedis({chat_domain_key("telegram", "123"): "liturgy"})
    seen_domains = []

    async def fake_answer(user_id, message, persist_history=True):
        seen_domains.append(get_profile().name)
        return get_answer_model()(
            answer="Câu trả lời đủ dài cho kiểm thử.", sources=[], disclaimer=""
        )

    save_turn = AsyncMock()
    _use_adapter(monkeypatch)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", fake_answer)
    monkeypatch.setattr(worker, "append_turn_once", AsyncMock())
    monkeypatch.setattr(worker, "save_chat_turn", save_turn)
    monkeypatch.setattr(worker, "inbound_stream_key", lambda: "test:stream")
    monkeypatch.setattr(worker, "inbound_consumer_group", lambda: "test:workers")
    data = json.dumps(
        {
            "channel": "telegram",
            "sender_id": "123",
            "message_id": "update-1",
            "text": "câu hỏi hợp lệ",
            "received_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    processed = asyncio.run(worker.process_message(redis, "1-0", {"data": data}))

    assert processed is True
    assert seen_domains == ["liturgy"]
    assert save_turn.await_args.kwargs["user_key"] == "liturgy:telegram:123"
    assert get_profile().name == "default"


# --- (b) hai request đồng thời khác miền ----------------------------------------


def test_concurrent_requests_keep_their_own_prompt_and_threshold(repo_domains, monkeypatch):
    redis = FakeRedis(
        {
            chat_domain_key("telegram", "1"): "medical",
            chat_domain_key("telegram", "2"): "liturgy",
        }
    )
    _use_adapter(monkeypatch)
    seen = {}

    async def fake_answer(user_id, message, persist_history=True):
        profile = get_profile()
        seen[message] = (
            profile.name,
            profile.system_instruction,
            resolve_similarity_threshold(),
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return get_answer_model()(
            answer="Câu trả lời đủ dài để kiểm tra.", sources=[], disclaimer=""
        )

    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", fake_answer)

    async def scenario():
        return await asyncio.gather(
            prepare_inbound(_message("1", "câu hỏi một"), redis=redis),
            prepare_inbound(_message("2", "câu hỏi hai"), redis=redis),
        )

    asyncio.run(scenario())

    medical_name, medical_prompt, medical_threshold = seen["câu hỏi một"]
    liturgy_name, liturgy_prompt, liturgy_threshold = seen["câu hỏi hai"]
    assert (medical_name, liturgy_name) == ("medical", "liturgy")
    assert medical_threshold == 0.68
    assert liturgy_threshold == 0.64
    assert medical_prompt != liturgy_prompt
    assert get_profile().name == "default"
