import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass

import httpx

from app.core.exceptions import AppBaseException, TransientServiceException

logger = logging.getLogger(__name__)

TOKEN_KEY_SUFFIX = "zalo:oa_token"
LOCK_KEY_SUFFIX = "zalo:oa_token:refresh_lock"
LOCK_TTL_SECONDS = 30              # Khóa tự hết hạn nếu tiến trình làm mới bị treo
LOCK_WAIT_ATTEMPTS = 10            # Số lần chờ người khác làm mới xong
LOCK_WAIT_INTERVAL_SECONDS = 0.3
OAUTH_REFRESH_PATH = "/v4/oa/access_token"  # [XÁC MINH] endpoint làm mới token OA


def get_redis():
    from app.db.redis_cache import get_redis as get_redis_client

    return get_redis_client()


@dataclass(frozen=True)
class TokenRecord:
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0  # epoch giây; 0 nghĩa là không rõ hạn (token lấy từ .env)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> "TokenRecord":
        return cls(**json.loads(raw))


def _token_key() -> str:
    from app.core.config import settings

    return f"{settings.REDIS_KEY_PREFIX}:{TOKEN_KEY_SUFFIX}"


def _lock_key() -> str:
    from app.core.config import settings

    return f"{settings.REDIS_KEY_PREFIX}:{LOCK_KEY_SUFFIX}"


async def _read_record() -> TokenRecord | None:
    raw = await get_redis().get(_token_key())
    return TokenRecord.from_json(raw) if raw else None


async def _write_record(record: TokenRecord) -> None:
    await get_redis().set(_token_key(), record.to_json())


def _bootstrap_record() -> TokenRecord:
    """Lấy token ban đầu từ .env. Chỉ dùng khi Redis chưa có token."""
    from app.core.config import settings

    if settings.ZALO_OA_ACCESS_TOKEN is None:
        raise AppBaseException("Chưa cấu hình token Zalo OA.", status_code=503)
    refresh = settings.ZALO_OA_REFRESH_TOKEN.get_secret_value() if settings.ZALO_OA_REFRESH_TOKEN else ""
    return TokenRecord(
        access_token=settings.ZALO_OA_ACCESS_TOKEN.get_secret_value(),
        refresh_token=refresh,
        expires_at=0.0,
    )


async def get_access_token() -> str:
    """Đọc access token từ Redis. Chưa có thì bootstrap từ .env. Redis lỗi thì dùng .env (fail-open)."""
    try:
        record = await _read_record()
    except Exception as exc:  # noqa: BLE001 - Redis là kho chính nhưng không được chặn gửi tin
        logger.warning("Redis lỗi khi đọc token Zalo, dùng token từ .env: %s", exc)
        return _bootstrap_record().access_token

    if record is None:
        record = _bootstrap_record()
        try:
            # SET NX: nếu tiến trình khác vừa bootstrap thì giữ bản của họ
            await get_redis().set(_token_key(), record.to_json(), nx=True)
            record = await _read_record() or record
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không ghi được token bootstrap vào Redis: %s", exc)

    from app.core.config import settings

    leeway = settings.ZALO_TOKEN_REFRESH_LEEWAY_SECONDS
    if record.expires_at > 0 and time.time() >= record.expires_at - leeway:
        return await refresh_access_token(record.access_token)
    return record.access_token


async def refresh_access_token(stale_token: str) -> str:
    """Làm mới token có khóa Redis (SET NX).

    - Nếu Redis đã có token khác stale_token thì trả về luôn (đã có người làm mới).
    - Nếu khóa đang do tiến trình khác giữ thì chờ kết quả của họ.
    - Ngược lại gọi OAuth của Zalo, lưu cặp token mới (refresh token có thể đã xoay vòng).
    """
    redis = get_redis()
    try:
        current = await _read_record()
        if current is not None and current.access_token != stale_token:
            return current.access_token

        if not await redis.set(_lock_key(), "1", nx=True, ex=LOCK_TTL_SECONDS):
            return await _wait_for_other_refresh(stale_token)

        try:
            # Đọc lại sau khi giữ khóa: có thể vừa có tiến trình khác hoàn tất
            current = await _read_record()
            if current is not None and current.access_token != stale_token:
                return current.access_token

            base = current or _bootstrap_record()
            new_record = await _call_oauth_refresh(base.refresh_token)
            await _write_record(new_record)
            logger.info("Đã làm mới token Zalo OA")
            return new_record.access_token
        finally:
            await redis.delete(_lock_key())
    except AppBaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Không làm mới được token Zalo OA")
        raise TransientServiceException("Không làm mới được token Zalo, vui lòng thử lại.") from exc


async def _wait_for_other_refresh(stale_token: str) -> str:
    for _ in range(LOCK_WAIT_ATTEMPTS):
        await asyncio.sleep(LOCK_WAIT_INTERVAL_SECONDS)
        current = await _read_record()
        if current is not None and current.access_token != stale_token:
            return current.access_token
    raise TransientServiceException("Đang làm mới token Zalo, vui lòng thử lại.")


async def _call_oauth_refresh(refresh_token: str) -> TokenRecord:
    """Gọi OAuth Zalo để đổi refresh token lấy cặp token mới [XÁC MINH tên trường response]."""
    from app.core.config import settings

    if not refresh_token:
        raise AppBaseException("Thiếu refresh token Zalo OA.", status_code=503)
    if settings.ZALO_APP_ID is None or settings.ZALO_APP_SECRET is None:
        raise AppBaseException("Thiếu ZALO_APP_ID hoặc ZALO_APP_SECRET để làm mới token.", status_code=503)

    async with httpx.AsyncClient(timeout=settings.ZALO_REQUEST_TIMEOUT) as client:
        response = await client.post(
            f"{settings.ZALO_OAUTH_BASE_URL}{OAUTH_REFRESH_PATH}",
            headers={"secret_key": settings.ZALO_APP_SECRET.get_secret_value()},
            data={
                "app_id": settings.ZALO_APP_ID,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
        )

    if response.status_code == 429 or response.status_code >= 500:
        raise TransientServiceException("Zalo OAuth đang tạm thời không khả dụng.")

    try:
        body = response.json()
    except ValueError as exc:
        raise TransientServiceException("Phản hồi Zalo OAuth không phải JSON hợp lệ.") from exc

    if response.status_code != 200 or body.get("error", 0) not in (0, None):
        raise AppBaseException("Zalo từ chối làm mới token, cần cấp lại token OA.", status_code=503)

    access_token = body.get("access_token")
    new_refresh = body.get("refresh_token")
    if not access_token or not new_refresh:
        raise AppBaseException("Phản hồi làm mới token Zalo thiếu trường bắt buộc.", status_code=503)

    expires_in = int(body.get("expires_in") or 0)
    return TokenRecord(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_at=time.time() + expires_in if expires_in > 0 else 0.0,
    )
