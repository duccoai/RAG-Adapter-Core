# Medical RAG Zalo - Hướng dẫn triển khai Zalo OA Webhook

Tài liệu này hướng dẫn triển khai nhánh `feat/zalo-webhook` theo kế hoạch trong [TECHNICAL_DEBT.md](./TECHNICAL_DEBT.md) (mục 4). Điều kiện tiên quyết là `chore/config-and-hygiene` và `fix/rag-and-ingestion-reliability` đã gộp vào `main`, và `feat/redis-cache` đã có (webhook dùng memory Redis theo `user_id` của Zalo). Xem [REDIS_MEMORY_IMPLEMENTATION.md](./REDIS_MEMORY_IMPLEMENTATION.md).

> **Quy ước:** mọi chi tiết giao thức Zalo (công thức chữ ký, tên header, đường dẫn API, mã lỗi, thời hạn token, định dạng payload) cần đối chiếu lại trên **Zalo for Developers** trước khi code. Các mục đánh dấu **[XÁC MINH]** là điểm dễ sai nhất.

---

## 0. Tóm tắt

Zalo OA gửi sự kiện (ví dụ người dùng nhắn tin) bằng HTTP POST tới một URL HTTPS công khai. Hệ thống phải:

1. Xác minh chữ ký, từ chối request giả mạo.
2. Trả `200 OK` ngay, vì Zalo chỉ chờ trong thời gian ngắn.
3. Xử lý RAG ở nền (`BackgroundTasks`), rồi gửi câu trả lời về người dùng qua Zalo OpenAPI.

Nguyên tắc xuyên suốt:

- **Không xử lý nặng trong request webhook.** Chỉ parse, xác minh, lọc và xếp việc.
- **Chống xử lý trùng.** Zalo có thể gửi lại cùng một sự kiện, nên dedupe theo `msg_id` bằng Redis.
- **Lỗi gửi tin không làm sập webhook.** Mọi lỗi ở nền đều được log, và cố gắng gửi một tin nhắn dự phòng.
- **Cấp cứu không đi qua cache, không ghi memory** (kế thừa từ luồng Redis).

---

## 1. Hiện trạng trong repo

| File | Trạng thái | Ghi chú |
|---|---|---|
| `app/core/config.py` | Có `ZALO_APP_SECRET`, `ZALO_OA_ACCESS_TOKEN` (`SecretStr \| None = None`) | Thiếu App ID, OA secret key, refresh token, URL API. Xem mục 3 |
| `.env.example` | Có 2 biến Zalo rỗng | Cần bổ sung |
| `app/core/security.py` | **Trống** (0 bytes) | Chỗ viết xác minh chữ ký |
| `app/schemas/zalo.py` | **Trống** | Schema payload webhook |
| `app/services/zalo_service.py` | **Trống** | Gửi tin qua Zalo OpenAPI |
| `api/v1/zalo.py` | Chưa có | Endpoint webhook |
| `api/v1/router.py` | Có comment `# api_router.include_router(zalo.router)` | Bật lại dòng này |
| `app/main.py` | `lifespan` đã có `init_redis`, `close_redis`, `close_db_pool` | Thêm đóng HTTP client Zalo |
| `app/services/chat_memory_service.py` | Có `answer_with_memory(user_id, message, category)` | Đây là điểm vào RAG cho webhook |
| `app/schemas/medical.py` | Có `MedicalResponseSchema` (`answer`, `recommended_dosage`, `sources`, `disclaimer`, `urgency_flag`) | Dữ liệu để định dạng tin Zalo |
| `app/core/exceptions.py` | Có `AppBaseException`, `TransientServiceException` | Dùng cho lỗi 401/503 |
| `tests/test_zalo_webhook.py` | **Trống** | Viết theo mục 5 |
| `README.md` | Ghi tên file là `api/v1/zalo_webhook.py` | Mâu thuẫn với comment router và tài liệu Redis (`api/v1/zalo.py`). Xem mục 9 |

---

## 2. Thiết kế

### 2.1 Luồng xử lý một sự kiện

```text
Zalo OA ──POST /api/v1/zalo/webhook──► api/v1/zalo.py
                                          │
  1. Đọc raw body, parse ZaloWebhookEvent (chưa tin cậy)
  2. Xác minh chữ ký (security.verify_zalo_signature) ── sai ──► 401
  3. Lọc event_name != "user_send_text" ─────────────── ──► 200 {"ignored": true}
  4. Thiếu message.text hoặc msg_id ──────────────────── ──► 200 {"ignored": true}
  5. BackgroundTasks.add_task(handle_user_text_event)
                                          │
                                          ▼
                                 200 OK trả về Zalo ngay

──────────── nền (sau khi đã trả 200) ────────────

handle_user_text_event(event)
  a. claim_event(msg_id) (Redis SET NX) ── đã xử lý ──► dừng
  b. Kiểm tra độ dài text (2..1000 ký tự) ── sai ──► gửi hướng dẫn, dừng
  c. answer_with_memory(user_id=sender.id, message=text)
       ├── OK ──► format_zalo_reply(result) ──► list đoạn <= 2000 ký tự
       └── lỗi ──► log exception, đoạn dự phòng
  d. Với mỗi đoạn: send_text(user_id, đoạn)
       └── token hết hạn ──► refresh_access_token() ──► thử lại đúng 1 lần
```

### 2.2 Cấu trúc module

```text
api/v1/
├── zalo.py                       Endpoint webhook (mỏng: parse, verify, lọc, xếp việc)
app/
├── core/
│   └── security.py               verify_zalo_signature()
├── schemas/
│   └── zalo.py                   ZaloWebhookEvent, ZaloSender, ZaloMessage
└── services/
    ├── zalo_webhook_handler.py   handle_user_text_event() - điều phối nền
    ├── zalo_message.py           format_zalo_reply(), split_text()  (hàm thuần, dễ test)
    ├── zalo_service.py           claim_event(), send_text(), đóng HTTP client
    └── zalo_token_store.py       get_access_token(), refresh_access_token()
```

Tách `zalo_message.py` thành hàm thuần (không I/O) để test định dạng mà không cần mạng. `zalo_token_store.py` tách khỏi `zalo_service.py` để tránh vòng phụ thuộc và để logic làm mới token có thể thay thế sau.

### 2.3 Cấu trúc khóa Redis mới

| Khóa | Kiểu | Nội dung | TTL |
|---|---|---|---|
| `medrag:zalo:event:{msg_id}` | STRING | `"1"` (đánh dấu đã nhận) | `ZALO_EVENT_DEDUP_TTL_SECONDS` |
| `medrag:zalo:oa_token` | STRING | JSON `{"access_token", "refresh_token", "expires_at"}` | không hết hạn, ghi đè khi refresh |
| `medrag:zalo:token_lock` | STRING | Khóa làm mới token (`SET NX EX`) | 10 giây |

### 2.4 Quyết định kỹ thuật

| Vấn đề | Quyết định | Lý do |
|---|---|---|
| Xử lý nền | `FastAPI BackgroundTasks` | Khớp README và đủ cho một instance. Hạn chế: job mất nếu server restart giữa chừng. Xem mục 8 |
| Xác minh trước hay sau parse | Parse nhẹ trước, verify sau, dùng raw bytes | Chữ ký tính trên đúng chuỗi body Zalo gửi, không tính trên JSON đã dựng lại |
| Chữ ký thiếu cấu hình | Trả `503`, không bao giờ chấp nhận | Không để webhook mở khi quên cấu hình |
| Sự kiện không hỗ trợ | Trả `200` và bỏ qua | Tránh Zalo gửi lại vô hạn. Không gọi RAG |
| Sự kiện trùng | Dedupe bằng `msg_id` trong Redis, `SET NX` | Zalo có thể gửi lại. Redis lỗi thì fail-open (xử lý) và log |
| Câu trả lời dài | Chia đoạn tối đa `ZALO_REPLY_MAX_CHARS` (2000), cắt theo đoạn văn | Giới hạn độ dài tin nhắn của Zalo. Xác minh giới hạn trên docs |
| Disclaimer | Luôn gửi ở đoạn cuối | Là cảnh báo y khoa bắt buộc (kế thừa `MedicalResponseSchema.disclaimer`) |
| `sources` | Chỉ lấy từ `result.sources` đã được `_verify_sources` kiểm chứng | Theo D-10 và R-1 của Redis, không để lịch sử hay LLM bịa nguồn |
| Token | Lưu trong Redis, bootstrap từ `.env` lần đầu | Refresh token có thể xoay vòng (rotate), phải lưu bản mới. Xem mục 8 |
| Lỗi gửi tin | Log, không retry vô hạn. Tối đa một lần refresh + một lần retry | Tránh chặn worker và spam API |
| HTTP client | `httpx.AsyncClient` dùng chung, tạo lazy, đóng trong `lifespan` | Giống cách quản lý Redis và pool Postgres |

---

## 3. Cấu hình

### 3.1 Thêm vào `app/core/config.py`

Thay khối `# Zalo OA` hiện tại bằng:

```python
    # Zalo OA
    ZALO_APP_ID: str | None = Field(default=None, description="App ID trên Zalo for Developers")
    ZALO_APP_SECRET: SecretStr | None = Field(default=None, description="App Secret, dùng để refresh token và xác minh chữ ký webhook [XÁC MINH]")
    ZALO_OA_SECRET_KEY: SecretStr | None = Field(default=None, description="Secret key của OA, dùng xác minh chữ ký webhook [XÁC MINH]")
    ZALO_OA_ACCESS_TOKEN: SecretStr | None = Field(default=None, description="Access token ban đầu của OA, chỉ dùng để bootstrap")
    ZALO_OA_REFRESH_TOKEN: SecretStr | None = Field(default=None, description="Refresh token ban đầu của OA, chỉ dùng để bootstrap")
    ZALO_API_BASE_URL: str = "https://openapi.zalo.me"      # [XÁC MINH] phiên bản API gửi tin
    ZALO_OAUTH_BASE_URL: str = "https://oauth.zaloapp.com"  # [XÁC MINH] endpoint refresh token
    ZALO_REQUEST_TIMEOUT: float = 5.0                       # Timeout mỗi lệnh gọi Zalo OpenAPI (giây)
    ZALO_REPLY_MAX_CHARS: int = 2000                        # Độ dài tối đa mỗi tin nhắn gửi đi [XÁC MINH]
    ZALO_EVENT_DEDUP_TTL_SECONDS: int = 3600                # Thời gian nhớ msg_id đã xử lý
    ZALO_TOKEN_REFRESH_LEEWAY_SECONDS: int = 300            # Làm mới trước khi token hết hạn 5 phút
    ZALO_WEBHOOK_SIGNATURE_MAX_AGE_SECONDS: int = 300       # Chống replay theo timestamp sự kiện [XÁC MINH]
```

> **Lưu ý:** `ZALO_OA_SECRET_KEY` là biến mới. Repo hiện chỉ có `ZALO_APP_SECRET`. Nếu Zalo xác minh webhook bằng OA secret key thay vì App Secret, biến này là bắt buộc. Đây là điểm cần xác minh trước tiên.

### 3.2 Thêm vào `.env.example`

```dotenv
# Zalo OA
ZALO_APP_ID=""
ZALO_APP_SECRET=""
ZALO_OA_SECRET_KEY=""
ZALO_OA_ACCESS_TOKEN=""
ZALO_OA_REFRESH_TOKEN=""
ZALO_API_BASE_URL="https://openapi.zalo.me"
ZALO_OAUTH_BASE_URL="https://oauth.zaloapp.com"
ZALO_REQUEST_TIMEOUT=5.0
ZALO_REPLY_MAX_CHARS=2000
ZALO_EVENT_DEDUP_TTL_SECONDS=3600
ZALO_TOKEN_REFRESH_LEEWAY_SECONDS=300
ZALO_WEBHOOK_SIGNATURE_MAX_AGE_SECONDS=300
```

> Khi chạy app trong Docker Compose, webhook phải trỏ tới domain HTTPS công khai (không phải `localhost`). Khi phát triển local, dùng tunnel HTTPS (ví dụ ngrok hoặc cloudflared) để Zalo gọi được.

---

## 4. Các bước triển khai

Làm theo thứ tự. Mỗi bước nên là một commit riêng theo Conventional Commits, và app phải khởi động được sau mỗi commit.

### Bước 1: Schema payload, `app/schemas/zalo.py`

Cấu trúc dưới đây dựa trên tài liệu webhook OA. **[XÁC MINH]** tên trường và kiểu dữ liệu với trang tài liệu hiện hành.

```python
from pydantic import BaseModel, ConfigDict


class ZaloSender(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str


class ZaloMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    msg_id: str | None = None
    text: str | None = None


class ZaloWebhookEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")
    app_id: str | None = None
    event_name: str
    timestamp: str | int | None = None
    sender: ZaloSender | None = None
    recipient: ZaloSender | None = None
    message: ZaloMessage | None = None
```

Các trường đều `optional` để payload lạ không làm vỡ parse. Việc lọc được thực hiện ở tầng endpoint.

### Bước 2: Xác minh chữ ký, `app/core/security.py`

Hàm thuần, không I/O, dễ test.

```python
import hashlib
import hmac
import time

ZALO_SIGNATURE_HEADER = "X-ZEvent-Signature"  # [XÁC MINH] tên header


def verify_zalo_signature(
    *,
    raw_body: bytes,
    signature_header: str | None,
    app_id: str,
    timestamp: str | int,
    oa_secret_key: str,
    max_age_seconds: int,
    now: float | None = None,
) -> bool:
    """Kiểm tra MAC của sự kiện webhook Zalo OA và độ tươi của timestamp.

    Công thức theo tài liệu Zalo (cần xác minh):
        mac = sha256(app_id + raw_body + timestamp + oa_secret_key)
    Header có dạng: "mac=<hex>".
    """
    if not signature_header or not signature_header.startswith("mac="):
        return False

    # Chống replay: timestamp của Zalo có thể là giây hoặc mili giây [XÁC MINH]
    ts = int(timestamp)
    if ts > 10**11:  # mili giây -> giây
        ts //= 1000
    current = now if now is not None else time.time()
    if abs(current - ts) > max_age_seconds:
        return False

    payload = f"{app_id}".encode() + raw_body + f"{timestamp}".encode() + oa_secret_key.encode()
    expected = hashlib.sha256(payload).hexdigest()
    received = signature_header.removeprefix("mac=").strip().lower()
    return hmac.compare_digest(expected, received)
```

Lưu ý: `raw_body` phải là bytes gốc đọc từ `request.body()`, không đi qua `json.dumps` lại.

### Bước 3: Định dạng và chia tin, `app/services/zalo_message.py`

Hàm thuần, không I/O.

```python
from app.schemas.medical import MedicalResponseSchema

FALLBACK_TEXT = "Hệ thống đang bận, bạn vui lòng thử lại sau ít phút."
HINT_TEXT = "Vui lòng nhập câu hỏi có ít nhất 2 ký tự và không quá 1000 ký tự."


def split_text(text: str, limit: int) -> list[str]:
    """Chia theo đoạn văn, rồi theo dòng, rồi theo ký tự khi một đoạn vẫn quá dài."""
    ...


def format_zalo_reply(result: MedicalResponseSchema, limit: int) -> list[str]:
    """Ghép answer, liều khuyến nghị, nguồn và disclaimer thành các tin <= limit ký tự.

    Thứ tự: answer -> recommended_dosage (nếu có) -> sources (nếu có) -> disclaimer.
    sources chỉ lấy từ result.sources đã được kiểm chứng.
    """
    ...
```

Cấu trúc tin nhắn mẫu (văn bản thuần, không markdown vì Zalo không render):

```text
<answer>

Liều khuyến nghị: <recommended_dosage>

Nguồn tham khảo:
- <source 1>
- <source 2>

Lưu ý: Thông tin chỉ mang tính tham khảo, không thay thế chỉ định của bác sĩ.
```

`urgency_flag = True` không cần khối riêng, vì câu trả lời cấp cứu đã chứa hướng dẫn gọi 115 từ guardrail. Chỉ cần đảm bảo `answer` của nhánh cấp cứu nằm ở đoạn đầu.

### Bước 4: Token store, `app/services/zalo_token_store.py`

Mục tiêu: luôn có access token hợp lệ, làm mới khi cần, và không mất refresh token mới.

```python
# Các hàm chính (chữ ký, không phải mã hoàn chỉnh)
async def get_access_token() -> str:
    """Đọc token từ Redis. Nếu chưa có, bootstrap từ settings.ZALO_OA_ACCESS_TOKEN / REFRESH_TOKEN."""

async def refresh_access_token(stale_token: str) -> str:
    """Làm mới token có khóa Redis (SET NX). Nếu token trong Redis đã khác stale_token thì trả về luôn (đã có người làm mới)."""
```

Quy trình refresh:

1. Đọc `medrag:zalo:oa_token`. Nếu `access_token` khác `stale_token`, trả về ngay (một tiến trình khác vừa làm mới).
2. Lấy khóa `medrag:zalo:token_lock` bằng `SET NX EX 10`. Không lấy được thì chờ ngắn rồi đọc lại Redis.
3. Gọi `POST {ZALO_OAUTH_BASE_URL}/v4/oa/access_token` **[XÁC MINH]** với header `secret_key` (App Secret), form gồm `app_id`, `grant_type=refresh_token`, `refresh_token`.
4. Ghi **cả** `access_token` và `refresh_token` mới vào Redis trước khi trả về. Refresh token cũ có thể đã bị vô hiệu.
5. Giải phóng khóa.

Nếu refresh thất bại vì refresh token không hợp lệ, log mức `CRITICAL` và raise `TransientServiceException`. Cần lấy lại token thủ công qua luồng cấp quyền của OA.

### Bước 5: Dịch vụ gửi tin và dedupe, `app/services/zalo_service.py`

```python
import logging

import httpx

from app.core.config import settings
from app.core.exceptions import AppBaseException, TransientServiceException
from app.db.redis_cache import get_redis

logger = logging.getLogger(__name__)

_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=settings.ZALO_REQUEST_TIMEOUT)
    return _http_client


async def close_zalo_client() -> None:
    global _http_client
    if _http_client is not None:
        await _http_client.aclose()
        _http_client = None


async def claim_event(msg_id: str) -> bool:
    """True nếu đây là lần đầu thấy msg_id. Redis lỗi thì trả True (fail-open) và log."""
    ...


async def send_text(user_id: str, text: str) -> None:
    """Gửi một tin văn bản tới người dùng qua OA customer-service message.

    Endpoint, header và body theo tài liệu Zalo [XÁC MINH]:
        POST {ZALO_API_BASE_URL}/v3.0/oa/message/cs
        header: access_token: <token>
        body:   {"recipient": {"user_id": "<user_id>"}, "message": {"text": "<text>"}}

    Nếu Zalo báo token hết hạn: refresh một lần rồi gửi lại. Lỗi khác: raise TransientServiceException hoặc AppBaseException.
    """
    ...
```

Ghi chú về `send_text`:

- Thử lại đúng một lần sau refresh, không lặp.
- Phân loại lỗi theo mã lỗi trong JSON trả về của Zalo, không dựa vào chuỗi thông báo (tránh lặp lại vấn đề D-13). **[XÁC MINH]** bảng mã lỗi.
- Giới hạn cửa sổ gửi: OA chỉ được gửi tin chủ động trong một khoảng thời gian sau khi người dùng nhắn (thường là 48 giờ). **[XÁC MINH]**. Trả lời tin của người dùng nằm trong khoảng này, nên luồng này an toàn, nhưng cần ghi nhận để không dùng cho gửi chủ động.

### Bước 6: Điều phối nền, `app/services/zalo_webhook_handler.py`

```python
import logging

from app.core.config import settings
from app.schemas.zalo import ZaloWebhookEvent
from app.services.chat_memory_service import answer_with_memory
from app.services.zalo_message import FALLBACK_TEXT, HINT_TEXT, format_zalo_reply
from app.services.zalo_service import claim_event, send_text

logger = logging.getLogger(__name__)

TEXT_MIN_CHARS = 2
TEXT_MAX_CHARS = 1000


async def handle_user_text_event(event: ZaloWebhookEvent) -> None:
    """Chạy trong BackgroundTasks. Không được ném lỗi ra ngoài."""
    user_id = event.sender.id
    text = (event.message.text or "").strip()
    msg_id = event.message.msg_id

    if not await claim_event(msg_id):
        logger.info("Bỏ qua sự kiện trùng msg_id=%s", msg_id)
        return

    if not (TEXT_MIN_CHARS <= len(text) <= TEXT_MAX_CHARS):
        await _safe_send(user_id, HINT_TEXT)
        return

    try:
        result = await answer_with_memory(user_id=user_id, message=text)
        chunks = format_zalo_reply(result, limit=settings.ZALO_REPLY_MAX_CHARS)
    except Exception:  # noqa: BLE001 - nền không được làm rơi lỗi
        logger.exception("Lỗi xử lý RAG cho user_id=%s", user_id)
        chunks = [FALLBACK_TEXT]

    for chunk in chunks:
        await _safe_send(user_id, chunk)


async def _safe_send(user_id: str, text: str) -> None:
    try:
        await send_text(user_id, text)
    except Exception:  # noqa: BLE001
        logger.exception("Không gửi được tin Zalo cho user_id=%s", user_id)
```

Lưu ý: `claim_event` trước các bước khác, để một sự kiện bị lỗi ở giữa không bị xử lý lại vô hạn. Nếu cần cơ chế thử lại, phải làm có chủ đích (xem mục 8).

### Bước 7: Endpoint webhook, `api/v1/zalo.py`

Endpoint mỏng: chỉ parse, verify, lọc và xếp việc.

```python
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import ValidationError

from app.core.config import settings
from app.core.exceptions import AppBaseException
from app.core.security import ZALO_SIGNATURE_HEADER, verify_zalo_signature
from app.schemas.zalo import ZaloWebhookEvent
from app.services.zalo_webhook_handler import handle_user_text_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/zalo", tags=["Zalo"])
SUPPORTED_EVENT = "user_send_text"  # [XÁC MINH] tên sự kiện


@router.post("/webhook", summary="Nhận sự kiện webhook từ Zalo OA")
async def zalo_webhook(request: Request, background_tasks: BackgroundTasks):
    raw_body = await request.body()

    try:
        event = ZaloWebhookEvent.model_validate(json.loads(raw_body))
    except (ValueError, ValidationError) as exc:
        raise AppBaseException("Payload webhook không hợp lệ.", status_code=400) from exc

    if settings.ZALO_OA_SECRET_KEY is None:  # hoặc ZALO_APP_SECRET, theo kết quả xác minh
        raise AppBaseException("Webhook Zalo chưa được cấu hình.", status_code=503)

    verified = verify_zalo_signature(
        raw_body=raw_body,
        signature_header=request.headers.get(ZALO_SIGNATURE_HEADER),
        app_id=event.app_id or "",
        timestamp=event.timestamp or "",
        oa_secret_key=settings.ZALO_OA_SECRET_KEY.get_secret_value(),
        max_age_seconds=settings.ZALO_WEBHOOK_SIGNATURE_MAX_AGE_SECONDS,
    )
    if not verified:
        logger.warning("Webhook Zalo sai chữ ký, app_id=%s", event.app_id)
        raise AppBaseException("Chữ ký webhook không hợp lệ.", status_code=401)

    if (
        event.event_name != SUPPORTED_EVENT
        or event.sender is None
        or event.message is None
        or not event.message.msg_id
    ):
        return {"success": True, "ignored": True}

    background_tasks.add_task(handle_user_text_event, event)
    return {"success": True, "ignored": False}
```

Các điểm cần chú ý:

- Xác minh chữ ký **trước** khi lọc sự kiện, để request giả không thể dò được sự kiện nào được hỗ trợ.
- Thứ tự parse trước verify chỉ để lấy `app_id` và `timestamp`. Không có tác dụng phụ nào trước khi verify.
- Trả về `200` cho sự kiện không hỗ trợ, để Zalo không gửi lại. **[XÁC MINH]** hành vi retry của Zalo khi nhận mã khác 200.
- Lỗi `400` cho JSON hỏng: **[XÁC MINH]** có nên trả 200 để tránh retry không.

### Bước 8: Đăng ký router và vòng đời, `api/v1/router.py` và `app/main.py`

`api/v1/router.py`:

```python
from api.v1 import chat, zalo
from fastapi import APIRouter

api_router = APIRouter()

api_router.include_router(chat.router)
api_router.include_router(zalo.router)
```

`app/main.py` (thêm import và một dòng trong `lifespan`):

```python
from app.services.zalo_service import close_zalo_client

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_vector_db()
    await init_redis()
    yield
    await close_zalo_client()
    await close_db_pool()
    await close_redis()
```

Sau bước này, URL webhook là `https://<domain>/api/v1/zalo/webhook`.

### Bước 9: Kiểm thử, `tests/test_zalo_webhook.py`

Khác với Redis (dùng Redis thật), phần Zalo gọi API bên ngoài, nên **mock HTTP** bằng `respx` (cần thêm vào `requirements-dev.txt`). Redis dùng thật qua docker-compose, theo D-19. Không gọi Zalo thật trong test.

| # | Ca kiểm thử | Kỳ vọng |
|---|---|---|
| 1 | Sai chữ ký | 401, không có task nền nào được thêm |
| 2 | Thiếu `ZALO_OA_SECRET_KEY` | 503 |
| 3 | Chữ ký đúng, `user_send_text` | 200, `ignored=false`, task được thêm |
| 4 | Chữ ký đúng, `user_send_image` hoặc `oa_send_text` | 200, `ignored=true`, không gọi RAG |
| 5 | Timestamp quá cũ (replay) | 401 |
| 6 | Cùng `msg_id` gửi hai lần | Chỉ xử lý một lần (đếm lời gọi `answer_with_memory`) |
| 7 | Redis lỗi khi dedupe | Vẫn xử lý (fail-open) |
| 8 | Text rỗng hoặc 1 ký tự | Gửi `HINT_TEXT`, không gọi RAG |
| 9 | `answer_with_memory` ném lỗi | Gửi `FALLBACK_TEXT`, không ném lỗi ra ngoài |
| 10 | Zalo trả lỗi token hết hạn | Refresh đúng một lần, gửi lại, thành công |
| 11 | Token hết hạn và refresh cũng lỗi | Log `CRITICAL`, không lặp vô hạn |
| 12 | `format_zalo_reply` với answer dài | Mọi đoạn <= `ZALO_REPLY_MAX_CHARS`, không cắt giữa từ |
| 13 | `format_zalo_reply` có `sources` | Chỉ có nguồn từ `result.sources`, có disclaimer ở cuối |
| 14 | Cấp cứu (`urgency_flag=true`) | Đoạn đầu là nội dung cấp cứu, không có dedupe ghi cache |

Chạy (không chạy trong bước này, chỉ ghi nhận lệnh):

```powershell
docker-compose up -d db redis
pytest tests/test_zalo_webhook.py -v
```

Test không được chạy với token hay secret thật. Dùng giá trị giả trong fixture.

### Bước 10: Kiểm thử thủ công trên môi trường thật

1. Chuẩn bị domain HTTPS công khai (hoặc tunnel khi dev).
2. Trên Zalo for Developers, cấu hình Webhook URL là `https://<domain>/api/v1/zalo/webhook`. **[XÁC MINH]** bước xác minh quyền sở hữu domain và file xác minh ở gốc domain.
3. Nhắn tin tới OA bằng tài khoản thử nghiệm. Kiểm tra log: chữ ký hợp lệ, sự kiện được xếp việc, tin trả lời được gửi.
4. Gửi lại đúng sự kiện (nếu có thể tái tạo) để kiểm tra dedupe.
5. Kiểm tra Redis:

```powershell
docker exec -it medical-rag-redis redis-cli KEYS "medrag:zalo:*"
docker exec -it medical-rag-redis redis-cli TTL medrag:zalo:event:<msg_id>
```

6. Tắt Redis (`docker-compose stop redis`), gửi tin mới: webhook vẫn trả 200, và log ghi cảnh báo dedupe fail-open.

---

## 5. Rủi ro và cách xử lý

| ID | Rủi ro | Mức | Cách xử lý |
|---|---|---|---|
| Z-1 | Sai công thức chữ ký (App Secret hay OA Secret Key, thứ tự nối chuỗi) | Cao | Xác minh đầu tiên trên docs. Test ca 1 và ca 3 với dữ liệu mẫu từ tài liệu Zalo |
| Z-2 | Refresh token xoay vòng, mất bản mới nếu ghi lỗi | Cao | Ghi token mới vào Redis trước khi trả về. Khóa refresh. Log CRITICAL khi thất bại |
| Z-3 | Mất token hoàn toàn (Redis bị xóa, refresh token hết hạn) | Cao | Bootstrap từ `.env`. Cần quy trình cấp lại thủ công. Ghi trong runbook |
| Z-4 | Zalo gửi lại sự kiện, gây trả lời trùng | Trung bình | Dedupe bằng `msg_id` (mục 4, bước 6) |
| Z-5 | Webhook bị timeout vì xử lý đồng bộ | Trung bình | Chỉ xếp việc trong request. RAG chạy trong `BackgroundTasks` |
| Z-6 | Job nền mất khi server restart | Trung bình | Chấp nhận ở giai đoạn này. Xem mục 8 |
| Z-7 | Giả mạo webhook | Cao | Xác minh chữ ký và timestamp, thiếu cấu hình thì 503 |
| Z-8 | Tin nhắn vượt giới hạn độ dài | Thấp | `split_text` theo `ZALO_REPLY_MAX_CHARS` |
| Z-9 | Gửi tin ngoài cửa sổ cho phép của OA | Thấp | Chỉ trả lời tin của người dùng. Không gửi chủ động |
| Z-10 | Lộ thông tin y tế trong log | Trung bình | Không log nội dung câu hỏi và câu trả lời. Chỉ log `user_id` đã che bớt và `msg_id` |
| Z-11 | Nhiều worker gây refresh đồng thời | Trung bình | Khóa Redis `SET NX`. Xem D-23 |

---

## 6. Definition of Done

- [ ] `config.py` và `.env.example` có đủ biến Zalo mới, không có giá trị bí mật trong code.
- [ ] `verify_zalo_signature` đã đối chiếu với tài liệu Zalo, và test với dữ liệu mẫu chính thức pass.
- [ ] `POST /api/v1/zalo/webhook` trả 401 khi sai chữ ký và 503 khi thiếu cấu hình.
- [ ] Sự kiện không hỗ trợ trả 200 và không gọi RAG. Sự kiện `user_send_text` được xếp vào `BackgroundTasks`.
- [ ] Dedupe theo `msg_id` hoạt động, và Redis lỗi thì vẫn xử lý.
- [ ] Token được làm mới một lần khi hết hạn, refresh token mới được lưu trước khi dùng.
- [ ] Tin trả lời luôn có disclaimer. `sources` chỉ lấy từ kết quả đã kiểm chứng.
- [ ] Cấp cứu không ghi cache và không ghi memory (kế thừa từ `answer_with_memory`).
- [ ] `tests/test_zalo_webhook.py` có đủ 14 ca và pass, không gọi mạng thật.
- [ ] Tài liệu mục 9 đã được cập nhật.

---

## 7. Phụ thuộc và thứ tự

- Cần `main` đã có `lifespan` với `close_redis` và `close_db_pool` (nhánh `fix/rag-and-ingestion-reliability`).
- Cần `feat/redis-cache` để có `answer_with_memory`, memory theo `user_id` và `get_redis`.
- Cần thêm `respx` vào `requirements-dev.txt` cho test.
- Sau nhánh này: `chore/api-security-cors` (D-01, D-11) nên làm trước khi public domain.

---

## 8. Quyết định cần xác nhận trước khi code

| Câu hỏi | Lựa chọn đề xuất | Phương án khác |
|---|---|---|
| Xử lý nền | `BackgroundTasks` (khớp README, đơn giản) | Hàng đợi bền (RQ, Celery) nếu cần không mất job khi restart |
| Nơi lưu token đã refresh | Redis, bootstrap từ `.env` | Chỉ `.env` (không bền khi refresh xoay vòng), hoặc bảng Postgres |
| Tên file endpoint | `api/v1/zalo.py` (khớp comment router và tài liệu Redis) | `api/v1/zalo_webhook.py` (khớp README) |
| Xác minh chữ ký dùng khóa nào | Theo tài liệu Zalo, có thể là OA Secret Key | App Secret (cần kiểm chứng) |

---

## 9. Cập nhật tài liệu sau khi code xong

Không làm trước khi code chạy được.

- [README.md](../README.md): sửa tên file trong cấu trúc thư mục cho khớp `api/v1/zalo.py`.
- [DATA_FLOW.md](./DATA_FLOW.md) mục 5: thay "chưa triển khai" bằng luồng webhook thực tế.
- [SYSTEM_ARCHITECTURE.md](./SYSTEM_ARCHITECTURE.md) mục 3.4: cập nhật trạng thái Zalo OA.
- [API_DOCUMENTATION.md](./API_DOCUMENTATION.md): thêm `POST /api/v1/zalo/webhook` (dòng 155 hiện ghi không có endpoint Zalo).
- [PROJECT_STATUS.md](./PROJECT_STATUS.md): chuyển mục Zalo OA sang "đã triển khai".
- [TECHNICAL_DEBT.md](./TECHNICAL_DEBT.md): đánh dấu D-04 (đã xử lý), D-16 và D-18 (phần liên quan webhook).
- [PROJECT_OVERVIEW.md](./PROJECT_OVERVIEW.md) dòng 108-109: bỏ ghi chú "thiếu biến này app vẫn không khởi động" nếu đã đúng.
