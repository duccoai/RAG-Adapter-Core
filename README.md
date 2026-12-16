# RAG Adapter Core

Backend RAG (Retrieval-Augmented Generation) đa kênh. Một pipeline truy xuất tài liệu và sinh câu trả lời bằng Gemini được dùng chung cho nhiều kênh giao tiếp: HTTP API, Zalo OA và Telegram Bot. Mỗi kênh được cắm vào qua một **ChannelAdapter** riêng, nên thêm kênh mới không cần sửa logic RAG.

Tài liệu nạp vào hệ thống là PDF bất kỳ. Repo đi kèm một tài liệu PDF về triệu chứng bệnh tại nhà thuốc, chỉ dùng để thử nghiệm, không phải nội dung cố định của dự án.

---

## Điểm nổi bật

- **Kiến trúc đa kênh:** `ChannelAdapter` là một Protocol thống nhất gồm xác thực webhook, phân tích sự kiện, gửi tin và giới hạn độ dài. Zalo và Telegram đều implement interface này và được đăng ký qua registry.
- **Xử lý webhook bền vững:** xác thực chữ ký (Zalo) hoặc secret token (Telegram), sau đó ghi sự kiện vào Redis Streams cùng thao tác chống trùng nguyên tử. Worker độc lập xử lý và chỉ `XACK` khi LLM và gửi tin thành công; sự kiện lỗi được giữ lại để retry.
- **Trả lời có căn cứ:** chỉ dùng các đoạn tài liệu truy xuất được. Nếu không có đoạn nào vượt ngưỡng similarity 0.5, hệ thống từ chối trả lời thay vì để LLM tự suy đoán.
- **Đầu ra có cấu trúc:** câu trả lời được ép theo JSON schema bằng Pydantic, gồm nội dung, nguồn, cảnh báo và trường `urgency_flag`.
- **Bộ nhớ hội thoại và cache:** lịch sử hỏi-đáp theo người dùng lưu trong Redis với TTL. Câu trả lời cho câu hỏi không có ngữ cảnh được cache.
- **Fallback model LLM:** khi model chính quá tải (429, 503, 504), hệ thống chuyển sang model dự phòng theo thứ tự cấu hình.
- **Xử lý lỗi thống nhất:** exception có cờ `retryable`, handler tập trung trả JSON đồng nhất cho client.

---

## Phạm vi và giới hạn

Với profile phụng vụ, câu trả lời dựa trên các đoạn tài liệu được truy xuất, không phải phép rà soát hay thống kê toàn bộ PDF:

- **Top-k là số đoạn tối đa được lấy để làm ngữ cảnh**, không phải số nhà thờ hoặc số giờ lễ được đảm bảo trả về. Với profile liturgy, top-k mặc định là 5.
- Thông báo giới hạn chỉ được gắn khi đã lấy đủ top-k đoạn và độ trải điểm similarity nằm trong `truncation_margin` (mặc định khởi đầu `0.05`). Đây là heuristic, không bảo đảm danh sách đầy đủ.
- Với câu hỏi số lượng, câu trả lời chỉ nên nêu các mục tìm thấy và nói rõ đó là kết quả truy xuất; không khẳng định tổng số hay mức đầy đủ.
- Chạy `python scripts/sweep_threshold.py --margin-sweep` trên tập dev để đo tỷ lệ thông báo theo `expected_scope`: lookup cần gần 0%, listing/count cần cao. Chỉ cập nhật margin khi một giá trị đạt các tiêu chí đo đã nêu; lần chạy hiện tại chưa tìm được giá trị đạt đồng thời các tiêu chí này ở threshold `0.64`.
- Để tra cứu hữu ích hơn, hãy hỏi theo một khu vực cụ thể hoặc về một nhà thờ cụ thể, chẳng hạn: “Các nhà thờ ở Quận 1 có những giờ lễ Chúa Nhật nào?”

Các giới hạn này được cấu hình theo profile phụng vụ; top-k của câu hỏi liệt kê có thể được điều chỉnh trong cấu hình profile.

---

## Kiến trúc

```text
  HTTP client ─────────────► POST /api/v1/chat ────────────────┐
  Zalo OA ───webhook───────► POST /api/v1/zalo/webhook ───┐
  Telegram ──webhook───────► POST /api/v1/telegram/webhook┤
                                                          ▼
             Xác thực + chống trùng nguyên tử + Redis Stream
                                                          ▼
                    Worker độc lập (Redis consumer group)
                                                          ▼
                    ChannelAdapter + Dispatcher: kiểm tra độ dài
                                                          ▼
                       Lịch sử hội thoại + cache câu trả lời (Redis)
                                                          ▼
              Embedding Gemini (RETRIEVAL_QUERY) ──► pgvector (HNSW, cosine)
                                                          ▼
                 Top-k đoạn, ngưỡng similarity >= 0.5 (không có ⇒ từ chối)
                                                          ▼
              LLM Gemini, JSON schema, fallback qua chuỗi model dự phòng
                                                          ▼
                      Trả lời kèm nguồn, gửi lại qua adapter của kênh
```

Nạp tài liệu chạy độc lập qua CLI:

```text
  data/raw_pdfs/*.pdf ──► PDF → Markdown (pymupdf4llm)
                      ──► làm sạch, chuẩn hóa lỗi font tiếng Việt
                      ──► chunk 2 tầng: theo tiêu đề Markdown rồi theo ký tự, kèm breadcrumb
                      ──► embedding (RETRIEVAL_DOCUMENT) ──► upsert vào pgvector
```

### Thêm một kênh mới

1. Tạo package `app/channels/<tên-kênh>/` với một class adapter có các thành phần: `name`, `max_message_chars`, `dedup_ttl_seconds`, `verify_request`, `parse_update` và `send_text`.
2. Đăng ký adapter trong `initialize_adapters()` ở [app/channels/registry.py](./app/channels/registry.py).
3. Thêm router webhook trong `api/v1/` và include vào [api/v1/router.py](./api/v1/router.py).

Dispatcher và pipeline RAG không cần thay đổi.

Chi tiết thiết kế nằm trong [docs/](./docs/), ví dụ [SYSTEM_ARCHITECTURE.md](./docs/SYSTEM_ARCHITECTURE.md) và [TECHNICAL_DECISIONS.md](./docs/TECHNICAL_DECISIONS.md).


### Vận hành Phát triển & Triển khai Lưu ý
- **Lệnh Dev (`TRUNCATE chat_turns`, `FLUSHALL`):** Các lệnh xóa dữ liệu hội thoại (`TRUNCATE chat_turns` trên PostgreSQL) và xóa cache (`FLUSHALL` trên Redis) **chỉ dành riêng cho môi trường phát triển (dev)**. Tuyệt đối không đưa vào script triển khai (deploy) production.
- **Tiến trình Python cục bộ trên Windows:** Trước khi chạy hoặc kiểm thử qua Docker, cần dừng toàn bộ các tiến trình Python đang chạy cục bộ để tránh xung đột cổng hoặc tài nguyên (`Get-Process python`).
- **Docker Compose Build sạch:** Luôn chạy `docker compose up -d --build` để tạo lại image sạch, đảm bảo đồng bộ hoàn toàn mã nguồn giữa service `app` và `worker`.

## Live Demo (Telegram Channel)

Các ảnh dưới đây minh họa luồng xử lý thực tế của bot Telegram, từ bộ nhớ hội thoại và truy xuất tài liệu đến các lớp bảo vệ đầu vào.

### Multi-turn RAG và Redis Conversation Memory

Lịch sử hội thoại của người dùng được lưu trong Redis để duy trì ngữ cảnh qua nhiều lượt. Câu trả lời kết hợp các đoạn tài liệu được truy xuất, trích dẫn nguồn và kèm lưu ý y khoa.

<p align="center"><img src="docs/images/demo-redis-memory.png" alt="Telegram multi-turn RAG reply with Redis conversation memory, cited sources, and a medical disclaimer" width="480" /></p>

### Emergency Input Guardrail

Guardrail kiểm tra từ khóa nguy hiểm trước khi truy vấn cơ sở dữ liệu hoặc gọi LLM, giúp phát cảnh báo cấp cứu 115 tức thì với 0 ms truy vấn DB và 0 token LLM.

<p align="center"><img src="docs/images/demo-safety-guardrail.png" alt="Emergency input guardrail detecting dangerous keywords and showing an immediate 115 emergency warning" width="480" /></p>

### Channel Adapter và InboundDispatcher: kiểm soát đầu vào

Channel Adapter tự động từ chối nội dung không phải văn bản như sticker; InboundDispatcher chặn tin nhắn quá ngắn hoặc quá dài trước khi đưa vào pipeline RAG.

<p align="center"><img src="docs/images/demo-edge-cases-1.png" alt="Telegram adapter rejecting non-text sticker input" width="480" /></p>
<p align="center"><img src="docs/images/demo-edge-cases-2.png" alt="InboundDispatcher rejecting messages that are too short or too long" width="480" /></p>

---

## Công nghệ

| Nhóm | Công nghệ |
|---|---|
| Ngôn ngữ | Python 3.10+ |
| Web framework | FastAPI, Uvicorn |
| Dữ liệu và cấu hình | Pydantic v2, pydantic-settings |
| Cơ sở dữ liệu | PostgreSQL 16, pgvector (HNSW, cosine), asyncpg |
| Cache và bộ nhớ | Redis 7 |
| AI | Google Gemini (embedding và sinh câu trả lời), google-genai |
| Xử lý tài liệu | pymupdf4llm, pypdf, LangChain text splitters |
| HTTP client | httpx, tenacity (retry) |
| Kiểm thử | pytest, pytest-asyncio |
| Hạ tầng cục bộ | Docker Compose |

---

## Cấu trúc thư mục

```text
.
├── api/v1/
│   ├── chat.py            POST /api/v1/chat, POST /api/v1/chat/memory/reset
│   ├── zalo.py            POST /api/v1/zalo/webhook
│   ├── telegram.py        POST /api/v1/telegram/webhook
│   └── router.py          Gom các router vào /api/v1
├── app/
│   ├── main.py            Khởi tạo FastAPI, lifespan, middleware, handler lỗi, /health
│   ├── worker.py          Worker Redis Streams độc lập cho webhook inbound
│   ├── core/              Cấu hình (Settings) và exception dùng chung
│   ├── channels/
│   │   ├── base.py        Protocol ChannelAdapter và InboundMessage
│   │   ├── registry.py    Đăng ký và tra cứu adapter theo tên kênh
│   │   ├── zalo/          Adapter, client gửi tin, token store, schema webhook
│   │   └── telegram/      Adapter, client Bot API, schema Update, xác thực secret
│   ├── db/                Connection pool, DDL, upsert và tìm kiếm vector
│   ├── schemas/           Schema request/response và output LLM
│   └── services/          RAG, embedding, ingestion, conversation memory, inbound queue/dispatcher
├── scripts/
│   ├── ingest_pdfs.py          Nạp toàn bộ PDF trong data/raw_pdfs
│   └── set_telegram_webhook.py Đăng ký webhook Telegram (chạy một lần)
├── tests/                 Test pytest cho RAG, adapter và webhook, ingestion, bộ nhớ
├── docs/                  Tài liệu kỹ thuật
├── docker-compose.yml     API, worker, PostgreSQL + pgvector và Redis
├── .env.example           Mẫu biến môi trường
└── requirements.txt       Phụ thuộc Python
```

---

## Chạy bằng Docker Compose

Các lệnh dưới đây dành cho Windows PowerShell. Tạo `.env` từ `.env.example`, rồi điền `GEMINI_API_KEY` và `POSTGRES_PASSWORD`.

```powershell
Copy-Item .env.example .env
docker compose up -d --build
docker compose ps
Invoke-RestMethod http://localhost:8000/health
```

Webhook chỉ xác thực và enqueue vào Redis Streams; nếu Redis không nhận được message, webhook trả 503 để nhà cung cấp thử gửi lại. Worker chạy riêng trong service `worker`, lưu kết quả RAG và tiến độ gửi theo message ID để retry không gọi RAG lại hoặc ghi lịch sử lặp. Lỗi tạm thời được giữ pending; sau 3 lần lỗi hoặc lỗi không retry được, message được chuyển vào stream `<inbound-stream>:dead` rồi ACK. Worker giới hạn thời gian xử lý mỗi message ở 120 giây, thấp hơn idle reclaim mặc định 180 giây. Gửi thành công nhưng worker dừng trước khi lưu tiến độ vẫn có thể khiến một phần tin được gửi trùng (at-least-once).

Đặt các PDF cần nạp vào `data/raw_pdfs/`, rồi chạy ingestion bên trong container:

```powershell
docker compose exec app python scripts/ingest_pdfs.py
```

Sau khi ingestion hoàn tất, gọi API chat:

```powershell
Invoke-RestMethod -Method Post `
  -Uri http://localhost:8000/api/v1/chat `
  -ContentType "application/json" `
  -Body '{"user_id":"user-001","message":"Tóm tắt nội dung chính của tài liệu."}'
```

PostgreSQL và Redis chỉ được publish trên loopback (`127.0.0.1`). Dừng dịch vụ bằng `docker compose down`; thêm `-v` nếu muốn xóa cả dữ liệu database và Redis.

### Chạy API trực tiếp trên máy (phát triển)

Các lệnh dưới đây dành cho Windows PowerShell. Với macOS hoặc Linux, thay `.\.venv\Scripts\Activate.ps1` bằng `source .venv/bin/activate`.

```powershell
docker compose up -d db redis
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python scripts/ingest_pdfs.py
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Chạy worker trong một cửa sổ PowerShell khác:

```powershell
.\.venv\Scripts\Activate.ps1
python -m app.worker
```

Script tự tạo extension `vector`, bảng vector khai báo bằng `vector_table` trong domain profile và chỉ mục HNSW. Nên hoàn tất ingestion trước khi gọi `/api/v1/chat`, vì ứng dụng không tự nạp dữ liệu. Mở `http://localhost:8000/docs` để dùng Swagger UI.

Chạy test:

```powershell
pytest
```

---

## Đổi miền (Domain Switching)

Có thể chuyển sang miền dữ liệu mới bằng cấu hình, không cần sửa code lõi:

1. Tạo profile và thư mục PDF bằng script:

   ```text
   python scripts/new_domain.py <ten_mien>
   ```

   Trả lời các câu hỏi để tạo `config/domains/<ten_mien>/` từ mẫu `default`. Sau đó điều chỉnh chỉ dẫn trong prompt nếu miền mới cần quy tắc riêng.

2. Trong `.env`, chọn profile mới:

   ```dotenv
   DOMAIN_PROFILE=<ten_mien>
   DOMAIN_PROFILE_DIR=config/domains
   ```

   Thay `<ten_mien>` bằng tên thư mục đã tạo. Để `VECTOR_TABLE_NAME` chưa đặt để hệ thống dùng `vector_table` của profile.

3. Chép PDF vào `data/raw_pdfs/<ten_mien>/`, rồi từ thư mục gốc dự án và môi trường Python đã cài `requirements.txt`, khởi động PostgreSQL và chạy:

   ```powershell
   docker compose up -d db redis
   python scripts/migrate.py
   python scripts/ingest_pdfs.py
   ```

   `migrate.py` áp dụng migration lịch sử chat và cột `domain` cho bảng vector của profile đang chọn; ingestion tự tạo bảng vector trên DB mới. Với dữ liệu vector cũ, truyền đúng miền đang có trong DB, ví dụ `python scripts/migrate.py --backfill-domain medical` hoặc `--backfill-domain liturgy`, trước khi chạy ứng dụng/ingestion. Nếu chạy toàn bộ bằng Docker, dùng `docker compose up -d --build` rồi chạy lệnh migration tương ứng qua `docker compose exec app python scripts/migrate.py` và ingestion.

---

## Biến môi trường

Chỉ liệt kê tên biến. Giá trị thật không được ghi vào README hay commit.

| Biến | Bắt buộc | Mô tả |
|---|---|---|
| `GEMINI_API_KEY` | Có | API key Google AI Studio |
| `POSTGRES_PASSWORD` | Có | Mật khẩu PostgreSQL |
| `DOMAIN_PROFILE` | Không | Profile dữ liệu (mặc định `default`) |
| `QUERY_REWRITE_ENABLED` | Không | Bật viết lại câu hỏi nối tiếp (mặc định `false`) |
| `QUERY_REWRITE_TIMEOUT_S` | Không | Timeout viết lại câu hỏi (mặc định 6 giây) |
| `QUERY_REWRITE_MODEL` | Không | Model viết lại; để trống dùng model chính đầu tiên trong `LLM_MODELS` |
| `CONTEXT_WINDOW_MINUTES` | Không | Tuổi tối đa của ngữ cảnh hội thoại (mặc định 30 phút) |
| `CONTEXT_MAX_TURNS` | Không | Số lượt hội thoại tối đa đưa vào ngữ cảnh (mặc định 10) |
| `POSTGRES_SERVER`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_DB` | Không | Kết nối PostgreSQL; `POSTGRES_DB` mặc định `rag_db` |
| `REDIS_URL`, `REDIS_KEY_PREFIX` | Không | Kết nối và tiền tố khóa Redis |
| `INBOUND_QUEUE_RETRY_DELAY_SECONDS` | Không | Ngưỡng idle trước khi reclaim message pending (mặc định 180 giây) |
| `INBOUND_MESSAGE_TIMEOUT_SECONDS` | Không | Timeout tổng cho xử lý một message trong worker (mặc định 120 giây) |
| `INBOUND_QUEUE_MAX_ATTEMPTS` | Không | Số lần lỗi tối đa trước khi chuyển message vào dead-letter stream (mặc định 3) |
| `INBOUND_STREAM_MAXLEN` | Không | Giới hạn xấp xỉ số entry trong inbound Stream, dùng `XADD MAXLEN ~` (mặc định 10000) |
| `TELEGRAM_ENABLED` | Không | Bật kênh Telegram, mặc định `false` |
| `TELEGRAM_BOT_TOKEN` | Khi bật Telegram | Token từ BotFather |
| `TELEGRAM_WEBHOOK_SECRET` | Khi bật Telegram | Chuỗi 1-256 ký tự `[A-Za-z0-9_-]`, khớp với `secret_token` khi đăng ký webhook |
| `ZALO_APP_ID`, `ZALO_APP_SECRET`, `ZALO_OA_SECRET_KEY` | Khi bật Zalo | Thông tin ứng dụng và khóa xác minh webhook của Zalo OA |
| `ZALO_OA_ACCESS_TOKEN`, `ZALO_OA_REFRESH_TOKEN` | Khi bật Zalo | Token ban đầu của OA, sau đó được làm mới tự động |

`LLM_MODELS` là danh sách theo thứ tự ưu tiên, model đầu tiên là model chính. Khi `QUERY_REWRITE_MODEL` để trống, viết lại câu hỏi dùng model chính này; việc chọn model không dựa trên tên có chứa `"lite"`. Các giá trị ví dụ có trong [.env.example](./.env.example).

---

## API

| Method | Đường dẫn | Mô tả |
|---|---|---|
| `GET` | `/health` | Kiểm tra server đang hoạt động |
| `POST` | `/api/v1/chat` | Hỏi đáp qua RAG |
| `POST` | `/api/v1/chat/memory/reset` | Xóa lịch sử hội thoại của một người dùng |
| `POST` | `/api/v1/zalo/webhook` | Nhận sự kiện từ Zalo OA, yêu cầu chữ ký hợp lệ |
| `POST` | `/api/v1/telegram/webhook` | Nhận Update từ Telegram, yêu cầu secret token hợp lệ |

Ví dụ gọi endpoint chat:

```json
{
  "user_id": "user-001",
  "message": "Tóm tắt nội dung chính của tài liệu."
}
```

Phản hồi:

```json
{
  "reply": "Nội dung trả lời được sinh từ các đoạn tài liệu truy xuất...",
  "sources": ["Tên tài liệu và mục tham khảo"],
  "disclaimer": "Thông tin chỉ mang tính chất tham khảo.",
  "urgency_flag": false,
  "is_mock": false
}
```

Mã trạng thái của webhook Telegram:

| Tình huống | HTTP |
|---|---|
| Kênh chưa bật hoặc chưa cấu hình secret | `503` |
| Sai secret token | `403` |
| Payload không đúng định dạng | `400` |
| Sự kiện hợp lệ hoặc sự kiện không cần xử lý | `200` |

Lỗi nghiệp vụ trả về dạng `{"success": false, "error_type": "...", "retryable": ..., "detail": "..."}`.

---

## Đưa webhook Telegram lên môi trường thử nghiệm

1. Đặt `TELEGRAM_ENABLED=true`, cùng `TELEGRAM_BOT_TOKEN` và `TELEGRAM_WEBHOOK_SECRET` trong `.env`.
2. Chạy API ở cổng 8000.
3. Mở một đường HTTPS công khai tới cổng đó, ví dụ bằng Cloudflare Tunnel: `cloudflared tunnel --url http://localhost:8000`.
4. Đăng ký webhook một lần:

```powershell
python scripts/set_telegram_webhook.py https://<tên-miền-công-khai>/api/v1/telegram/webhook
```

Script chỉ nhận URL HTTPS, đọc secret từ `.env` và không in token bot ra màn hình.

---

## Kiểm thử

Bộ test bao phủ pipeline RAG, nạp tài liệu, lưu trữ vector, adapter và webhook của Zalo và Telegram, bộ nhớ hội thoại và xử lý timeout.

Tại lần chạy gần nhất đã xác minh, `pytest` có 2 test đang lỗi, còn lại đều đạt:

- `tests/test_phase5_vectorstore.py::test_rag_ingest_and_retrieve_integration`: thiếu khóa `chunk_index` trong metadata khi ghi chunk.
- `tests/test_rag_deadline.py::test_retrieve_timeout_capped_by_remaining_deadline`: chữ ký hàm mock `_hang` không khớp.

---

## Giới hạn hiện tại

- Endpoint `/api/v1/chat` chưa có xác thực. `user_id` do client tự khai báo và chưa được xác minh.
- Prompt hệ thống, từ khóa cấp cứu và câu cảnh báo y tế hiện được viết cứng trong `rag_engine.py`. Muốn dùng cho miền khác cần sửa các phần này, chưa có cấu hình tách riêng.
- Guardrail cấp cứu dựa trên khớp từ khóa, chưa chuẩn hóa tiếng Việt không dấu hoặc viết tắt.
- Thay đổi schema vector, ngoài migration cột `domain`, hoặc số chiều vector vẫn cần xử lý thủ công.
- Nạp tài liệu chỉ qua script CLI, không có endpoint quản trị.

---

## Định hướng phát triển

- Tách prompt, từ khóa guardrail và disclaimer thành cấu hình theo miền dữ liệu.
- Thêm xác thực cho API và liên kết `user_id` với danh tính đã xác minh.
