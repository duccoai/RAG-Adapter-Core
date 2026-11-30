# Medical RAG Zalo - Kiến trúc hệ thống

> Phạm vi: kiến trúc tổng thể, phân tầng và hạ tầng. Chi tiết luồng xử lý: [DATA_FLOW.md](./DATA_FLOW.md).
> Chi tiết bảng và index: [DATABASE_SCHEMA.md](./DATABASE_SCHEMA.md). Chi tiết endpoint: [API_DOCUMENTATION.md](./API_DOCUMENTATION.md).

---

## 1. Sơ đồ tổng thể

Nét liền là đường đã có trong code. Nét đứt là thành phần chưa được kết nối (chỉ có khai báo hoặc hạ tầng).

```mermaid
flowchart LR
    subgraph Clients["Client"]
        C1["HTTP client"]
        C2["Zalo OA webhook"]
        C3["Telegram webhook"]
    end

    subgraph App["FastAPI - app/main.py"]
        MW["Middleware: CORS, X-Process-Time-Ms"]
        EH["Exception handlers: AppBaseException, Exception"]
        HC["GET /health"]
    end

    subgraph API["API v1 - api/v1"]
        CHAT["chat.py: POST /api/v1/chat"]
        WH["Zalo / Telegram: xác thực + enqueue"]
    end

    subgraph Services["Services - app/services"]
        Q["inbound_queue.py: dedup + Redis Stream"]
        W["app/worker.py: consumer group"]
        DIS["inbound_dispatcher.py"]
        RAG["rag_engine.py"]
        EMB["embedding.py"]
        ING["ingestion.py"]
    end

    subgraph Data["Data - app/db"]
        VS["pgvector_store.py: asyncpg pool"]
        RC["redis_cache.py: cache, memory, queue"]
    end

    subgraph Infra["Hạ tầng Docker"]
        PG[("PostgreSQL 16 + pgvector")]
        RD[("Redis 7: AOF + Streams")]
    end

    GEM["Google Gemini API: LLM + Embedding"]
    SCRIPT["scripts/ingest_pdfs.py (CLI)"]

    C1 --> MW --> CHAT
    C1 --> HC
    CHAT --> RAG
    C2 --> MW --> WH
    C3 --> MW --> WH
    WH --> Q --> RC --> RD
    RD --> W --> DIS
    DIS --> RAG
    DIS --> RC
    RAG --> EMB
    EMB --> GEM
    RAG --> GEM
    RAG --> VS
    VS --> PG

    SCRIPT --> ING
    SCRIPT --> RAG
    SCRIPT --> VS

```

---

## 2. Phân tầng

| Tầng | Thư mục / file | Trách nhiệm | Phụ thuộc chính |
|---|---|---|---|
| **Entry & Cross-cutting** | `app/main.py`, `app/core/*` | Khởi tạo app, CORS, đo thời gian xử lý, handler lỗi tập trung, cấu hình | FastAPI, pydantic-settings |
| **API** | `api/v1/router.py`, `api/v1/chat.py`, `api/v1/zalo.py`, `api/v1/telegram.py` | Nhận request; xác thực, parse và enqueue webhook | `app/schemas`, dispatcher, Redis |
| **Worker** | `app/worker.py` | Đọc Redis Stream, chạy xử lý inbound, ACK khi thành công | Redis Streams, dispatcher |
| **Services (Inbound)** | `app/services/inbound_queue.py`, `app/services/inbound_dispatcher.py` | Chống trùng + enqueue nguyên tử; định tuyến xử lý và gửi tin | Redis, `ChannelAdapter`, RAG |
| **Schema** | `app/schemas/chat_schema.py`, `app/schemas/medical.py` | Định nghĩa request, response và output LLM | Pydantic v2 |
| **Services (Business)** | `app/services/rag_engine.py` | Guardrail, điều phối RAG, gọi LLM, fallback model | `embedding`, `pgvector_store`, `google-genai` |
| **Services (Embedding)** | `app/services/embedding.py` | Gọi Gemini Embedding, retry, pacing, phân loại task type | `google-genai`, `tenacity` |
| **Services (Ingestion)** | `app/services/ingestion.py` | PDF -> Markdown -> làm sạch -> chunk 2 tầng | `pymupdf4llm`, LangChain splitters |
| **Data access** | `app/db/pgvector_store.py`, `app/db/redis_cache.py` | Pool asyncpg, DDL, tìm kiếm HNSW; Redis client cho cache, memory và queue | `asyncpg`, `pgvector`, `redis` |
| **Batch / CLI** | `scripts/ingest_pdfs.py` | Điều phối nạp toàn bộ PDF | `ingestion`, `rag_engine`, `pgvector_store` |

### 2.1. Quy tắc phụ thuộc thực tế

```text
api/v1/chat.py ──► services/rag_engine.py ──► services/embedding.py ──► Gemini API
                          │                          
                          ├──────────────────► db/pgvector_store.py ──► PostgreSQL
                          └──────────────────► Gemini API (LLM)

scripts/ingest_pdfs.py ──► services/ingestion.py
                       ──► services/rag_engine.py (ingest_document_chunks, retrieve_medical_contexts)
                       ──► db/pgvector_store.py
```

Lưu ý: `rag_engine.py` đang làm cả việc điều phối RAG lẫn luồng nạp tài liệu (`ingest_document_chunks`) và truy cập DB trực tiếp. Điều này được ghi nhận trong [TECHNICAL_DEBT.md](./TECHNICAL_DEBT.md).

---

## 3. Thành phần hạ tầng

### 3.1. PostgreSQL 16 + pgvector

- Image: `pgvector/pgvector:pg16`, khai báo trong `docker-compose.yml` (service `db`, port 5432).
- Vai trò: lưu **cả** văn bản chunk, metadata (JSONB) và vector embedding trong cùng một bảng. Không có vector DB riêng.
- Extension `vector` được tạo bởi `init_vector_db()`, không phải bởi container.
- Chi tiết: [DATABASE_SCHEMA.md](./DATABASE_SCHEMA.md).

### 3.2. Redis 7

- Image: `redis:7-alpine` (service `redis`, port 6379), bật `--appendonly yes`.
- Biến cấu hình: `REDIS_URL`, `REDIS_KEY_PREFIX` trong `app/core/config.py`.
- Redis lưu hội thoại/cache và inbound stream. `inbound_queue.py` dùng Lua script để claim ID chống trùng và `XADD` nguyên tử.
- Worker dùng consumer group và `XAUTOCLAIM` để nhận lại pending sau `INBOUND_QUEUE_RETRY_DELAY_SECONDS`; giới hạn thời gian xử lý mỗi message bằng `INBOUND_MESSAGE_TIMEOUT_SECONDS`.
- Trạng thái gồm câu trả lời RAG, cờ ghi history idempotent và số chunk đã gửi được lưu theo message ID; lỗi retryable giữ pending, lỗi không retry được hoặc quá `INBOUND_QUEUE_MAX_ATTEMPTS` chuyển vào `<stream>:dead`.
- Đây là xử lý ít nhất một lần: tiến trình có thể gửi thành công rồi dừng trước `XACK`, khiến message được gửi lại.

### 3.3. Google Gemini API

Được dùng cho hai việc, mỗi việc có client riêng:

| Mục đích | Nơi tạo client | Model | Cách gọi |
|---|---|---|---|
| Embedding | `get_genai_client()` trong `embedding.py` (lazy) | `settings.EMBEDDING_MODEL` (mặc định `gemini-embedding-001`) | `client.aio.models.embed_content` |
| Sinh câu trả lời | `client` ở module level trong `rag_engine.py` (khởi tạo khi import) | Chuỗi `LLM_MODELS` | `client.aio.models.generate_content` với JSON schema |

### 3.4. Zalo OA

- Webhook được xác thực và parse trong `api/v1/zalo.py`; message hợp lệ được enqueue vào Redis Stream.
- `ZaloAdapter` gửi câu trả lời từ worker; token được quản lý trong Redis.

---

## 4. Cách các thành phần giao tiếp

| Từ | Đến | Giao thức / cách gọi | Ghi chú |
|---|---|---|---|
| Client | FastAPI | HTTP/JSON | Không có xác thực |
| Zalo / Telegram webhook | FastAPI | HTTP webhook | Kiểm tra chữ ký/secret trước khi parse |
| API webhook | `inbound_queue.enqueue_if_new` | Lua script trên Redis | Claim dedup và `XADD` trong cùng thao tác |
| `app/worker.py` | Redis Stream | Consumer group, `XREADGROUP` / `XAUTOCLAIM` | Lỗi giữ pending; thành công mới `XACK` |
| Worker dispatcher | Channel adapter | Gọi hàm async trong worker process | Lỗi LLM/gửi tin được ném lên worker |
| API `chat.py` | `rag_engine.answer_medical_query` | Gọi hàm async trong cùng process | Tham số `top_k=3`, `similarity_threshold=0.5` được hardcode tại endpoint |
| `rag_engine` | `embedding.embed_queries` | Gọi hàm async | Timeout 6.0s bọc toàn bộ retrieval |
| `embedding` | Gemini Embedding | HTTPS qua `google-genai` | Retry qua `tenacity` |
| `rag_engine` | `pgvector_store.search_similar_vectors` | Gọi hàm async, pool asyncpg | Mỗi truy vấn chạy trong transaction |
| `rag_engine` | Gemini LLM | HTTPS qua `google-genai` | Fallback tuần tự qua `LLM_MODELS` |
| `scripts/ingest_pdfs.py` | Các service | Gọi hàm trực tiếp, chạy tuần tự từng file | Nạp tài liệu vẫn chạy CLI, không đi qua inbound queue |

API và inbound worker chạy trong **các process/container riêng**. Redis Streams là ranh giới bền vững giữa webhook và xử lý; Redis bật AOF trong Docker Compose.

---

## 5. Xử lý lỗi và đo lường

| Cơ chế | Vị trí | Mô tả |
|---|---|---|
| Exception nghiệp vụ | `app/core/exceptions.py` | `AppBaseException(message, status_code, retryable)` |
| Lỗi tạm thời | `TransientServiceException` | Mặc định HTTP 503, `retryable=True` |
| Handler tập trung | `app/main.py` | `app_exception_handler` và `unhandled_exception_handler` |
| Đo thời gian | `app/main.py` | Middleware `add_process_time_header` thêm header `X-Process-Time-Ms` |
| Logging | Module `logging` chuẩn trong từng service | Không có cấu hình tập trung (`app/core/logging.py` trống) |

Chi tiết mã lỗi và format response: [API_DOCUMENTATION.md](./API_DOCUMENTATION.md).

---

## 6. Ràng buộc kiến trúc quan trọng

1. **Số chiều vector cố định theo schema:** `vector({EMBEDDING_DIMENSIONS})` được tạo khi DDL chạy lần đầu. Đổi cấu hình không tự đổi cột đã tồn tại.
2. **Schema không có migration:** mọi thay đổi bảng phải làm thủ công hoặc qua `init_vector_db()`.
3. **Pool DB được tạo lazy:** API và worker đều đóng pool bằng `close_db_pool()` khi tắt.
4. **Model LLM được cấu hình trong code:** danh sách `LLM_MODELS` nằm trong `rag_engine.py`, không đưa qua `Settings`.
