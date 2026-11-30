import hmac

from fastapi import Header

from app.core.config import settings
from app.core.exceptions import AppBaseException


async def require_api_key(x_api_key: str | None = Header(default=None)):
    expected = settings.CHAT_API_KEY
    if expected is None or not expected.get_secret_value():
        raise AppBaseException("API chưa cấu hình khóa.", status_code=503)
    if not hmac.compare_digest(
        (x_api_key or "").encode(), expected.get_secret_value().encode()
    ):
        raise AppBaseException("API key không hợp lệ.", status_code=401)
