import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.core.exceptions import AppBaseException, TransientServiceException
from app.channels.zalo import token_store as zalo_token_store
from app.channels.zalo.token_store import TokenRecord

ENV_ACCESS = "env-access-token"
ENV_REFRESH = "env-refresh-token"
NEW_ACCESS = "new-access-token"
NEW_REFRESH = "new-refresh-token"


class FakeRedis:
    """Bản giả lập tối thiểu của redis.asyncio: get, set(nx, ex), delete."""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.fail = False

    def _check(self):
        if self.fail:
            raise ConnectionError("redis down")

    async def get(self, key):
        self._check()
        return self.store.get(key)

    async def set(self, key, value, nx=False, ex=None):
        self._check()
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def delete(self, key):
        self._check()
        self.store.pop(key, None)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(zalo_token_store, "get_redis", lambda: fake)
    monkeypatch.setattr(settings, "REDIS_KEY_PREFIX", "medrag_test")
    monkeypatch.setattr(settings, "ZALO_OA_ACCESS_TOKEN", SecretStr(ENV_ACCESS))
    monkeypatch.setattr(settings, "ZALO_OA_REFRESH_TOKEN", SecretStr(ENV_REFRESH))
    monkeypatch.setattr(settings, "ZALO_APP_ID", "app-id")
    monkeypatch.setattr(settings, "ZALO_APP_SECRET", SecretStr("app-secret"))
    monkeypatch.setattr(zalo_token_store, "LOCK_WAIT_INTERVAL_SECONDS", 0)
    return fake


def _stored(fake: FakeRedis) -> TokenRecord | None:
    raw = fake.store.get(zalo_token_store._token_key())
    return TokenRecord.from_json(raw) if raw else None


def _seed(fake: FakeRedis, access: str, refresh: str = "r", expires_at: float = 0.0):
    fake.store[zalo_token_store._token_key()] = TokenRecord(access, refresh, expires_at).to_json()


def _oauth_ok(monkeypatch, access=NEW_ACCESS, refresh=NEW_REFRESH, expires_in=3600):
    mock = AsyncMock(
        return_value=TokenRecord(access, refresh, expires_at=time.time() + expires_in)
    )
    monkeypatch.setattr(zalo_token_store, "_call_oauth_refresh", mock)
    return mock


# ---------------------------------------------------------------------------
# get_access_token
# ---------------------------------------------------------------------------

def test_bootstraps_from_env_when_redis_empty(redis):
    token = asyncio.run(zalo_token_store.get_access_token())

    assert token == ENV_ACCESS
    stored = _stored(redis)
    assert stored.access_token == ENV_ACCESS
    assert stored.refresh_token == ENV_REFRESH


def test_redis_value_wins_over_env(redis):
    _seed(redis, access="redis-access", refresh="redis-refresh")

    token = asyncio.run(zalo_token_store.get_access_token())

    assert token == "redis-access"


def test_missing_env_and_redis_raises_503(redis, monkeypatch):
    monkeypatch.setattr(settings, "ZALO_OA_ACCESS_TOKEN", None)

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(zalo_token_store.get_access_token())

    assert exc.value.status_code == 503


def test_redis_down_falls_back_to_env(redis):
    redis.fail = True

    token = asyncio.run(zalo_token_store.get_access_token())

    assert token == ENV_ACCESS


def test_near_expiry_token_is_refreshed_proactively(redis, monkeypatch):
    leeway = settings.ZALO_TOKEN_REFRESH_LEEWAY_SECONDS
    _seed(redis, access="old-access", refresh="old-refresh", expires_at=time.time() + leeway - 10)
    oauth = _oauth_ok(monkeypatch)

    token = asyncio.run(zalo_token_store.get_access_token())

    assert token == NEW_ACCESS
    oauth.assert_awaited_once_with("old-refresh")


def test_fresh_token_is_not_refreshed(redis, monkeypatch):
    _seed(redis, access="fresh", expires_at=time.time() + 7200)
    oauth = _oauth_ok(monkeypatch)

    assert asyncio.run(zalo_token_store.get_access_token()) == "fresh"
    oauth.assert_not_awaited()


# ---------------------------------------------------------------------------
# refresh_access_token
# ---------------------------------------------------------------------------

def test_refresh_returns_newer_token_without_calling_oauth(redis, monkeypatch):
    _seed(redis, access="already-rotated")
    oauth = _oauth_ok(monkeypatch)

    token = asyncio.run(zalo_token_store.refresh_access_token("stale"))

    assert token == "already-rotated"
    oauth.assert_not_awaited()


def test_refresh_calls_oauth_and_persists_rotated_pair(redis, monkeypatch):
    _seed(redis, access="stale", refresh="old-refresh")
    oauth = _oauth_ok(monkeypatch)

    token = asyncio.run(zalo_token_store.refresh_access_token("stale"))

    assert token == NEW_ACCESS
    oauth.assert_awaited_once_with("old-refresh")
    stored = _stored(redis)
    assert stored.access_token == NEW_ACCESS
    assert stored.refresh_token == NEW_REFRESH


def test_refresh_releases_lock_after_success(redis, monkeypatch):
    _seed(redis, access="stale")
    _oauth_ok(monkeypatch)

    asyncio.run(zalo_token_store.refresh_access_token("stale"))

    assert zalo_token_store._lock_key() not in redis.store


def test_refresh_releases_lock_when_oauth_fails(redis, monkeypatch):
    _seed(redis, access="stale")
    monkeypatch.setattr(
        zalo_token_store,
        "_call_oauth_refresh",
        AsyncMock(side_effect=TransientServiceException("zalo down")),
    )

    with pytest.raises(TransientServiceException):
        asyncio.run(zalo_token_store.refresh_access_token("stale"))

    assert zalo_token_store._lock_key() not in redis.store


def test_refresh_waits_for_other_worker_instead_of_calling_oauth(redis, monkeypatch):
    _seed(redis, access="stale")
    redis.store[zalo_token_store._lock_key()] = "1"  # tiến trình khác đang giữ khóa
    oauth = _oauth_ok(monkeypatch)

    async def other_worker_finishes_after_first_poll():
        original_sleep = asyncio.sleep

        async def fake_sleep(_):
            _seed(redis, access="worker-rotated")
            await original_sleep(0)

        monkeypatch.setattr(zalo_token_store.asyncio, "sleep", fake_sleep)
        return await zalo_token_store.refresh_access_token("stale")

    token = asyncio.run(other_worker_finishes_after_first_poll())

    assert token == "worker-rotated"
    oauth.assert_not_awaited()


def test_refresh_raises_transient_when_lock_holder_never_finishes(redis, monkeypatch):
    _seed(redis, access="stale")
    redis.store[zalo_token_store._lock_key()] = "1"
    oauth = _oauth_ok(monkeypatch)

    with pytest.raises(TransientServiceException):
        asyncio.run(zalo_token_store.refresh_access_token("stale"))

    oauth.assert_not_awaited()


def test_refresh_redis_down_raises_transient(redis):
    redis.fail = True

    with pytest.raises(TransientServiceException):
        asyncio.run(zalo_token_store.refresh_access_token("stale"))


def test_refresh_without_refresh_token_raises_503(redis, monkeypatch):
    _seed(redis, access="stale", refresh="")

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(zalo_token_store.refresh_access_token("stale"))

    assert exc.value.status_code == 503


def test_oauth_error_payload_raises_business_error(redis, monkeypatch):
    class FakeResponse:
        status_code = 200

        def json(self):
            return {"error": -124, "error_name": "invalid_refresh_token"}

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

    with pytest.raises(AppBaseException) as exc:
        asyncio.run(zalo_token_store._call_oauth_refresh("bad-refresh"))

    assert exc.value.status_code == 503
    assert exc.value.retryable is False


def test_oauth_success_parses_token_pair(redis, monkeypatch):
    class FakeResponse:
        status_code = 200

        def json(self):
            return {"access_token": "a2", "refresh_token": "r2", "expires_in": "3600"}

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

    record = asyncio.run(zalo_token_store._call_oauth_refresh("r1"))

    assert record.access_token == "a2"
    assert record.refresh_token == "r2"
    assert record.expires_at > time.time()
