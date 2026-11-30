import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.config import settings
from app.core.exceptions import AppBaseException, TransientServiceException
from app.channels.zalo import client as zalo_client

OLD_TOKEN = "old-token"
NEW_TOKEN = "new-token"
USER_ID = "user-1"
TEXT = "Xin chào"


def _response(status: int, body: dict | None = None, raw: bytes | None = None) -> httpx.Response:
    request = httpx.Request("POST", "https://openapi.zalo.me/v3.0/oa/message/cs")
    if raw is not None:
        return httpx.Response(status, content=raw, request=request)
    return httpx.Response(status, json=body or {}, request=request)


@pytest.fixture
def post(monkeypatch):
    """Client HTTP giả; mỗi test gán side_effect là danh sách response hoặc exception."""
    mock_post = AsyncMock()
    monkeypatch.setattr(zalo_client, "_get_http_client", lambda: type("C", (), {"post": mock_post})())
    monkeypatch.setattr(settings, "ZALO_API_BASE_URL", "https://openapi.zalo.me")
    return mock_post


@pytest.fixture
def tokens(monkeypatch):
    get = AsyncMock(return_value=OLD_TOKEN)
    refresh = AsyncMock(return_value=NEW_TOKEN)
    monkeypatch.setattr(zalo_client, "get_access_token", get)
    monkeypatch.setattr(zalo_client, "refresh_access_token", refresh)
    return type("T", (), {"get": get, "refresh": refresh})


def test_success_posts_expected_url_header_and_body(post, tokens):
    post.return_value = _response(200, {"error": 0, "message": "Success"})

    asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    post.assert_awaited_once()
    args, kwargs = post.await_args
    assert args[0] == "https://openapi.zalo.me/v3.0/oa/message/cs"
    assert kwargs["headers"] == {"access_token": OLD_TOKEN}
    assert kwargs["json"] == {"recipient": {"user_id": USER_ID}, "message": {"text": TEXT}}
    tokens.refresh.assert_not_awaited()


def test_expired_token_refreshes_once_and_retries(post, tokens):
    post.side_effect = [
        _response(200, {"error": -216, "message": "Access token invalid"}),
        _response(200, {"error": 0}),
    ]

    asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    tokens.refresh.assert_awaited_once_with(OLD_TOKEN)
    assert post.await_count == 2
    assert post.await_args.kwargs["headers"] == {"access_token": NEW_TOKEN}


def test_token_still_invalid_after_refresh_raises_business_error(post, tokens):
    post.side_effect = [
        _response(200, {"error": -216}),
        _response(200, {"error": -216}),
    ]

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert exc.value.retryable is False
    assert post.await_count == 2
    tokens.refresh.assert_awaited_once()


def test_refresh_failure_propagates(post, tokens):
    post.return_value = _response(200, {"error": -216})
    tokens.refresh.side_effect = TransientServiceException("refresh failed")

    with pytest.raises(TransientServiceException):
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert post.await_count == 1


def test_http_429_raises_transient(post, tokens):
    post.return_value = _response(429, {"error": -429})

    with pytest.raises(TransientServiceException):
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    post.assert_awaited_once()
    tokens.refresh.assert_not_awaited()


def test_http_500_raises_transient(post, tokens, monkeypatch):
    post.return_value = _response(500, raw=b"<html>server error</html>")
    monkeypatch.setattr(zalo_client.asyncio, "sleep", AsyncMock())

    with pytest.raises(TransientServiceException):
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert post.await_count == 2


def test_http_500_retries_and_succeeds(post, tokens, monkeypatch):
    post.side_effect = [
        _response(500, raw=b"<html>server error</html>"),
        _response(200, {"error": 0}),
    ]
    sleep = AsyncMock()
    monkeypatch.setattr(zalo_client.asyncio, "sleep", sleep)
    monkeypatch.setattr(zalo_client, "retry_delay", lambda _attempt: 0.25)

    asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert post.await_count == 2
    sleep.assert_awaited_once_with(0.25)

def test_non_json_200_body_is_treated_as_error(post, tokens):
    post.return_value = _response(200, raw=b"not json")

    with pytest.raises(AppBaseException):
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))


def test_zalo_business_error_does_not_refresh_token(post, tokens):
    post.return_value = _response(200, {"error": -201, "message": "user not found"})

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert "-201" in exc.value.message
    post.assert_awaited_once()
    tokens.refresh.assert_not_awaited()


def test_network_error_raises_transient(post, tokens, monkeypatch):
    post.side_effect = httpx.ConnectError("boom")
    monkeypatch.setattr(zalo_client.asyncio, "sleep", AsyncMock())

    with pytest.raises(TransientServiceException):
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert post.await_count == 2


def test_send_timeout_is_not_retryable(post, tokens):
    post.side_effect = httpx.ReadTimeout("response timed out")

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert exc.value.retryable is False
    post.assert_awaited_once()


def test_http_401_is_not_refreshed_or_retried(post, tokens):
    post.return_value = _response(401, {"error": -216})

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(zalo_client.send_text(USER_ID, TEXT))

    assert exc.value.retryable is False
    post.assert_awaited_once()
    tokens.refresh.assert_not_awaited()
