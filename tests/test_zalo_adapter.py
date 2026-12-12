import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.channels.base import InboundMessage
from app.channels.zalo import client as zalo_client
from app.channels.zalo.adapter import ZaloAdapter
from app.core.config import settings
from app.channels.zalo.security import ZALO_SIGNATURE_HEADER

APP_ID = "app-test"
OA_SECRET = "oa-secret-test"
SIGNATURE_MAX_AGE = 300


@pytest.fixture
def adapter(monkeypatch) -> ZaloAdapter:
    monkeypatch.setattr(settings, "ZALO_OA_SECRET_KEY", SecretStr(OA_SECRET))
    monkeypatch.setattr(settings, "ZALO_WEBHOOK_SIGNATURE_MAX_AGE_SECONDS", SIGNATURE_MAX_AGE)
    return ZaloAdapter()


def _sign(body: bytes, timestamp: str, app_id: str = APP_ID, secret: str = OA_SECRET) -> str:
    payload = app_id.encode() + body + timestamp.encode() + secret.encode()
    return "mac=" + hashlib.sha256(payload).hexdigest()


def _event(event_name: str = "user_send_text", timestamp: str | None = None, **overrides) -> dict:
    payload = {
        "app_id": APP_ID,
        "event_name": event_name,
        "timestamp": timestamp if timestamp is not None else str(int(time.time())),
        "sender": {"id": "user-1"},
        "recipient": {"id": "oa-1"},
        "message": {"msg_id": "msg-1", "text": "Đau đầu nên làm gì?"},
    }
    payload.update(overrides)
    return payload


def _raw(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _signed_headers(body: bytes, timestamp: str) -> dict[str, str]:
    return {ZALO_SIGNATURE_HEADER: _sign(body, timestamp)}


# ---------------------------------------------------------------------------
# verify_request: chữ ký đúng / sai
# ---------------------------------------------------------------------------

def test_init_reads_channel_settings(monkeypatch):
    monkeypatch.setattr(settings, "ZALO_REPLY_MAX_CHARS", 1500)
    monkeypatch.setattr(settings, "ZALO_EVENT_DEDUP_TTL_SECONDS", 120)

    adapter = ZaloAdapter()

    assert adapter.name == "zalo"
    assert adapter.max_message_chars == 1500
    assert adapter.dedup_ttl_seconds == 120


def test_verify_request_accepts_valid_signature(adapter):
    payload = _event()
    body = _raw(payload)
    timestamp = str(payload["timestamp"])

    assert adapter.verify_request(body, _signed_headers(body, timestamp)) is True


def test_verify_request_accepts_lowercase_header_name(adapter):
    payload = _event()
    body = _raw(payload)
    signature = _sign(body, str(payload["timestamp"]))

    headers = {ZALO_SIGNATURE_HEADER.lower(): signature}

    assert adapter.verify_request(body, headers) is True


def test_verify_request_rejects_wrong_secret(adapter):
    payload = _event()
    body = _raw(payload)
    wrong = _sign(body, str(payload["timestamp"]), secret="wrong-secret")

    assert adapter.verify_request(body, {ZALO_SIGNATURE_HEADER: wrong}) is False


def test_verify_request_rejects_tampered_body(adapter):
    payload = _event()
    original = _raw(payload)
    signature = _sign(original, str(payload["timestamp"]))
    tampered = _raw(_event(message={"msg_id": "msg-1", "text": "nội dung đã bị sửa"}))

    assert adapter.verify_request(tampered, {ZALO_SIGNATURE_HEADER: signature}) is False


def test_verify_request_rejects_missing_signature_header(adapter):
    body = _raw(_event())

    assert adapter.verify_request(body, {}) is False


def test_verify_request_rejects_signature_without_mac_prefix(adapter):
    payload = _event()
    body = _raw(payload)
    raw_hex = _sign(body, str(payload["timestamp"])).removeprefix("mac=")

    assert adapter.verify_request(body, {ZALO_SIGNATURE_HEADER: raw_hex}) is False


def test_verify_request_rejects_stale_timestamp(adapter):
    stale_ts = str(int(time.time()) - SIGNATURE_MAX_AGE - 60)
    body = _raw(_event(timestamp=stale_ts))

    assert adapter.verify_request(body, _signed_headers(body, stale_ts)) is False


def test_verify_request_rejects_when_secret_not_configured(adapter, monkeypatch):
    monkeypatch.setattr(settings, "ZALO_OA_SECRET_KEY", None)
    payload = _event()
    body = _raw(payload)

    assert adapter.verify_request(body, _signed_headers(body, str(payload["timestamp"]))) is False


def test_verify_request_rejects_invalid_json_body(adapter):
    body = b"not-json{"
    headers = {ZALO_SIGNATURE_HEADER: _sign(body, "0")}

    assert adapter.verify_request(body, headers) is False


def test_verify_request_rejects_non_object_json_body(adapter):
    body = b'["user_send_text"]'
    headers = {ZALO_SIGNATURE_HEADER: _sign(body, "0")}

    assert adapter.verify_request(body, headers) is False


# ---------------------------------------------------------------------------
# parse_update: bỏ qua event không phải user_send_text
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "event_name",
    ["follow", "unfollow", "oa_send_text", "user_received_message", "user_send_image"],
)
def test_parse_update_ignores_non_user_send_text_events(adapter, event_name):
    body = _raw(_event(event_name=event_name))

    assert adapter.parse_update(body) is None


def test_parse_update_ignores_event_without_event_name(adapter):
    payload = _event()
    del payload["event_name"]

    assert adapter.parse_update(_raw(payload)) is None


def test_parse_update_returns_none_for_invalid_json(adapter):
    assert adapter.parse_update(b"{broken") is None


def test_parse_update_returns_none_for_non_object_json(adapter):
    assert adapter.parse_update(b'"user_send_text"') is None


# ---------------------------------------------------------------------------
# parse_update: InboundMessage khi là tin người dùng
# ---------------------------------------------------------------------------

def test_parse_update_maps_text_message_to_inbound_message(adapter):
    body = _raw(_event())

    message = adapter.parse_update(body)

    assert isinstance(message, InboundMessage)
    assert message.channel == "zalo"
    assert message.sender_id == "user-1"
    assert message.message_id == "msg-1"
    assert message.text == "Đau đầu nên làm gì?"
    assert isinstance(message.received_at, datetime)
    assert message.received_at.tzinfo is not None
    assert message.received_at.tzinfo == timezone.utc


@pytest.mark.parametrize(
    "message_field",
    [
        {"msg_id": "msg-1", "attachments": [{"type": "image"}]},
        {"msg_id": "msg-1", "sticker": "sticker-id"},
        {"msg_id": "msg-1", "text": ""},
        {"msg_id": "msg-1", "text": None},
        {"msg_id": "msg-1", "text": 12345},
    ],
    ids=["image", "sticker", "empty_text", "null_text", "non_string_text"],
)
def test_parse_update_returns_text_none_for_non_text_content(adapter, message_field):
    body = _raw(_event(message=message_field))

    message = adapter.parse_update(body)

    assert isinstance(message, InboundMessage)
    assert message.text is None
    assert message.message_id == "msg-1"
    assert message.sender_id == "user-1"


def test_send_text_strips_markdown_emphasis(adapter, monkeypatch):
    send_text = AsyncMock()
    monkeypatch.setattr(zalo_client, "send_text", send_text)

    asyncio.run(adapter.send_text("user-1", "**a**\n# Tiêu đề"))

    send_text.assert_awaited_once_with(
        "user-1",
        "a\nTiêu đề",
        deadline=None,
    )


def test_parse_update_returns_none_when_sender_missing(adapter):
    payload = _event()
    del payload["sender"]

    assert adapter.parse_update(_raw(payload)) is None


def test_parse_update_returns_none_when_sender_id_empty(adapter):
    body = _raw(_event(sender={"id": ""}))

    assert adapter.parse_update(body) is None


def test_parse_update_returns_none_when_message_missing(adapter):
    payload = _event()
    del payload["message"]

    assert adapter.parse_update(_raw(payload)) is None


def test_parse_update_returns_none_when_msg_id_missing(adapter):
    body = _raw(_event(message={"text": "xin chào"}))

    assert adapter.parse_update(body) is None


def test_parse_update_returns_none_when_msg_id_empty(adapter):
    body = _raw(_event(message={"msg_id": "", "text": "xin chào"}))

    assert adapter.parse_update(body) is None
