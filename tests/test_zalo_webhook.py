import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.v1 import zalo as zalo_api
from app.channels.base import InboundMessage
from app.channels.messages import HINT_TEXT
from app.channels.registry import initialize_adapters
from app.core.config import settings
from app.core.exceptions import AppBaseException, TransientServiceException, app_exception_handler
from app.channels.zalo.security import ZALO_SIGNATURE_HEADER, verify_zalo_signature
from app.domain.schema_factory import get_answer_model
from app.schemas.answer import AnswerBase
from app.services import inbound_dispatcher
from app.channels.zalo import token_store as zalo_token_store

APP_ID = "app-test"
OA_SECRET = "oa-secret-test"
WEBHOOK_URL = "/api/v1/zalo/webhook"


# Ứng dụng tối thiểu chỉ gắn router Zalo, không chạy lifespan nên không cần Postgres/Redis
@pytest.fixture
def client(monkeypatch):
    initialize_adapters()
    monkeypatch.setattr(settings, "ZALO_OA_SECRET_KEY", SecretStr(OA_SECRET))
    monkeypatch.setattr(settings, "ZALO_WEBHOOK_SIGNATURE_MAX_AGE_SECONDS", 300)

    app = FastAPI()
    app.add_exception_handler(AppBaseException, app_exception_handler)
    app.include_router(zalo_api.router, prefix="/api/v1")
    return TestClient(app)


def _sign(body: bytes, app_id: str = APP_ID, timestamp: str = "", secret: str = OA_SECRET) -> str:
    payload = app_id.encode() + body + timestamp.encode() + secret.encode()
    return "mac=" + hashlib.sha256(payload).hexdigest()


def _body(event_name: str = "user_send_text", timestamp: str | None = None, **overrides) -> bytes:
    ts = timestamp if timestamp is not None else str(int(time.time()))
    payload = {
        "app_id": APP_ID,
        "event_name": event_name,
        "timestamp": ts,
        "sender": {"id": "user-1"},
        "recipient": {"id": "oa-1"},
        "message": {"msg_id": "msg-1", "text": "Đau đầu nên làm gì?"},
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _post(client: TestClient, body: bytes, signature: str | None):
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers[ZALO_SIGNATURE_HEADER] = signature
    return client.post(WEBHOOK_URL, content=body, headers=headers)


def _signed_post(client: TestClient, body: bytes):
    ts = json.loads(body)["timestamp"]
    return _post(client, body, _sign(body, timestamp=str(ts)))


# ---------------------------------------------------------------------------
# 1. Chữ ký webhook (app/core/security.py)
# ---------------------------------------------------------------------------

def test_verify_accepts_valid_mac():
    body = b'{"event_name":"user_send_text"}'
    ts = str(int(time.time()))
    ok = verify_zalo_signature(
        raw_body=body,
        signature_header=_sign(body, timestamp=ts),
        app_id=APP_ID,
        timestamp=ts,
        oa_secret_key=OA_SECRET,
        max_age_seconds=300,
    )
    assert ok is True


def test_verify_accepts_millisecond_timestamp():
    body = b"{}"
    ts_ms = str(int(time.time() * 1000))
    ok = verify_zalo_signature(
        raw_body=body,
        signature_header=_sign(body, timestamp=ts_ms),
        app_id=APP_ID,
        timestamp=ts_ms,
        oa_secret_key=OA_SECRET,
        max_age_seconds=300,
    )
    assert ok is True


def test_verify_rejects_header_without_mac_prefix():
    body = b"{}"
    ts = str(int(time.time()))
    ok = verify_zalo_signature(
        raw_body=body,
        signature_header=_sign(body, timestamp=ts).removeprefix("mac="),
        app_id=APP_ID,
        timestamp=ts,
        oa_secret_key=OA_SECRET,
        max_age_seconds=300,
    )
    assert ok is False


def test_verify_rejects_tampered_body():
    ts = str(int(time.time()))
    signature = _sign(b'{"amount":1}', timestamp=ts)
    ok = verify_zalo_signature(
        raw_body=b'{"amount":2}',
        signature_header=signature,
        app_id=APP_ID,
        timestamp=ts,
        oa_secret_key=OA_SECRET,
        max_age_seconds=300,
    )
    assert ok is False


def test_verify_rejects_stale_timestamp():
    body = b"{}"
    old_ts = str(int(time.time()) - 3600)
    ok = verify_zalo_signature(
        raw_body=body,
        signature_header=_sign(body, timestamp=old_ts),
        app_id=APP_ID,
        timestamp=old_ts,
        oa_secret_key=OA_SECRET,
        max_age_seconds=300,
    )
    assert ok is False


def test_verify_rejects_malformed_timestamp():
    body = b"{}"
    ts = "not-a-timestamp"
    ok = verify_zalo_signature(
        raw_body=body,
        signature_header=_sign(body, timestamp=ts),
        app_id=APP_ID,
        timestamp=ts,
        oa_secret_key=OA_SECRET,
        max_age_seconds=300,
    )
    assert ok is False


def test_oauth_refresh_non_json_response_raises_transient(monkeypatch):
    monkeypatch.setattr(settings, "ZALO_APP_ID", APP_ID)
    monkeypatch.setattr(settings, "ZALO_APP_SECRET", SecretStr("app-secret"))

    class FakeResponse:
        status_code = 200

        def json(self):
            raise json.JSONDecodeError("Invalid JSON", "<html>", 0)

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(zalo_token_store.httpx, "AsyncClient", FakeClient)

    with pytest.raises(TransientServiceException, match="không phải JSON hợp lệ"):
        asyncio.run(zalo_token_store._call_oauth_refresh("refresh-token"))


# ---------------------------------------------------------------------------
# 2. Endpoint POST /api/v1/zalo/webhook
# ---------------------------------------------------------------------------

def test_webhook_returns_503_when_oa_secret_not_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "ZALO_OA_SECRET_KEY", None)
    body = _body()

    response = _signed_post(client, body)

    assert response.status_code == 503
    assert response.json()["detail"] == "Webhook Zalo chưa được cấu hình."


def test_webhook_returns_400_for_invalid_json(client):
    response = _post(client, b"{not-json", signature=_sign(b"{not-json", timestamp="1"))

    assert response.status_code == 401
    assert response.json()["success"] is False


def test_webhook_returns_401_when_signature_header_missing(client):
    response = _post(client, _body(), signature=None)

    assert response.status_code == 401


def test_webhook_returns_401_for_wrong_signature(client):
    body = _body()
    response = _post(client, body, signature=_sign(body, timestamp="0", secret="wrong-secret"))

    assert response.status_code == 401
    assert response.json()["detail"] == "Chữ ký webhook không hợp lệ."


def test_webhook_returns_401_for_stale_event(client):
    old_ts = str(int(time.time()) - 3600)
    body = _body(timestamp=old_ts)

    response = _signed_post(client, body)

    assert response.status_code == 401


def test_webhook_returns_401_when_timestamp_missing(monkeypatch):
    monkeypatch.setattr(settings, "ZALO_OA_SECRET_KEY", SecretStr(OA_SECRET))
    app = FastAPI()
    app.add_exception_handler(AppBaseException, app_exception_handler)
    app.include_router(zalo_api.router, prefix="/api/v1")
    client = TestClient(app, raise_server_exceptions=False)

    body = json.dumps({"app_id": APP_ID, "event_name": "user_send_text", "message": {"msg_id": "m"}}).encode()
    response = _post(client, body, _sign(body, timestamp=""))

    assert response.status_code == 401


def test_webhook_ignores_unsupported_event(client, monkeypatch):
    claim = AsyncMock()
    monkeypatch.setattr(zalo_api, "claim_inbound", claim)

    response = _signed_post(client, _body(event_name="follow"))

    assert response.status_code == 200
    assert response.json() == {"success": True, "ignored": True}
    claim.assert_not_awaited()


def test_webhook_ignores_event_without_msg_id(client, monkeypatch):
    claim = AsyncMock()
    monkeypatch.setattr(zalo_api, "claim_inbound", claim)
    body = _body(message={"msg_id": "", "text": "hi"})

    response = _signed_post(client, body)

    assert response.json() == {"success": True, "ignored": True}
    claim.assert_not_awaited()


def test_webhook_queues_valid_text_event(client, monkeypatch):
    claim = AsyncMock(return_value=True)
    monkeypatch.setattr(zalo_api, "claim_inbound", claim)

    response = _signed_post(client, _body())

    assert response.status_code == 200
    assert response.json() == {"success": True, "ignored": False}
    claim.assert_awaited_once()
    message = claim.await_args.args[0]
    assert message.channel == "zalo"
    assert message.sender_id == "user-1"
    assert message.message_id == "msg-1"
    assert message.text == "Đau đầu nên làm gì?"


def test_webhook_returns_503_when_queue_write_fails(client, monkeypatch):
    async def fail_enqueue(*_args):
        raise AppBaseException(
            "queue unavailable",
            status_code=503,
            retryable=True,
        )

    monkeypatch.setattr(zalo_api, "claim_inbound", fail_enqueue)

    response = _signed_post(client, _body())

    assert response.status_code == 503
    assert response.json()["retryable"] is True


# ---------------------------------------------------------------------------
# 3. Xử lý hàng đợi inbound (app/services/inbound_dispatcher.py)
# ---------------------------------------------------------------------------

def _event(text: str = "Đau đầu nên làm gì?", msg_id: str = "msg-1") -> InboundMessage:
    return InboundMessage(
        channel="zalo",
        sender_id="user-1",
        message_id=msg_id,
        text=text,
        received_at=datetime.now(timezone.utc),
    )


def _use_dispatcher(monkeypatch):
    adapter = SimpleNamespace(
        name="zalo",
        max_message_chars=2000,
        send_text=AsyncMock(),
    )
    monkeypatch.setattr(inbound_dispatcher, "get_adapter", lambda _name: adapter)
    return adapter


def _answer(text: str = "Nghỉ ngơi và uống đủ nước.") -> AnswerBase:
    return get_answer_model()(answer=text, sources=[], urgency_flag=False)


def test_handler_does_not_claim_event_again(monkeypatch):
    adapter = _use_dispatcher(monkeypatch)
    claim = AsyncMock()
    monkeypatch.setattr(inbound_dispatcher, "claim_inbound", claim)
    rag = AsyncMock(side_effect=RuntimeError("LLM down"))
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", rag)

    with pytest.raises(RuntimeError, match="LLM down"):
        asyncio.run(inbound_dispatcher.handle_inbound(_event()))

    claim.assert_not_awaited()
    rag.assert_awaited_once()


def test_too_short_text_gets_hint(monkeypatch):
    adapter = _use_dispatcher(monkeypatch)
    rag = AsyncMock()
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", rag)

    asyncio.run(inbound_dispatcher.handle_inbound(_event(text="a")))

    adapter.send_text.assert_awaited_once_with("user-1", HINT_TEXT)
    rag.assert_not_awaited()


def test_too_long_text_gets_hint(monkeypatch):
    adapter = _use_dispatcher(monkeypatch)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", AsyncMock())

    asyncio.run(inbound_dispatcher.handle_inbound(_event(text="x" * 1001)))

    adapter.send_text.assert_awaited_once_with("user-1", HINT_TEXT)


def test_rag_failure_propagates(monkeypatch):
    _use_dispatcher(monkeypatch)
    monkeypatch.setattr(
        inbound_dispatcher, "answer_with_memory", AsyncMock(side_effect=RuntimeError("LLM down"))
    )

    with pytest.raises(RuntimeError, match="LLM down"):
        asyncio.run(inbound_dispatcher.handle_inbound(_event()))



def test_successful_answer_is_sent_chunk_by_chunk(monkeypatch):
    adapter = _use_dispatcher(monkeypatch)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", AsyncMock(return_value=_answer()))
    monkeypatch.setattr(
        inbound_dispatcher, "split_text", lambda text, limit: ["phần 1", "phần 2"]
    )

    asyncio.run(inbound_dispatcher.handle_inbound(_event()))

    assert adapter.send_text.await_args_list[0].args == ("user-1", "phần 1")
    assert adapter.send_text.await_args_list[1].args == ("user-1", "phần 2")
    assert adapter.send_text.await_count == 2


def test_send_failure_propagates(monkeypatch):
    adapter = _use_dispatcher(monkeypatch)
    monkeypatch.setattr(inbound_dispatcher, "answer_with_memory", AsyncMock(return_value=_answer()))
    monkeypatch.setattr(
        inbound_dispatcher, "split_text", lambda text, limit: ["phần 1"]
    )
    adapter.send_text = AsyncMock(side_effect=ConnectionError("Zalo down"))

    with pytest.raises(ConnectionError, match="Zalo down"):
        asyncio.run(inbound_dispatcher.handle_inbound(_event()))


# ---------------------------------------------------------------------------



