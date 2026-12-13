# Hướng dẫn triển khai kênh Telegram (Webhook) theo mô hình Decoupled / Multi-channel Adapter

> Trạng thái: **Bản thiết kế, chưa triển khai.** Tài liệu dựa trên việc đọc mã nguồn hiện tại. Các mục đánh dấu `[XÁC MINH]` cần kiểm tra lại với tài liệu chính thức trước khi code.

---

## 1. Bối cảnh và mục tiêu

- Kênh Zalo OA đang bị chặn ở bước lấy access token, nên luồng tư vấn RAG hiện không thể đưa vào sử dụng thực tế.
- Mục tiêu: tách phần **nghiệp vụ** (truy xuất RAG, nhớ hội thoại, cache, định dạng câu trả lời) khỏi phần **giao tiếp với từng nền tảng** (Zalo, Telegram). Thêm Telegram như một kênh mới mà không sửa logic lõi.
- Tận dụng lại: `answer_with_memory`, `format_zalo_reply` (tách thành `split_text` và `result_to_text` trong `app/channels/formatting.py`), `claim_event` (thay bằng `claim_inbound`, dùng chung cho mọi kênh), `REDIS_KEY_PREFIX`, `AppBaseException`, `TransientServiceException`.

### 1.1 Hiện trạng mã nguồn (đã đọc)

| File | Vai trò hiện tại | Ràng buộc gây khó khi thêm kênh |
|---|---|---|
| [api/v1/zalo.py](api/v1/zalo.py) | Nhận webhook, xác minh chữ ký, lọc sự kiện `user_send_text`, đẩy vào BackgroundTasks | Logic xác minh và parse nằm chung endpoint |
| [app/services/zalo_webhook_handler.py](app/services/zalo_webhook_handler.py) | Dedup, validate độ dài, gọi RAG, chia tin, gửi | Gắn cứng `ZaloWebhookEvent` và `send_text` của Zalo |
| [app/services/zalo_service.py](app/services/zalo_service.py) | HTTP client Zalo, `claim_event` (dedup), `send_text` | `claim_event` là hàm dùng chung nhưng đặt trong module Zalo |
| [app/services/zalo_token_store.py](app/services/zalo_token_store.py) | Lưu/làm mới token OA trong Redis | Chỉ phục vụ Zalo, Telegram không cần |
| [app/services/zalo_message.py](app/services/zalo_message.py) | `split_text`, `format_zalo_reply(limit=...)`, `FALLBACK_TEXT`, `HINT_TEXT` | Tên gắn với Zalo nhưng logic thì không |
| [app/core/config.py](app/core/config.py) | Cấu hình phẳng, toàn bộ khóa `ZALO_*` | Chưa có cấu hình theo kênh |
| [app/core/security.py](app/core/security.py) | `verify_zalo_signature` | Đúng cho Zalo, không dùng cho Telegram |
| [app/main.py](app/main.py) | Đăng ký router, lifespan đóng `close_zalo_client` | Cần đóng thêm HTTP client của Telegram |

---

## 2. Kiến trúc đích

### 2.1 Sơ đồ thành phần

```mermaid
flowchart LR
    ZP[Zalo OA webhook] --> ZE["/api/v1/zalo/webhook"]
    TP[Telegram Bot webhook] --> TE["/api/v1/telegram/webhook"]
    ZE --> ZA[ZaloAdapter]
    TE --> TA[TelegramAdapter]
    ZA --> D[InboundDispatcher]
    TA --> D
    D --> DD[(Redis: dedup theo kênh)]
    D --> RAG[answer_with_memory]
    RAG --> F["result_to_text + split_text"]
    F --> SEND{{adapter.send_text}}
    SEND -->|Zalo| ZAPI[Zalo OpenAPI]
    SEND -->|Telegram| TAPI[Telegram Bot API]
```

### 2.2 Cấu trúc thư mục đề xuất

```text
app/
  channels/
    __init__.py
    base.py              # Protocol ChannelAdapter, dataclass InboundMessage
    registry.py          # Đăng ký và tra cứu adapter theo tên kênh
    formatting.py        # split_text, result_to_text dùng chung (tách từ zalo_message.py)
    messages.py          # FALLBACK_TEXT, HINT_TEXT dùng chung (tách từ zalo_message.py)
    zalo/
      __init__.py
      adapter.py         # ZaloAdapter: bọc logic đang có
      client.py          # Chuyển nội dung zalo_service.py sang đây
      token_store.py     # Chuyển zalo_token_store.py sang đây
      schemas.py         # Chuyển schemas/zalo.py sang đây
      security.py        # Chuyển verify_zalo_signature sang đây
    telegram/
      __init__.py
      adapter.py         # TelegramAdapter
      client.py          # httpx client gọi Telegram Bot API
      schemas.py         # Pydantic model cho Update
      security.py        # So sánh secret token header
  services/
    inbound_dispatcher.py  # Luồng dùng chung: dedup -> validate -> RAG -> format -> send
api/
  v1/
    telegram.py          # Router POST /telegram/webhook
    zalo.py              # Giữ endpoint, chuyển sang dùng ZaloAdapter
tests/
  test_channel_dispatcher.py
  test_zalo_adapter.py
  test_zalo_webhook.py   # Đã có, cập nhật theo luồng ZaloAdapter
  test_telegram_adapter.py
  test_telegram_webhook.py
```

**Nguyên tắc:** chỉ `channels/<kênh>/`, `api/v1/<kênh>.py` và `channels/registry.py` được biết định dạng payload của nền tảng đó. `services/inbound_dispatcher.py` và RAG không import bất kỳ thứ gì của kênh cụ thể.

**Ngoại lệ tạm thời:** `app/services/zalo_service.py` và `zalo_token_store.py` vẫn nằm trong `services/` cho đến khi nhánh `refactor/zalo-channel-layout` chuyển đi (mục 11.3.4).

### 2.3 Giao diện lõi

```python
# app/channels/base.py
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Protocol


@dataclass(frozen=True)
class InboundMessage:
    channel: str            # "zalo" | "telegram"
    sender_id: str          # Zalo: user_id; Telegram: chat.id (dạng chuỗi)
    message_id: str         # Dùng cho dedup; Telegram: update_id
    text: str | None
    received_at: datetime


class ChannelAdapter(Protocol):
    name: str               # Khóa định danh kênh, dùng làm tiền tố Redis
    max_message_chars: int  # Giới hạn một tin gửi đi của nền tảng
    dedup_ttl_seconds: int  # Thời gian nhớ message_id để chống trả lời trùng

    def verify_request(self, raw_body: bytes, headers: Mapping[str, str]) -> bool: ...

    def parse_update(self, raw_body: bytes) -> InboundMessage | None:
        """Trả None nếu không phải tin nhắn từ người dùng (cập nhật trạng thái, tin từ bot, chat nhóm).
        Tin không có text (ảnh, sticker) vẫn trả InboundMessage với text=None."""
        ...

    async def send_text(self, recipient_id: str, text: str) -> None: ...
```

- `verify_request` trả `bool` để endpoint quyết định mã HTTP.
- `parse_update` trả `None` cho sự kiện bỏ qua. Ảnh và sticker trả `InboundMessage` với `text=None` để người dùng nhận `HINT_TEXT`, nhất quán với Zalo. Endpoint luôn trả 200 cho sự kiện đã xác thực để nền tảng không gửi lại.

---

## 3. Triển khai kênh Telegram

### 3.1 Cơ chế Telegram cần biết

| Hạng mục | Quy định Telegram Bot API | Hệ quả thiết kế |
|---|---|---|
| Đăng ký webhook | `setWebhook` với `url`, `secret_token`, `allowed_updates=["message"]` `[XÁC MINH]` | Có script đăng ký một lần, không làm trong request |
| Xác thực | Telegram gửi header `X-Telegram-Bot-Api-Secret-Token` bằng đúng `secret_token` | Không có chữ ký HMAC(payload) như Zalo, chỉ so sánh chuỗi hằng thời gian |
| Định dạng cập nhật | Trường `update_id` (int), `message.message_id`, `message.from.id`, `message.chat.id`, `message.text` | Dedup theo `update_id`, trả lời theo `chat.id` |
| Gửi tin | `POST https://api.telegram.org/bot<TOKEN>/sendMessage` với `chat_id`, `text` | Không có refresh token, token bot không hết hạn |
| Giới hạn độ dài | 4096 ký tự sau khi parse | `max_message_chars = 4096`, dùng `split_text` có sẵn |
| Retry | Telegram gửi lại nếu phản hồi không phải 2xx | Phải trả 200 nhanh, xử lý RAG trong BackgroundTasks |
| Parse mode | Mặc định plain text | Không dùng `parse_mode`, tránh lỗi escape Markdown từ nội dung LLM |
| Tốc độ | Khoảng 30 tin/giây toàn bot, ít hơn cho cùng một chat `[XÁC MINH]` | Gửi tuần tự. Chưa có độ trễ giữa các đoạn, sẽ thêm khi gặp 429 thực tế |
| Chat nhóm | `chat.id` âm với nhóm, `from.id` là người gửi | Phase 1 chỉ xử lý `chat.type == "private"` |

### 3.2 Cấu hình (.env và config.py)

Thêm vào [app/core/config.py](app/core/config.py), trong khối riêng:

```python
# Telegram Bot
TELEGRAM_ENABLED: bool = False
TELEGRAM_BOT_TOKEN: SecretStr | None = Field(default=None, description="Token từ @BotFather")
TELEGRAM_WEBHOOK_SECRET: SecretStr | None = Field(default=None, description="Chuỗi 1-256 ký tự [A-Za-z0-9_-], khớp với secret_token khi setWebhook")
TELEGRAM_API_BASE_URL: str = "https://api.telegram.org"
TELEGRAM_REQUEST_TIMEOUT: float = 5.0
TELEGRAM_REPLY_MAX_CHARS: int = 4000        # Dưới 4096 để chừa khoảng trống khi đếm ký tự
TELEGRAM_EVENT_DEDUP_TTL_SECONDS: int = 3600
```

Thêm vào `.env.example`:

```dotenv
TELEGRAM_ENABLED=false
TELEGRAM_BOT_TOKEN=
TELEGRAM_WEBHOOK_SECRET=
```

**Lưu ý:** không ghi token thật vào `.env.example`. Giữ `.env` trong `.gitignore`.

### 3.3 Schema nhận cập nhật

```python
# app/channels/telegram/schemas.py
from pydantic import BaseModel, ConfigDict, Field


class TelegramUser(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int
    is_bot: bool = False


class TelegramChat(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int
    type: str                       # "private" | "group" | "supergroup" | "channel"


class TelegramMessage(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    message_id: int
    sender: TelegramUser | None = Field(default=None, alias="from")
    chat: TelegramChat
    text: str | None = None


class TelegramUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    update_id: int
    message: TelegramMessage | None = None
```

Alias `from` là từ khóa Python nên bắt buộc dùng `Field(alias="from")`.

### 3.4 Xác thực secret token

```python
# app/channels/telegram/security.py
import hmac

TELEGRAM_SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def verify_telegram_secret(header_value: str | None, expected: str) -> bool:
    if not header_value or not expected:
        return False
    return hmac.compare_digest(header_value.encode(), expected.encode())
```

### 3.5 TelegramAdapter

```python
# app/channels/telegram/adapter.py (phác thảo)
from datetime import datetime, timezone
from typing import Mapping

from app.channels.base import InboundMessage
from app.channels.telegram.schemas import TelegramUpdate
from app.channels.telegram.security import TELEGRAM_SECRET_HEADER, verify_telegram_secret
from app.channels.telegram import client as tg_client
from app.core.config import settings


class TelegramAdapter:
    name = "telegram"
    max_message_chars = settings.TELEGRAM_REPLY_MAX_CHARS
    dedup_ttl_seconds = settings.TELEGRAM_EVENT_DEDUP_TTL_SECONDS

    def verify_request(self, raw_body: bytes, headers: Mapping[str, str]) -> bool:
        expected = settings.TELEGRAM_WEBHOOK_SECRET.get_secret_value() if settings.TELEGRAM_WEBHOOK_SECRET else ""
        return verify_telegram_secret(headers.get(TELEGRAM_SECRET_HEADER), expected)

    def parse_update(self, raw_body: bytes) -> InboundMessage | None:
        update = TelegramUpdate.model_validate_json(raw_body)
        msg = update.message
        if msg is None or msg.chat.type != "private" or msg.sender is None or msg.sender.is_bot:
            return None
        return InboundMessage(
            channel=self.name,
            sender_id=str(msg.chat.id),
            message_id=str(update.update_id),
            text=msg.text,
            received_at=datetime.now(timezone.utc),
        )

    async def send_text(self, recipient_id: str, text: str) -> None:
        await tg_client.send_message(chat_id=int(recipient_id), text=text)
```

`parse_update` có thể ném `pydantic.ValidationError`. Endpoint phải bắt lỗi này và trả 400, giống cách [api/v1/zalo.py](api/v1/zalo.py) đang làm.

### 3.6 Client gọi Telegram Bot API

```python
# app/channels/telegram/client.py (phác thảo)
import httpx

from app.core.config import settings
from app.core.exceptions import AppBaseException, TransientServiceException

_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=settings.TELEGRAM_REQUEST_TIMEOUT)
    return _http_client


async def close_telegram_client() -> None:
    global _http_client
    if _http_client is not None:
        await _http_client.aclose()
        _http_client = None


async def send_message(chat_id: int, text: str) -> None:
    token = settings.TELEGRAM_BOT_TOKEN.get_secret_value() if settings.TELEGRAM_BOT_TOKEN else ""
    if not token:
        raise AppBaseException("Chưa cấu hình TELEGRAM_BOT_TOKEN.", status_code=503)

    url = f"{settings.TELEGRAM_API_BASE_URL}/bot{token}/sendMessage"  # [XÁC MINH] disable_web_page_preview có thể đã thay bằng link_preview_options
    try:
        response = await _get_http_client().post(
            url, json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        )
    except httpx.HTTPError as exc:
        raise TransientServiceException("Không kết nối được tới Telegram Bot API.") from exc

    if response.status_code == 429 or response.status_code >= 500:
        raise TransientServiceException("Telegram Bot API đang tạm thời không khả dụng.")

    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code != 200 or not isinstance(body, dict) or not body.get("ok"):
        raise AppBaseException(f"Gửi tin Telegram thất bại (HTTP {response.status_code}).", status_code=503)
```

**Bảo mật log:** URL chứa token bot. Không log `url`, chỉ log `chat_id` và `status_code`. Nếu có exception từ httpx, cần lọc để token không lộ ra log.

Thêm `close_telegram_client()` vào lifespan trong [app/main.py](app/main.py), cạnh `close_zalo_client()`.

### 3.7 Router Telegram

```python
# api/v1/telegram.py (phác thảo)
import logging

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import ValidationError

from app.channels.registry import get_adapter
from app.core.config import settings
from app.core.exceptions import AppBaseException
from app.services.inbound_dispatcher import handle_inbound

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/telegram", tags=["Telegram"])


@router.post("/webhook", summary="Nhận cập nhật webhook từ Telegram Bot")
async def telegram_webhook(request: Request, background_tasks: BackgroundTasks):
    if not settings.TELEGRAM_ENABLED:
        raise AppBaseException("Kênh Telegram chưa bật.", status_code=503)

    adapter = get_adapter("telegram")
    raw_body = await request.body()

    if not adapter.verify_request(raw_body, request.headers):
        logger.warning("Webhook Telegram sai secret token")
        raise AppBaseException("Secret token không hợp lệ.", status_code=403)

    try:
        message = adapter.parse_update(raw_body)
    except (ValueError, ValidationError) as exc:
        raise AppBaseException("Payload Telegram không hợp lệ.", status_code=400) from exc

    if message is None:
        return {"success": True, "ignored": True}

    background_tasks.add_task(handle_inbound, message, adapter)
    return {"success": True, "ignored": False}
```

Lưu ý: `request.headers` là `Headers` của Starlette, đã hỗ trợ `.get()` không phân biệt hoa thường. Adapter nhận `Mapping[str, str]` nên tương thích.

---

## 4. Luồng xử lý dùng chung

### 4.1 InboundDispatcher

Đây là bản tổng quát của [app/services/zalo_webhook_handler.py](app/services/zalo_webhook_handler.py). Logic nghiệp vụ được giữ nguyên, chỉ thay đổi đầu vào là đối tượng `InboundMessage` và TTL dedup lấy từ adapter.

```python
# app/services/inbound_dispatcher.py (phác thảo)
import logging

from app.channels.base import ChannelAdapter, InboundMessage
from app.channels.formatting import result_to_text, split_text
from app.channels.messages import FALLBACK_TEXT, HINT_TEXT
from app.core.config import settings
from app.db.redis_cache import get_redis
from app.services.chat_memory_service import answer_with_memory

logger = logging.getLogger(__name__)
TEXT_MIN_CHARS = 2
TEXT_MAX_CHARS = 1000


def _dedup_key(channel: str, message_id: str) -> str:
    return f"{settings.REDIS_KEY_PREFIX}:channel:{channel}:event:{message_id}"


async def claim_inbound(channel: str, message_id: str, ttl: int) -> bool:
    """Fail-open như claim_event hiện tại: Redis lỗi thì coi là sự kiện mới."""
    try:
        claimed = await get_redis().set(_dedup_key(channel, message_id), "1", nx=True, ex=ttl)
    except Exception:  # noqa: BLE001
        logger.warning("Không kiểm tra được dedup kênh=%s id=%s", channel, message_id)
        return True
    return bool(claimed)


def _memory_user_id(message: InboundMessage) -> str:
    # Zalo giữ nguyên ID cũ để không mất lịch sử; kênh mới có tiền tố để tránh đụng ID
    return message.sender_id if message.channel == "zalo" else f"{message.channel}:{message.sender_id}"


async def handle_inbound(message: InboundMessage, adapter: ChannelAdapter) -> None:
    """Chạy trong BackgroundTasks. Không được ném lỗi ra ngoài."""
    if not await claim_inbound(message.channel, message.message_id, adapter.dedup_ttl_seconds):
        logger.info("Bỏ qua sự kiện trùng kênh=%s id=%s", message.channel, message.message_id)
        return

    text = (message.text or "").strip()
    if not (TEXT_MIN_CHARS <= len(text) <= TEXT_MAX_CHARS):
        await _safe_send(adapter, message.sender_id, HINT_TEXT)
        return

    try:
        result = await answer_with_memory(user_id=_memory_user_id(message), message=text)
        chunks = split_text(result_to_text(result), adapter.max_message_chars)
    except Exception:  # noqa: BLE001
        logger.exception("Lỗi RAG kênh=%s sender=%s", message.channel, message.sender_id)
        chunks = [FALLBACK_TEXT]

    for chunk in chunks:
        await _safe_send(adapter, message.sender_id, chunk)


async def _safe_send(adapter: ChannelAdapter, recipient_id: str, text: str) -> None:
    try:
        await adapter.send_text(recipient_id, text)
    except Exception:  # noqa: BLE001
        logger.exception("Không gửi được tin kênh=%s recipient=%s", adapter.name, recipient_id)
```

`result_to_text` là hàm thuần chuyển `MedicalResponseSchema` thành chuỗi có nhãn liều và nguồn, bằng `"\n\n".join(_build_sections(result))` từ [app/services/zalo_message.py](app/services/zalo_message.py). Đưa vào `app/channels/formatting.py` để mọi kênh dùng chung. Sau migration, `format_zalo_reply(result, limit)` tương đương `split_text(result_to_text(result), limit)`.

### 4.2 Điểm cần chú ý (đã đối chiếu mã nguồn)

- **Dedup:** key đổi từ `medrag:zalo:event:<msg_id>` sang `medrag:channel:zalo:event:<id>`. Khóa cũ hết hạn sau `ZALO_EVENT_DEDUP_TTL_SECONDS`. Trong thời gian đó Zalo có thể trả lời trùng tin đang được retry, xem mục 11.3.3.
- **Bộ nhớ hội thoại:** `load_history` và `append_turn` đều dùng khóa `medrag:memory:<user_id>` ([app/services/chat_memory.py](app/services/chat_memory.py), dòng 10-11). Với Telegram, `user_id` là `telegram:<chat_id>` nên không trùng khóa Zalo.
- **Cache câu trả lời:** `_cache_key(query, category, top_k)` ([app/services/chat_memory_service.py](app/services/chat_memory_service.py), dòng 13-16) không chứa `user_id`, nên cache đang dùng chung giữa mọi kênh. Cache chỉ đọc và ghi khi không có lịch sử hội thoại (`if not history`), nên câu hỏi trong phiên có ngữ cảnh luôn gọi RAG. Xem mục 11.7.
- **Từ chối tin không phải chữ:** Telegram gửi sticker, ảnh, voice với `text = None`. `parse_update` trả `InboundMessage` với `text=None` và `handle_inbound` sẽ gửi `HINT_TEXT`. Đây là hành vi nhất quán với Zalo.

---

## 5. Thay đổi cho Zalo (migration không gián đoạn)

Làm theo từng bước nhỏ, mỗi bước có thể chạy và kiểm thử độc lập. Chi tiết commit nằm ở mục 11.

| Bước | Nội dung | Nhánh (mục 11.2) | Rủi ro |
|---|---|---|---|
| 1 | Tạo `app/channels/` và `inbound_dispatcher.py`, chưa đổi hành vi Zalo | `refactor/channel-core` | Thấp |
| 2 | Sửa các lỗi nhỏ ở mục 5.1 | `fix/zalo-webhook-security-cleanup` | Thấp |
| 3 | Viết `ZaloAdapter`, đổi [api/v1/zalo.py](api/v1/zalo.py) dùng adapter và `handle_inbound`, xóa `zalo_webhook_handler.py`, chuyển dedup sang `claim_inbound` | `refactor/zalo-channel-adapter` | Trung bình, cần test webhook Zalo |
| 4 | Di chuyển `zalo_token_store.py`, `zalo_service.py`, schemas, security vào `app/channels/zalo/` (làm sau cùng) | `refactor/zalo-channel-layout` | Thấp về logic, nhiều import cần sửa |

Nhánh Telegram (`feat/telegram-channel`) chỉ phụ thuộc bước 1, nên chạy song song với bước 3 và 4.

### 5.1 Lỗi nhỏ phát hiện khi đọc mã (nên sửa cùng đợt)

1. [app/core/security.py](app/core/security.py), dòng 34: `ts = int(timestamp)` là dòng thừa, nằm ngoài khối `try` ở dòng 28-31. Dòng 29 đã parse an toàn, nên dòng 34 cần xóa. Xử lý ở commit 1 của nhánh `fix/zalo-webhook-security-cleanup`.
2. [api/v1/zalo.py](api/v1/zalo.py), dòng 28: comment `# hoặc ZALO_APP_SECRET, theo kết quả xác minh` cho thấy chưa xác định đúng khóa xác thực. Cần chốt trước khi bắt đầu nhánh `refactor/zalo-channel-adapter`, vì nhánh này thay đúng dòng đó.
3. [app/services/zalo_token_store.py](app/services/zalo_token_store.py), hàm `_call_oauth_refresh` (dòng 155): `response.json()` không có `try`. Nếu Zalo trả HTML, lỗi sẽ rơi vào `except Exception` và thành `TransientServiceException`, không sai nhưng khó chẩn đoán. Xử lý ở commit 2 của nhánh `fix/zalo-webhook-security-cleanup`.
4. [app/services/zalo_message.py](app/services/zalo_message.py) đang chứa `split_text`, `FALLBACK_TEXT`, `HINT_TEXT`, tên file gắn với Zalo nhưng được dùng chung. Xử lý ở commit 2 và 3 của nhánh `refactor/channel-core`.

---

## 6. Đăng ký webhook Telegram

### 6.1 Yêu cầu hạ tầng

- Telegram chỉ gọi webhook qua **HTTPS** có chứng chỉ hợp lệ, cổng `443`, `80`, `88` hoặc `8443`. `[XÁC MINH]`
- Môi trường dev: dùng tunnel như ngrok hoặc cloudflared để có URL HTTPS công khai trỏ về `localhost:8000`.
- Production: reverse proxy (Nginx, Caddy) hoặc nền tảng có sẵn TLS.

### 6.2 Lệnh đăng ký

Không gọi `setWebhook` tự động trong lúc khởi động app, vì mỗi lần khởi động sẽ ghi đè cấu hình. Đăng ký bằng script riêng, chạy một lần khi URL thay đổi:

```python
# scripts/set_telegram_webhook.py (phác thảo)
# Cách dùng: python scripts/set_telegram_webhook.py https://<domain>/api/v1/telegram/webhook
import sys

import httpx

from app.core.config import settings


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Thiếu URL công khai. Ví dụ: python scripts/set_telegram_webhook.py https://<domain>/api/v1/telegram/webhook")
    if settings.TELEGRAM_BOT_TOKEN is None or settings.TELEGRAM_WEBHOOK_SECRET is None:
        raise SystemExit("Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_WEBHOOK_SECRET trong .env")

    token = settings.TELEGRAM_BOT_TOKEN.get_secret_value()
    secret = settings.TELEGRAM_WEBHOOK_SECRET.get_secret_value()
    response = httpx.post(
        f"{settings.TELEGRAM_API_BASE_URL}/bot{token}/setWebhook",
        json={
            "url": sys.argv[1],
            "secret_token": secret,
            "allowed_updates": ["message"],
            "drop_pending_updates": True,
        },
        timeout=10,
    )
    print(response.status_code, response.json())


if __name__ == "__main__":
    main()
```

Kiểm tra trạng thái bằng `getWebhookInfo`, xem trường `last_error_message` nếu tin không tới.

---

## 7. Kiểm thử

### 7.1 Ma trận test

| Nhóm | Test | Mục tiêu |
|---|---|---|
| Security | secret đúng, sai, thiếu header, `TELEGRAM_WEBHOOK_SECRET` chưa cấu hình | Trả 403 khi sai, không bao giờ cho qua khi cấu hình rỗng |
| Parse | update có text, không có message, từ bot, chat nhóm, sticker (text=None) | Trả `None` hoặc `InboundMessage` đúng |
| Dispatcher | trùng `update_id`, text quá ngắn, text quá dài, RAG lỗi, gửi lỗi | Dedup đúng, gửi FALLBACK khi RAG lỗi, không ném lỗi ra ngoài |
| Chia tin | câu trả lời > 4000 ký tự | Mọi đoạn <= `TELEGRAM_REPLY_MAX_CHARS` |
| Memory | `sender_id` Telegram không đụng khóa Zalo | `_memory_user_id` có tiền tố `telegram:` |
| Client | 200 ok, 429, 500, timeout, `ok=false`, body không phải JSON | Đúng loại exception |
| Endpoint | `TELEGRAM_ENABLED=false` | Trả 503 |
| Hồi quy Zalo | webhook Zalo hiện có, sau khi đổi thứ tự verify trước parse | Payload không ký trả 401. Payload ký đúng và hợp lệ vẫn vào dispatcher |

Mock `answer_with_memory`, `get_redis`, `tg_client.send_message` trong test. Không gọi Telegram thật trong CI.

### 7.2 Kiểm thử thủ công (sau khi có token thật)

1. Chạy server, chạy tunnel, chạy script đăng ký webhook.
2. Gửi `/start` và một câu hỏi cho bot trên Telegram.
3. Gửi lại đúng update đó (dùng `update_id` cũ) để kiểm tra dedup.
4. Gửi một sticker để kiểm tra nhánh `text=None`.

---

## 8. Cấu hình môi trường đầy đủ

| Biến | Bắt buộc | Mặc định | Ghi chú |
|---|---|---|---|
| `TELEGRAM_ENABLED` | Có | `false` | Bật kênh |
| `TELEGRAM_BOT_TOKEN` | Khi bật | - | Từ BotFather, là bí mật |
| `TELEGRAM_WEBHOOK_SECRET` | Khi bật | - | 1-256 ký tự `[A-Za-z0-9_-]` |
| `TELEGRAM_API_BASE_URL` | Không | `https://api.telegram.org` | Có thể trỏ về Local Bot API server |
| `TELEGRAM_REQUEST_TIMEOUT` | Không | `5.0` | Giây |
| `TELEGRAM_REPLY_MAX_CHARS` | Không | `4000` | Dưới giới hạn 4096 |
| `TELEGRAM_EVENT_DEDUP_TTL_SECONDS` | Không | `3600` | Thời gian nhớ `update_id` |

---

## 9. Định nghĩa hoàn thành (DoD)

- [ ] `app/channels/base.py`, `registry.py`, `formatting.py`, `messages.py` và `app/services/inbound_dispatcher.py` không import module nào của kênh cụ thể.
- [ ] `TelegramAdapter` triển khai đủ `verify_request`, `parse_update`, `send_text`, `max_message_chars`, `dedup_ttl_seconds`.
- [ ] `POST /api/v1/telegram/webhook` trả 403 khi sai secret, 400 khi payload lỗi, 503 khi tắt kênh, và 200 cho mọi sự kiện hợp lệ.
- [ ] Khóa dedup và khóa bộ nhớ hội thoại của Telegram có tiền tố `telegram:`, không đụng khóa Zalo.
- [ ] `close_telegram_client()` được gọi trong lifespan của [app/main.py](app/main.py).
- [ ] `.env.example` có các biến Telegram, không có token thật.
- [ ] Các test trong mục 7.1 có mặt và pass trong CI.
- [ ] Luồng Zalo không đổi hành vi ngoài các thay đổi đã ghi ở mục 11.3.3, và test webhook Zalo trong [tests/test_zalo_webhook.py](tests/test_zalo_webhook.py) pass.
- [ ] Các lỗi nhỏ ở mục 5.1 đã được sửa hoặc có ticket theo dõi.
- [ ] Đã xác minh các mục `[XÁC MINH]` với tài liệu Telegram Bot API và Zalo OpenAPI.

---

## 10. Các việc còn mở

1. Quyết định có hỗ trợ chat nhóm ở phase 1 hay không. Tài liệu này mặc định chỉ chat riêng.
2. **Đã chốt:** cache câu trả lời dùng chung giữa các kênh, vì khóa cache không chứa `user_id` (xem mục 4.2 và 11.7).
3. Quyết định có cần lưu `update_id` lớn nhất để phát hiện thiếu sự kiện khi Redis mất dữ liệu hay không. Telegram không có cơ chế replay, nên mất dedup chỉ gây trả lời trùng, không mất tin.

---

## 11. Phân nhánh và nội dung commit

### 11.1 Định vị mới

Hệ thống chuyển từ mô hình RAG gắn cứng với Zalo sang mô hình **multi-channel adapter**. Mỗi kênh chỉ làm ba việc: xác thực request, chuyển payload thành `InboundMessage`, và gửi tin trả lời. Nghiệp vụ (dedup, kiểm tra độ dài, RAG, chia tin) nằm trong `InboundDispatcher` và dùng chung cho mọi kênh.

Zalo vẫn bị chặn ở bước lấy access token, nên Telegram là kênh có thể kiểm thử end-to-end trước. Migration Zalo vẫn phải làm để không duy trì hai luồng xử lý song song.

### 11.2 Sơ đồ nhánh và thứ tự gộp

Nhánh gốc là `main` tại commit `785d4a8` (sau khi gộp PR #18 từ `feat/zalo-webhook`).

```mermaid
flowchart LR
    main --> A["1. refactor/channel-core"]
    main --> B["2. fix/zalo-webhook-security-cleanup"]
    main --> D["6. docs/multi-channel-adapter"]
    A --> C["3. refactor/zalo-channel-adapter"]
    B --> C
    C --> F["4. refactor/zalo-channel-layout"]
    A --> E["5. feat/telegram-channel"]
    F --> M2[main]
    E --> M2
    D --> M2
```

| # | Nhánh | Tạo từ | Mục đích | Phụ thuộc | Gộp vào |
|---|---|---|---|---|---|
| 1 | `refactor/channel-core` | `main` | Lớp trừu tượng kênh và dispatcher dùng chung, chưa đổi hành vi Zalo | Không | `main` |
| 2 | `fix/zalo-webhook-security-cleanup` | `main` | Sửa các lỗi nhỏ ở mục 5.1 | Không | `main` |
| 3 | `refactor/zalo-channel-adapter` | `main` (sau 1 và 2) | Chuyển webhook Zalo sang `ZaloAdapter` và dispatcher | 1, 2 | `main` |
| 4 | `refactor/zalo-channel-layout` | `main` (sau 3) | Di chuyển file Zalo vào `app/channels/zalo/`, không đổi logic | 3 | `main` |
| 5 | `feat/telegram-channel` | `main` (sau 1) | Kênh Telegram, chạy song song với 3 và 4 | 1 | `main` |
| 6 | `docs/multi-channel-adapter` | `main` | Cập nhật tài liệu kiến trúc, API, trạng thái | Không | `main`, gộp cuối |

**Quy ước:**
- Tên nhánh theo mẫu đang có trong repo: `feat/zalo-webhook`, `fix/rag-and-ingestion-reliability`.
- Commit theo mẫu `type(scope): subject`, subject viết thường, ngắn.
- Mỗi nhánh một PR. Gộp bằng merge commit như PR #18 để giữ lịch sử commit.
- Tạo nhánh mới từ `main` đã cập nhật:

```powershell
git switch main
git pull origin main
git switch -c refactor/channel-core
```

### 11.3 Nhánh migration (Zalo sang adapter)

#### 11.3.1 `refactor/channel-core`

| # | Commit | File | Nội dung |
|---|---|---|---|
| 1 | `refactor(channels): add ChannelAdapter protocol and InboundMessage` | `app/channels/__init__.py`, `app/channels/base.py` | Thêm `InboundMessage` (frozen dataclass) và `ChannelAdapter` (Protocol) theo mục 2.3, gồm `dedup_ttl_seconds`. Không import module kênh nào. |
| 2 | `refactor(channels): move split_text and reply builders to shared formatting` | `app/channels/formatting.py`, `app/services/zalo_message.py` | Chuyển `split_text`, `_split_recursive`, `_build_sections` sang `formatting.py`, thêm `result_to_text`. Giữ `format_zalo_reply` trong `zalo_message.py` và re-export `split_text` để không vỡ import hiện có. |
| 3 | `refactor(channels): move user-facing messages to shared module` | `app/channels/messages.py`, `app/services/zalo_message.py` | Chuyển `FALLBACK_TEXT`, `HINT_TEXT`. Giữ re-export ở `zalo_message.py`. |
| 4 | `refactor(channels): add adapter registry` | `app/channels/registry.py` | Thêm `register_adapter(adapter)` và `get_adapter(name)`. Báo lỗi khi tên kênh chưa đăng ký. |
| 5 | `feat(services): add channel-agnostic inbound dispatcher` | `app/services/inbound_dispatcher.py` | Thêm `handle_inbound`, `claim_inbound` (TTL lấy từ `adapter.dedup_ttl_seconds`), `_memory_user_id`, `_safe_send`. Giữ nguyên `user_id` của Zalo để không mất lịch sử hội thoại hiện có. Chưa gắn vào router. |
| 6 | `test(channels): cover dispatcher dedup, length limits and RAG fallback` | `tests/test_channel_dispatcher.py` | Dùng adapter giả. Kiểm tra trùng `message_id`, text ngắn/dài, RAG lỗi, gửi lỗi không ném ra ngoài. |

#### 11.3.2 `fix/zalo-webhook-security-cleanup`

| # | Commit | File | Nội dung |
|---|---|---|---|
| 1 | `fix(security): remove redundant timestamp parsing in verify_zalo_signature` | `app/core/security.py` | Xóa dòng `ts = int(timestamp)` thừa ở dòng 34. Khối `try` ở dòng 28-31 giữ nguyên. |
| 2 | `fix(zalo): report non-JSON OAuth refresh responses explicitly` | `app/services/zalo_token_store.py` | Bọc `response.json()` trong `_call_oauth_refresh` bằng `try/except ValueError`, ném `TransientServiceException` có thông điệp rõ. |
| 3 | `test(zalo): cover invalid timestamp and non-JSON refresh response` | `tests/test_zalo_webhook.py` hoặc test tương ứng | Timestamp không phải số trả `False`. Refresh trả HTML không gây lỗi khó chẩn đoán. |

Mục 5.1 số 2 (chọn `ZALO_OA_SECRET_KEY` hay `ZALO_APP_SECRET`) không tạo commit ở nhánh này. Phải chốt trước khi bắt đầu nhánh 3.

#### 11.3.3 `refactor/zalo-channel-adapter`

Thứ tự commit được sắp để mỗi commit đều có test chạy được. Commit 2 xóa `zalo_webhook_handler.py` và cập nhật test cùng lúc, vì test hiện import module đó.

| # | Commit | File | Nội dung |
|---|---|---|---|
| 1 | `feat(zalo): add ZaloAdapter implementing ChannelAdapter` | `app/channels/zalo/__init__.py`, `app/channels/zalo/adapter.py` | `name = "zalo"`, `max_message_chars = settings.ZALO_REPLY_MAX_CHARS`, `dedup_ttl_seconds = settings.ZALO_EVENT_DEDUP_TTL_SECONDS`. `verify_request` gọi `verify_zalo_signature`. `parse_update` trả `InboundMessage` hoặc `None` khi `event_name != "user_send_text"` hoặc thiếu sender, message, `msg_id`. `send_text` gọi `zalo_service.send_text`. |
| 2 | `refactor(zalo): route webhook through ZaloAdapter and inbound dispatcher` | `api/v1/zalo.py`, `app/channels/registry.py`, `tests/test_zalo_webhook.py`, xóa `app/services/zalo_webhook_handler.py` | Endpoint dùng `get_adapter("zalo")` và `handle_inbound`. Đăng ký `ZaloAdapter`. Cập nhật test webhook sang luồng mới. Xem danh sách thay đổi hành vi bên dưới. |
| 3 | `refactor(zalo): switch dedup to channel-scoped claim` | `app/services/zalo_service.py`, `app/services/inbound_dispatcher.py` | Xóa `claim_event` và `_event_dedup_key` khỏi `zalo_service.py`. Dedup Zalo dùng `claim_inbound`. |
| 4 | `test(zalo): add ZaloAdapter unit tests for parse and verify` | `tests/test_zalo_adapter.py` | Sự kiện bỏ qua, thiếu `msg_id`, tin không có text (`text=None`), chữ ký sai. |

**Thay đổi hành vi cần ghi nhận khi merge nhánh 3:**
- **Thứ tự kiểm tra đổi:** trước đây parse JSON rồi mới verify. Sau migration: kiểm tra cấu hình (503), verify chữ ký (401), parse (400). Payload sai và không ký sẽ trả 401 thay vì 400. Lý do: không xử lý payload chưa xác thực.
- **Test cần đổi kỳ vọng:** `test_webhook_returns_400_for_invalid_json` trong `tests/test_zalo_webhook.py` sẽ trả 401 vì chữ ký được kiểm tra trước. Đổi kỳ vọng thành 401 và ghi rõ lý do trong commit 2.
- **Khóa dedup đổi:** từ `medrag:zalo:event:<id>` sang `medrag:channel:zalo:event:<id>`. Khóa cũ hết hạn sau TTL. Trong thời gian đó, Zalo có thể trả lời trùng một số tin đang được retry. Chấp nhận, ghi vào release note.

#### 11.3.4 `refactor/zalo-channel-layout`

Chỉ di chuyển file và sửa import. Mỗi commit không sửa nội dung, để Git nhận diện rename.

| # | Commit | File | Nội dung |
|---|---|---|---|
| 1 | `refactor(zalo): move token store into channels/zalo` | `app/services/zalo_token_store.py` sang `app/channels/zalo/token_store.py` | Cập nhật import ở `zalo_service.py` và test. |
| 2 | `refactor(zalo): move OpenAPI client into channels/zalo` | `app/services/zalo_service.py` sang `app/channels/zalo/client.py` | Cập nhật import ở `adapter.py`, `main.py` (`close_zalo_client`) và test. |
| 3 | `refactor(zalo): move payload schemas and signature check into channels/zalo` | `app/schemas/zalo.py` sang `app/channels/zalo/schemas.py`, `app/core/security.py` sang `app/channels/zalo/security.py` | Xóa `security.py` ở `core` nếu không còn import. Kiểm tra vòng import. |

#### 11.3.5 Kiểm thử Zalo sau migration

Vì Zalo chưa lấy được access token, chỉ kiểm được đến bước xác minh chữ ký và parse payload. Chưa kiểm được bước gửi tin thật. Ghi rõ điều này trong PR.

### 11.4 Nhánh Telegram

Nhánh `feat/telegram-channel` tạo từ `main` sau khi nhánh 1 đã gộp. Nhánh này không chạm file Zalo.

| # | Commit | File | Nội dung |
|---|---|---|---|
| 1 | `feat(config): add telegram bot settings` | `app/core/config.py`, `.env.example` | Thêm khối `TELEGRAM_*` theo mục 3.2. Trong `.env.example` chỉ để giá trị rỗng hoặc `false`. |
| 2 | `feat(telegram): add webhook update schemas` | `app/channels/telegram/__init__.py`, `app/channels/telegram/schemas.py` | `TelegramUser`, `TelegramChat`, `TelegramMessage` (alias `from`), `TelegramUpdate`. |
| 3 | `feat(telegram): add secret token verification` | `app/channels/telegram/security.py` | `TELEGRAM_SECRET_HEADER` và `verify_telegram_secret` dùng `hmac.compare_digest`. |
| 4 | `feat(telegram): add Bot API client with error classification` | `app/channels/telegram/client.py` | `send_message`, `close_telegram_client`. 429 và 5xx thành `TransientServiceException`. `ok=false` hoặc body không phải JSON thành `AppBaseException`. Không log URL vì có token. |
| 5 | `feat(telegram): implement TelegramAdapter` | `app/channels/telegram/adapter.py` | Triển khai `verify_request`, `parse_update` (chỉ `chat.type == "private"`, bỏ bot), `send_text`, `max_message_chars`, `dedup_ttl_seconds`. |
| 6 | `feat(api): add telegram webhook endpoint` | `api/v1/telegram.py`, `api/v1/router.py`, `app/channels/registry.py` | 503 khi tắt kênh, 403 khi sai secret, 400 khi payload lỗi, 200 cho mọi sự kiện hợp lệ. Đăng ký `TelegramAdapter` trong registry. |
| 7 | `feat(app): close telegram HTTP client on shutdown` | `app/main.py` | Gọi `close_telegram_client()` trong `lifespan`, cạnh `close_zalo_client()`. |
| 8 | `feat(scripts): add one-time setWebhook script` | `scripts/set_telegram_webhook.py` | Nhận URL công khai qua tham số dòng lệnh (`sys.argv`), không hằng số trong mã. |
| 9 | `test(telegram): cover adapter, client, secret check and endpoint` | `tests/test_telegram_adapter.py`, `tests/test_telegram_webhook.py` | Theo ma trận mục 7.1. Mock `answer_with_memory`, `get_redis`, `send_message`. |

**Lưu ý:** registry đăng ký adapter trong hàm dựng mặc định, không đăng ký khi import, để tránh vòng import với `app/channels/base.py`.

### 11.5 Nhánh tài liệu

| # | Commit | File | Nội dung |
|---|---|---|---|
| 1 | `docs(architecture): describe channel adapter layer and dispatcher flow` | `docs/SYSTEM_ARCHITECTURE.md`, `docs/DATA_FLOW.md` | Thêm lớp adapter và luồng dispatcher. |
| 2 | `docs(api): document telegram webhook and channel-scoped dedup keys` | `docs/API_DOCUMENTATION.md`, `docs/REDIS_MEMORY_IMPLEMENTATION.md` | Endpoint Telegram, định dạng khóa Redis mới. |
| 3 | `docs(zalo): update zalo webhook guide to adapter layout` | `docs/ZALO_WEBHOOK_IMPLEMENTATION.md` | Đường dẫn file mới, bảng hiện trạng. |
| 4 | `docs(telegram): mark webhook implementation as delivered` | `docs/TELE_WEBHOOK_IMPLEMENTATION.md` | Đổi trạng thái mục 0 và đóng các mục `[XÁC MINH]` đã kiểm chứng. |

Nhánh này gộp cuối, sau khi code của nhánh 3 và 5 đã vào `main`, để tài liệu khớp với code thật.

### 11.6 Kiểm tra cho mỗi commit

- **Baseline:** trước nhánh 1, chạy bộ test hiện có (lệnh theo [COMMANDS.md](COMMANDS.md)) và ghi số test pass.
- **Mỗi commit:** test phải chạy được. Không commit trạng thái hỏng để `git bisect` vẫn dùng được.
- **Ràng buộc import:** chỉ các file sau được import module của kênh cụ thể:
  - `api/v1/zalo.py`, `api/v1/telegram.py`, `api/v1/router.py`
  - `app/main.py`
  - `app/channels/registry.py`
  - `app/channels/<kênh>/`
  - `app/services/zalo_service.py` và `zalo_token_store.py`, chỉ đến khi nhánh 4 chuyển đi

  `app/services/inbound_dispatcher.py` không được import module kênh nào. Kiểm tra bằng ripgrep trước khi mở PR.
- **Regression Zalo:** sau nhánh 3 và 4, số test Zalo pass phải bằng baseline, trừ các test có thay đổi kỳ vọng đã ghi ở mục 11.3.3, và có giải thích cho từng test đó.

### 11.7 Ghi chú sau khi đọc mã

1. **Cache dùng chung giữa các kênh (đã xác nhận):** `_cache_key` chỉ dựa trên `query`, `category`, `top_k`, không chứa `user_id`. Đây là hành vi phù hợp với nội dung y tế không phụ thuộc kênh. Đề xuất giữ nguyên và ghi thành quyết định kiến trúc.
2. **Trạng thái `tests/test_zalo_webhook.py`:** tài liệu Zalo ghi tệp trống, nhưng hiện có 343 dòng, gồm test chữ ký, test endpoint và test xử lý nền. Cần cập nhật tài liệu Zalo cho đúng trước nhánh 3.

### 11.8 Định nghĩa hoàn thành (DoD) cho phân nhánh

- [ ] Mỗi nhánh 1 đến 6 có một PR riêng, gộp đúng thứ tự mục 11.2.
- [ ] Mỗi commit đều có test chạy được.
- [ ] Số test Zalo pass sau nhánh 3 và 4 bằng baseline, trừ các thay đổi kỳ vọng đã ghi, có giải thích.
- [ ] Không có file ngoài danh sách mục 11.6 import module của kênh cụ thể.
- [ ] Mục 0 của tài liệu này được cập nhật trạng thái sau khi nhánh Telegram và nhánh Zalo đã gộp.

---
