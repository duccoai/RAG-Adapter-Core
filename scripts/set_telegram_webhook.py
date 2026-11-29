"""Đăng ký webhook Telegram một lần qua Bot API (setWebhook).

Cách dùng (có thể chạy từ bất kỳ thư mục nào):
    python scripts/set_telegram_webhook.py https://your-domain.example/api/v1/telegram/webhook

Yêu cầu: TELEGRAM_BOT_TOKEN và TELEGRAM_WEBHOOK_SECRET đã có trong .env.
Mã thoát: 0 khi Telegram chấp nhận, 1 khi Telegram từ chối hoặc lỗi kết nối, 2 khi sai tham số/cấu hình.
"""

import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx

# Đưa thư mục gốc repo vào sys.path để import được package app khi chạy trực tiếp file
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402

SET_WEBHOOK_METHOD = "setWebhook"
# Khớp ràng buộc của Telegram cho secret_token: 1-256 ký tự [A-Za-z0-9_-]
SECRET_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,256}")
ALLOWED_UPDATES = ["message"]
USAGE = "Cách dùng: python scripts/set_telegram_webhook.py <URL-HTTPS-công-khai>"


def validate_public_url(raw_url: str) -> str | None:
    """Trả về thông báo lỗi nếu URL không hợp lệ, None nếu hợp lệ. Telegram chỉ nhận HTTPS."""
    parsed = urlparse(raw_url)
    if parsed.scheme != "https" or not parsed.netloc:
        return "URL phải bắt đầu bằng https:// và có tên miền công khai."
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(USAGE)
        return 2

    public_url = argv[1].strip()
    url_error = validate_public_url(public_url)
    if url_error:
        print(f"Lỗi: {url_error}")
        return 2

    bot_token = settings.TELEGRAM_BOT_TOKEN.get_secret_value().strip() if settings.TELEGRAM_BOT_TOKEN else ""
    if not bot_token:
        print("Lỗi: chưa cấu hình TELEGRAM_BOT_TOKEN trong .env.")
        return 2

    if settings.TELEGRAM_WEBHOOK_SECRET is None:
        print("Lỗi: chưa cấu hình TELEGRAM_WEBHOOK_SECRET trong .env.")
        return 2
    secret_token = settings.TELEGRAM_WEBHOOK_SECRET.get_secret_value()
    if not SECRET_TOKEN_PATTERN.fullmatch(secret_token):
        print("Lỗi: TELEGRAM_WEBHOOK_SECRET phải dài 1-256 ký tự, chỉ gồm chữ, số, '_' hoặc '-'.")
        return 2

    # URL chứa token bot nên không được in ra màn hình hoặc đưa vào thông báo lỗi
    api_url = f"{settings.TELEGRAM_API_BASE_URL}/bot{bot_token}/{SET_WEBHOOK_METHOD}"
    payload = {
        "url": public_url,
        "secret_token": secret_token,
        "allowed_updates": ALLOWED_UPDATES,
    }

    try:
        with httpx.Client(timeout=settings.TELEGRAM_REQUEST_TIMEOUT) as client:
            response = client.post(api_url, json=payload)
    except httpx.HTTPError as exc:
        print(f"Lỗi: không kết nối được Telegram Bot API ({type(exc).__name__}).")
        return 1

    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}

    if response.status_code == 200 and body.get("ok") is True:
        print(f"Đã đăng ký webhook: {public_url}")
        print(f"Phản hồi từ Telegram: {body.get('description', 'không có mô tả')}")
        return 0

    print(
        f"Telegram từ chối đăng ký webhook (HTTP {response.status_code}): "
        f"{body.get('description', 'không rõ lý do')}"
    )
    return 1


if __name__ == "__main__":
    # Console Windows mặc định cp1252 không in được tiếng Việt, ép stdout sang UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv))
