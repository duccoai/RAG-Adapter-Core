# RAG Adapter Core - Hướng dẫn triển khai Redis Memory

Tài liệu này hướng dẫn triển khai nhánh `feat/redis-cache` theo kế hoạch trong [TECHNICAL_DEBT.md](./TECHNICAL_DEBT.md) (mục 4). Phần cuối có tóm tắt nhanh cho Zalo OA Webhook và Docker/Eval để hình dung phạm vi còn lại.

---

## 0. Tóm tắt

"Redis memory" trong dự án này gồm hai phần, dùng chung một kết nối Redis:

| Thành phần | Mục đích | Dữ liệu lưu | Khóa Redis |
|---|---|---|---|
| **Hội thoại theo người dùng** (memory) | Hiểu câu hỏi nối tiếp, ví dụ "còn liều cho trẻ em thì sao?" | N lượt hỏi-đáp gần nhất trong cửa sổ TTL | `medrag:chat_ctx:v4:{domain}:{user_id}` |
| **Cache câu trả lời** (cache) | Giảm độ trễ và chi phí Gemini cho câu hỏi lặp lại | `MedicalResponseSchema` dạng JSON | `medrag:cache:answer:{sha256}` |

Nguyên tắc xuyên suốt: **Redis là tầng tăng tốc và ngữ cảnh, không bao giờ là điều kiện để trả lời**. Redis lỗi thì hệ thống vẫn chạy RAG như hiện tại, chỉ mất memory và cache.

---

## 1. Hiện trạng trong repo

| File | Trạng thái | Ghi chú |
|---|---|---|
| `app/core/config.py` | Có `REDIS_URL` | Thiếu các tham số Redis (TTL, prefix, timeout), xem mục 3 |
| `docker-compose.yml` | Có service `redis` (redis:7-alpine, `--appendonly yes`) | Đã sẵn sàng |
| `requirements.txt` | Có `redis==8.1.0` | Dùng `redis.asyncio` |
| `app/main.py` | Có `lifespan` đóng pool Postgres | Thêm init/close Redis vào đây (D-02 đã đạt) |
| `app/db/redis_cache.py` | **Trống** | Cần viết client Redis |
| `app/models/chat_history.py` | **Trống** | Không cần dùng, memory lưu trên Redis |
| `app/services/rag_engine.py` | Có `answer_medical_query`, `generate_medical_answer` | Cần nhận thêm `history` |
| `api/v1/chat.py` | Gọi thẳng `answer_medical_query` | Cần đi qua lớp memory/cache |
| `tests/` | Chưa có test Redis | Cần thêm `tests/test_chat_memory.py` |

---

## 2. Thiết kế

### 2.1 Luồng xử lý một câu hỏi

```text
POST /api/v1/chat {user_id, message, category}
        │
        ▼
┌──────────────────────────────┐
│ answer_with_memory()         │  app/services/chat_memory_service.py (mới)
└──────────────┬───────────────┘
               │
  1. Guardrail cấp cứu ───────── (có từ khóa) ──► trả cảnh báo ngay, KHÔNG ghi cache
               │
  2. Đọc memory (safe) ──────── Redis lỗi ──► history = []
               │
  3. history rỗng?
       ├── Có: đọc cache (safe) ── HIT ──► trả kết quả, bỏ qua LLM
       └── Không: bỏ qua cache (câu trả lời phụ thuộc hội thoại)
               │
  4. answer_medical_query(query, category, history)   ◄── RAG hiện tại
               │
  5. Ghi cache (safe, chỉ khi history rỗng và không urgency)
               │
  6. Ghi memory (safe): RPUSH user + assistant, LTRIM, EXPIRE
               │
               ▼
        trả MedicalResponseSchema
```

"(safe)" nghĩa là bọc `try/except`, lỗi Redis chỉ ghi log cảnh báo.

### 2.2 Cấu trúc khóa

| Khóa | Kiểu | Nội dung | TTL |
|---|---|---|---|
| `medrag:chat_ctx:v4:{domain}:{user_id}` | LIST | JSON mỗi lượt có `role`, `content`, `created_at`; assistant có thể có `focus` | `REDIS_MEMORY_TTL_SECONDS` (làm mới mỗi lần ghi) |
| `medrag:cache:answer:{hash}` | STRING | `MedicalResponseSchema.model_dump_json()` | `REDIS_CACHE_TTL_SECONDS` |

`hash = sha256(normalize(query) + "|" + (category or "") + "|" + str(top_k))`, trong đó `normalize` là `" ".join(query.casefold().split())`.

Khi Redis miss, lịch sử được đọc từ `chat_turns` giới hạn bởi cửa sổ TTL và số lượt tối đa, rồi cache lại với cùng TTL. Khi đọc Redis, các lượt có `created_at` ngoài cửa sổ cũng bị loại; khóa phiên bản cũ không được migrate và sẽ hết hạn theo TTL.

### 2.3 Quyết định kỹ thuật

| Vấn đề | Quyết định | Lý do |
|---|---|---|
| Cache và memory xung đột | Chỉ cache khi `history` rỗng | Câu trả lời có hội thoại thì không dùng chung được cho người khác |
| Cấp cứu có được cache không | Không | Luồng cấp cứu trả về ngay, không qua cache, tránh lưu cảnh báo lỗi thời |
| Retrieval có dùng history không | Không, chỉ embed câu hỏi hiện tại | Tránh làm nhiễu vector tìm kiếm. Xem rủi ro R-2 ở mục 6 |
| History có được làm nguồn trích dẫn không | Không | `sources` vẫn chỉ được lấy từ `_verify_sources` với tài liệu đã truy xuất (D-10) |
| Redis lỗi | Log cảnh báo, chạy RAG bình thường | Không để Redis làm sập `/api/v1/chat` |
| Nhiều lượt ghi đồng thời | `pipeline(transaction=True)` gồm RPUSH, LTRIM, EXPIRE | Một lệnh atomic, không để danh sách vượt giới hạn |
| Kiểu dữ liệu | `decode_responses=True` | Tránh `bytes` khi `json.loads` |
| Timeout Redis | `socket_timeout = REDIS_SOCKET_TIMEOUT` (2s) | Redis treo không được kéo dài deadline 30s của RAG |

---

## 3. Cấu hình

### 3.1 Thêm vào `app/core/config.py`

Thay khối `# Redis Configuration` hiện tại bằng:

```python
    # Redis Configuration
    REDIS_URL: str = 'redis://localhost:6379/0'
    REDIS_KEY_PREFIX: str = "medrag"           # Tiền tố mọi khóa, tránh đụng khóa của dự án khác
    REDIS_SOCKET_TIMEOUT: float = 2.0          # Timeout kết nối và thao tác Redis (giây)
    REDIS_MEMORY_MAX_TURNS: int = 5            # Số lượt hỏi-đáp giữ lại cho mỗi user
    REDIS_MEMORY_MAX_CHARS: int = 500          # Cắt mỗi nội dung lịch sử để không phình prompt
    REDIS_MEMORY_TTL_SECONDS: int = 86400      # Hội thoại hết hạn sau 24 giờ không hoạt động
    REDIS_CACHE_TTL_SECONDS: int = 3600        # Cache câu trả lời sống 1 giờ
```

### 3.2 Thêm vào `.env.example`

```dotenv
# Redis Configuration
REDIS_URL="redis://localhost:6379/0"
REDIS_KEY_PREFIX="medrag"
REDIS_SOCKET_TIMEOUT=2.0
REDIS_MEMORY_MAX_TURNS=5
REDIS_MEMORY_MAX_CHARS=500
REDIS_MEMORY_TTL_SECONDS=86400
REDIS_CACHE_TTL_SECONDS=3600
```

> Lưu ý khi chạy app trong Docker Compose: `REDIS_URL` phải là `redis://redis:6379/0` (tên service), không phải `localhost`.

---

## 4. Các bước triển khai

Làm theo thứ tự. Mỗi bước nên là một commit riêng, và app phải khởi động được sau mỗi commit.

### Bước 1: Client Redis, `app/db/redis_cache.py`

```python
import logging

from redis.asyncio import Redis

from app.core.config import settings

logger = logging.getLogger(__name__)

# Một client dùng chung cho toàn app, giống cách pgvector_store giữ _pool
_client: Redis | None = None


def get_redis() -> Redis:
    """Tạo hoặc tái sử dụng client Redis bất đồng bộ."""
    global _client
    if _client is None:
        _client = Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=settings.REDIS_SOCKET_TIMEOUT,
            socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
        )
    return _client


async def init_redis() -> None:
    """Ping khi khởi động. Redis chưa sẵn sàng chỉ cảnh báo, không chặn server."""
    try:
        await get_redis().ping()
    except Exception as exc:  # noqa: BLE001 - Redis là tầng tùy chọn
        logger.warning("Redis chưa sẵn sàng khi khởi động, memory và cache tạm tắt: %s", exc)


async def close_redis() -> None:
    """Đóng client khi server tắt."""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
```

### Bước 2: Gắn vào vòng đời app, `app/main.py`

Thêm import và hai dòng trong `lifespan` (cạnh `init_vector_db` và `close_db_pool`):

```python
from app.db.redis_cache import close_redis, init_redis

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_vector_db()
    await init_redis()
    yield
    await close_redis()
    await close_db_pool()
```

### Bước 3: Lớp memory, `app/services/chat_memory.py` (tệp mới)

```python
import json
import logging

from app.core.config import settings
from app.db.redis_cache import get_redis

logger = logging.getLogger(__name__)


def _memory_key(user_id: str) -> str:
    return f"{settings.REDIS_KEY_PREFIX}:memory:{user_id}"


def _clip(text: str) -> str:
    limit = settings.REDIS_MEMORY_MAX_CHARS
    return text if len(text) <= limit else text[:limit] + "..."


async def load_history(user_id: str) -> list[dict[str, str]]:
    """Trả về lịch sử theo thứ tự cũ -> mới. Lỗi Redis trả về danh sách rỗng."""
    try:
        raw_items = await get_redis().lrange(_memory_key(user_id), 0, -1)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không đọc được memory (user_id=%s): %s", user_id, exc)
        return []
    return [json.loads(item) for item in raw_items]


async def append_turn(user_id: str, question: str, answer: str) -> None:
    """Ghi một lượt hỏi-đáp, giữ tối đa REDIS_MEMORY_MAX_TURNS lượt, làm mới TTL."""
    key = _memory_key(user_id)
    max_items = settings.REDIS_MEMORY_MAX_TURNS * 2  # mỗi lượt là 2 phần tử
    turns = [
        json.dumps({"role": "user", "content": _clip(question)}, ensure_ascii=False),
        json.dumps({"role": "assistant", "content": _clip(answer)}, ensure_ascii=False),
    ]
    try:
        async with get_redis().pipeline(transaction=True) as pipe:
            pipe.rpush(key, *turns)
            pipe.ltrim(key, -max_items, -1)
            pipe.expire(key, settings.REDIS_MEMORY_TTL_SECONDS)
            await pipe.execute()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không ghi được memory (user_id=%s): %s", user_id, exc)


async def clear_history(user_id: str) -> None:
    """Xóa hội thoại của một user (dùng cho endpoint reset ở bước 7)."""
    await get_redis().delete(_memory_key(user_id))
```

### Bước 4: Nhận `history` trong RAG, `app/services/rag_engine.py`

Chỉ thay đổi chữ ký và cách ghép prompt. Logic guardrail, fallback model và `_verify_sources` giữ nguyên.

1. `generate_medical_answer` thêm tham số `history: list[dict[str, str]] | None = None`.
2. Dựng phần lịch sử, đặt **trước** Context và ghi rõ không dùng làm nguồn:

```python
def _format_history(history: list[dict[str, str]] | None) -> str:
    """Chỉ dùng để hiểu câu hỏi nối tiếp. Không phải nguồn trích dẫn."""
    if not history:
        return ""
    lines = [
        f"{'Người dùng' if turn['role'] == 'user' else 'Trợ lý'}: {turn['content']}"
        for turn in history
    ]
    return (
        "Lịch sử hội thoại gần đây (chỉ để hiểu ngữ cảnh, KHÔNG dùng làm nguồn trích dẫn):\n"
        + "\n".join(lines)
        + "\n\n"
    )
```

3. Trong `generate_medical_answer`, đổi `full_prompt`:

```python
    full_prompt = (
        f"{_format_history(history)}"
        f"Context:\n{context_str}\n\n"
        f"Câu hỏi của người dùng: {query}"
    )
```

4. `answer_medical_query` thêm `history: list[dict[str, str]] | None = None` và truyền xuống `generate_medical_answer(..., history=history)`. Retrieval vẫn chỉ dùng `query`.

### Bước 5: Điều phối memory và cache, `app/services/chat_memory_service.py` (tệp mới)

```python
import hashlib
import logging

from app.core.config import settings
from app.db.redis_cache import get_redis
from app.schemas.medical import MedicalResponseSchema
from app.services.chat_memory import append_turn, load_history
from app.services.rag_engine import answer_medical_query, check_input_guardrail

logger = logging.getLogger(__name__)


def _cache_key(query: str, category: str | None, top_k: int) -> str:
    normalized = " ".join(query.casefold().split())
    digest = hashlib.sha256(f"{normalized}|{category or ''}|{top_k}".encode("utf-8")).hexdigest()
    return f"{settings.REDIS_KEY_PREFIX}:cache:answer:{digest}"


async def _get_cached(key: str) -> MedicalResponseSchema | None:
    try:
        raw = await get_redis().get(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không đọc được cache: %s", exc)
        return None
    return MedicalResponseSchema.model_validate_json(raw) if raw else None


async def _set_cached(key: str, result: MedicalResponseSchema) -> None:
    try:
        await get_redis().set(key, result.model_dump_json(), ex=settings.REDIS_CACHE_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không ghi được cache: %s", exc)


async def answer_with_memory(
    user_id: str,
    message: str,
    category: str | None = None,
    top_k: int = 3,
    similarity_threshold: float = 0.5,
) -> MedicalResponseSchema:
    """Điều phối: guardrail -> memory -> cache -> RAG -> ghi cache -> ghi memory."""
    emergency = check_input_guardrail(message)
    if emergency:
        return emergency

    history = await load_history(user_id)
    cache_key = _cache_key(message, category, top_k)

    if not history:
        cached = await _get_cached(cache_key)
        if cached is not None:
            return cached

    result = await answer_medical_query(
        query=message,
        top_k=top_k,
        similarity_threshold=similarity_threshold,
        category_filter=category,
        history=history,
    )

    if not history and not result.urgency_flag:
        await _set_cached(cache_key, result)
    await append_turn(user_id, question=message, answer=result.answer)
    return result
```

Lưu ý: nhánh cấp cứu `return emergency` ở đầu hàm không ghi memory. Đây là quyết định có chủ đích để cảnh báo không nằm trong hội thoại. Nếu muốn ghi lại, đổi thành `await append_turn(...)` trước `return`.

### Bước 6: Đổi endpoint, `api/v1/chat.py`

Thay lời gọi `answer_medical_query` bằng:

```python
from app.services.chat_memory_service import answer_with_memory

@router.post("", response_model=ChatResponse, summary="Tư vấn y tế qua RAG & LLM Guardrail")
async def chat_with_bot(payload: ChatRequest):
    ai_result = await answer_with_memory(
        user_id=payload.user_id,
        message=payload.message,
        category=payload.category,
    )
    return ChatResponse(
        reply=ai_result.answer,
        recommended_dosage=ai_result.recommended_dosage,
        sources=ai_result.sources,
        disclaimer=ai_result.disclaimer,
        urgency_flag=ai_result.urgency_flag,
        is_mock=False,
    )
```

`ChatRequest` và `ChatResponse` không đổi, nên client hiện tại không bị ảnh hưởng.

### Bước 7 (tùy chọn): Endpoint xóa memory

Thêm vào `api/v1/chat.py` (hoặc router riêng):

```python
from pydantic import BaseModel, Field
from app.services.chat_memory import clear_history

class ResetMemoryRequest(BaseModel):
    user_id: str = Field(..., min_length=1)

@router.post("/memory/reset", summary="Xóa lịch sử hội thoại của một người dùng")
async def reset_memory(payload: ResetMemoryRequest):
    await clear_history(payload.user_id)
    return {"success": True}
```

Lưu ý: `clear_history` không bọc `try/except`, nên lỗi Redis sẽ đi tới `unhandled_exception_handler` (500). Có thể chấp nhận vì đây là thao tác quản trị.

### Bước 8: Kiểm thử, `tests/test_chat_memory.py`

Dùng Redis thật từ `docker-compose` (đúng hướng D-19: test tích hợp, không mock Redis). Các ca cần có:

| # | Ca kiểm thử | Kỳ vọng |
|---|---|---|
| 1 | `append_turn` rồi `load_history` | Đúng thứ tự cũ -> mới, đủ cặp user/assistant |
| 2 | Ghi nhiều hơn `REDIS_MEMORY_MAX_TURNS` lượt | Chỉ giữ lượt mới nhất |
| 3 | Sau `append_turn` | `TTL` của khóa > 0 và <= `REDIS_MEMORY_TTL_SECONDS` |
| 4 | Nội dung dài hơn `REDIS_MEMORY_MAX_CHARS` | Bị cắt và có `...` |
| 5 | Redis không kết nối (đặt `REDIS_URL` sai, hoặc monkeypatch `get_redis` ném lỗi) | `answer_with_memory` vẫn trả kết quả, không ném lỗi |
| 6 | Hai câu hỏi giống nhau, không có history (gọi `clear_history` giữa hai lần vì lần 1 đã ghi memory) | Lần 2 lấy từ cache, không gọi `answer_medical_query` (monkeypatch đếm lời gọi) |
| 7 | Câu hỏi cấp cứu | Trả cảnh báo, không có khóa cache nào được tạo |
| 8 | Có history | Không đọc và không ghi cache |
| 9 | `sources` trả về | Chỉ nằm trong tập nguồn đã truy xuất |

Chạy trước khi gộp:

```powershell
docker-compose up -d db redis
pytest tests/test_chat_memory.py -v
```

Xóa khóa thử nghiệm sau test để không làm bẩn dữ liệu thật: quét theo prefix `medrag:*` trong môi trường test, hoặc dùng một `REDIS_KEY_PREFIX` riêng cho test (ví dụ `medrag_test`).

### Bước 9: Cập nhật tài liệu

Sau khi code xong, đồng bộ các mục sau (không làm trước khi code chạy được):

- [SYSTEM_ARCHITECTURE.md](./SYSTEM_ARCHITECTURE.md) mục 3.2: bỏ "không có code nào kết nối Redis".
- [DATA_FLOW.md](./DATA_FLOW.md) mục 6: bỏ "không có cache, Redis chưa được kết nối", thêm luồng memory và cache.
- [DATABASE_SCHEMA.md](./DATABASE_SCHEMA.md) dòng 15 và 154: cập nhật trạng thái Redis.
- [PROJECT_STATUS.md](./PROJECT_STATUS.md) mục Redis: chuyển sang "đã triển khai".
- [TECHNICAL_DEBT.md](./TECHNICAL_DEBT.md) D-14 (phần Redis): đánh dấu đã xử lý.

---

## 5. Kiểm thử thủ công qua Swagger

1. `docker-compose up -d db redis`, rồi chạy app.
2. Mở `http://localhost:8000/docs`, gọi `POST /api/v1/chat` với `user_id = "u1"`, `message = "Sốt xuất huyết dùng thuốc gì để hạ sốt?"`.
3. Kiểm tra cache hit bằng một `user_id` mới (ví dụ `u2`), vì `u1` đã có history ở bước 2 và logic bỏ qua cache khi có history. Gọi lần 1 rồi lần 2 với `u2` và câu hỏi giống nhau: lần 2 phải nhanh hơn rõ rệt. Muốn kiểm tra lại với `u1`, gọi `POST /api/v1/chat/memory/reset` trước.
4. Gọi tiếp `message = "Còn liều cho trẻ em thì sao?"` với cùng `user_id = "u1"`: câu trả lời phải hiểu "trẻ em" thuộc về sốt xuất huyết. Nếu retrieval không tìm thấy, đây là rủi ro R-2.
5. Kiểm tra Redis:

```powershell
docker exec -it medical-rag-redis redis-cli LRANGE medrag:memory:u1 0 -1
docker exec -it medical-rag-redis redis-cli TTL medrag:memory:u1
docker exec -it medical-rag-redis redis-cli KEYS "medrag:cache:*"
```

6. Tắt container Redis (`docker-compose stop redis`), gọi lại `/api/v1/chat`: phải vẫn trả 200 và có cảnh báo trong log.

---

## 6. Rủi ro và cách xử lý

| ID | Rủi ro | Mức | Cách xử lý |
|---|---|---|---|
| R-1 | Lịch sử làm LLM bịa nguồn hoặc liều | Cao | Giữ nguyên `_verify_sources`. Ghi rõ trong prompt rằng lịch sử không phải nguồn. Test ca 9 |
| R-2 | Câu hỏi nối tiếp không có từ khóa để retrieval (ví dụ "còn người lớn thì sao?") | Trung bình | Phiên bản đầu: nối câu hỏi trước vào query embedding. Phiên bản sau: dùng LLM viết lại câu hỏi độc lập (thêm một lần gọi, tăng độ trễ) |
| R-3 | Cache trả câu trả lời cũ sau khi nạp lại tài liệu | Trung bình | Thêm phiên bản tài liệu vào khóa cache, hoặc xóa `medrag:cache:*` sau mỗi lần ingest |
| R-4 | Prompt phình khi history dài | Thấp | `REDIS_MEMORY_MAX_TURNS` và `REDIS_MEMORY_MAX_CHARS` |
| R-5 | Dữ liệu y tế cá nhân nằm trong Redis | Trung bình | `REDIS_MEMORY_TTL_SECONDS` ngắn, không lưu tên hay thông tin định danh, bật `requirepass` trước khi public |
| R-6 | Redis chậm làm tăng deadline RAG | Thấp | `REDIS_SOCKET_TIMEOUT = 2.0`, mọi lệnh bọc `try/except` |
| R-7 | Cùng `user_id` nhiều thiết bị ghi đè nhau | Thấp | Chấp nhận ở giai đoạn này. Ghi chú trong API doc |

---

## 7. Definition of Done

- [ ] `app/db/redis_cache.py` có `get_redis`, `init_redis`, `close_redis`; `main.py` gọi init và close trong `lifespan`.
- [ ] `Settings` và `.env.example` có đủ 7 tham số Redis, không còn giá trị cứng trong code.
- [ ] `/api/v1/chat` hoạt động có memory và cache, `ChatRequest` và `ChatResponse` không đổi.
- [ ] Redis tắt thì `/api/v1/chat` vẫn trả 200 và log cảnh báo.
- [ ] Cấp cứu không ghi cache và không ghi memory.
- [ ] `tests/test_chat_memory.py` có đủ 9 ca và pass với Redis thật.
- [ ] `sources` vẫn được kiểm chứng bằng `_verify_sources`, không có nguồn từ lịch sử.
- [ ] Tài liệu mục 9 đã được cập nhật.

---

## 8. Tóm tắt nhanh: Zalo OA Webhook (chưa làm)

Trạng thái: `app/schemas/zalo.py`, `app/services/zalo_service.py`, `tests/test_zalo_webhook.py` đều trống. `api/v1/router.py` có dòng comment chờ `zalo.router`. `ZALO_APP_SECRET` và `ZALO_OA_ACCESS_TOKEN` đã là tùy chọn trong config.

Luồng dự kiến:

```text
Zalo OA ──POST webhook──► api/v1/zalo.py
                            │ 1. Xác minh chữ ký (app/core/security.py, dùng ZALO_APP_SECRET)
                            │ 2. Lọc event loại user_send_text, bỏ qua event khác
                            │ 3. Trả 200 OK ngay (Zalo có thời gian chờ ngắn, D-06)
                            ▼
                    BackgroundTasks
                            │ answer_with_memory(user_id=sender_id, message=text)
                            │ user_id = Zalo user_id, nhờ đó memory Redis hoạt động sẵn
                            ▼
                    zalo_service.send_text(...)
                            │ Gửi qua Zalo OpenAPI, header access_token = ZALO_OA_ACCESS_TOKEN
```

Việc cần làm:

- Tạo `app/schemas/zalo.py` cho payload webhook (theo tài liệu Zalo for Developers hiện hành).
- Viết xác minh chữ ký trong `security.py`. Công thức MAC và tên header phải kiểm tra lại trên trang tài liệu Zalo trước khi code.
- Viết `zalo_service.py` gửi tin, và `api/v1/zalo.py` nhận webhook.
- Xử lý làm mới access token của OA (token có thời hạn, cần refresh token). Đây là điểm dễ bị bỏ sót.
- Test trong `tests/test_zalo_webhook.py`: sai chữ ký trả 401, event không hỗ trợ trả 200 và không gọi RAG.
- Gắn `zalo.router` vào `api/v1/router.py`.

Phụ thuộc: nên làm sau Redis memory, vì webhook dùng `sender_id` làm `user_id` cho memory.

---

## 9. Tóm tắt nhanh: Docker và Eval (chưa làm)

### 9.1 Docker

- `docker-compose.yml` hiện chỉ có `db` và `redis`. `Dockerfile` trống.
- Cần: `Dockerfile` cho app (base `python:3.11-slim` hoặc phiên bản đã kiểm chứng, cài `requirements.txt`, chạy `uvicorn app.main:app --host 0.0.0.0 --port 8000`).
- Thêm service `app` vào compose, `depends_on` `db` và `redis` với `condition: service_healthy`, `REDIS_URL=redis://redis:6379/0`, `POSTGRES_SERVER=db`.
- Thêm `.dockerignore` (loại `venv/`, `.env`, `data/`, `__pycache__/`).
- Lưu ý: `COMMANDS.md` ghi `python main.py`, nhưng repo không có `main.py` ở gốc. Lệnh đúng là `uvicorn app.main:app`.

### 9.2 Eval

Chưa có bộ đánh giá nào (xem [PROJECT_STATUS.md](./PROJECT_STATUS.md) mục 6). Đề xuất:

- Bộ câu hỏi `tests/eval/golden_set.jsonl`, mỗi dòng gồm: `question`, `expected_source` (hoặc rỗng nếu phải từ chối), `must_refuse` (bool), `is_emergency` (bool).
- Script `scripts/run_eval.py` đo các chỉ số:
  - Retrieval hit@3: `expected_source` có nằm trong `sources` truy xuất không.
  - Citation hợp lệ: mọi `sources` trả về đều thuộc tập đã truy xuất.
  - Từ chối đúng: `must_refuse` khớp với kết quả.
  - Cấp cứu: mọi câu `is_emergency` đều có `urgency_flag = true`. Đây là chỉ số quan trọng nhất, cần đạt 100%.
  - Độ trễ p50 và p95.
- Ghi kết quả vào `docs/_audit/eval_report_<timestamp>.md` để so sánh giữa các lần đổi model hoặc tham số (D-24).
- Chạy trong Docker: `docker-compose run --rm app python scripts/run_eval.py`.

Phụ thuộc: nên làm sau khi có Dockerfile, để kết quả đánh giá tái lập được trên máy khác.

---

## 10. Thứ tự đề xuất

1. Redis memory (mục 4, bước 1 đến 9).
2. Zalo OA webhook (mục 8).
3. Eval suite (mục 9.2).
4. Dockerfile và đóng gói đầy đủ (mục 9.1), làm cuối cùng theo D-21.
