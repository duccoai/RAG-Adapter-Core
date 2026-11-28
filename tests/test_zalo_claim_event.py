import asyncio

from app.core.config import settings
from app.services import zalo_service


class FakeRedis:
    """Bản giả lập tối thiểu: set(nx=True, ex=...) trả True khi khóa mới, None khi đã tồn tại."""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.fail = False

    async def set(self, key, value, nx=False, ex=None):
        if self.fail:
            raise ConnectionError("redis down")
        if nx and key in self.store:
            return None
        self.store[key] = value
        self.ttls[key] = ex
        return True


def _patch_redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(zalo_service, "get_redis", lambda: fake)
    monkeypatch.setattr(settings, "REDIS_KEY_PREFIX", "medrag_test")
    monkeypatch.setattr(settings, "ZALO_EVENT_DEDUP_TTL_SECONDS", 3600)
    return fake


def test_first_claim_returns_true(monkeypatch):
    _patch_redis(monkeypatch)

    assert asyncio.run(zalo_service.claim_event("msg-1")) is True


def test_second_claim_of_same_msg_id_returns_false(monkeypatch):
    _patch_redis(monkeypatch)

    async def scenario():
        first = await zalo_service.claim_event("msg-1")
        second = await zalo_service.claim_event("msg-1")
        return first, second

    assert asyncio.run(scenario()) == (True, False)


def test_different_msg_ids_are_independent(monkeypatch):
    _patch_redis(monkeypatch)

    async def scenario():
        return [await zalo_service.claim_event(m) for m in ("msg-1", "msg-2", "msg-1")]

    assert asyncio.run(scenario()) == [True, True, False]


def test_key_uses_prefix_and_msg_id_with_ttl(monkeypatch):
    fake = _patch_redis(monkeypatch)

    asyncio.run(zalo_service.claim_event("msg-1"))

    assert list(fake.store) == ["medrag_test:zalo:event:msg-1"]
    assert fake.ttls["medrag_test:zalo:event:msg-1"] == 3600


def test_redis_failure_fails_open(monkeypatch):
    fake = _patch_redis(monkeypatch)
    fake.fail = True

    assert asyncio.run(zalo_service.claim_event("msg-1")) is True
