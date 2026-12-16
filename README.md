# RAG Adapter Core

Backend RAG đa kênh: nạp tài liệu PDF, truy xuất đoạn liên quan và sinh câu trả lời có trích dẫn bằng Gemini. Một lõi dùng chung cho HTTP API, Telegram và Zalo OA. Mỗi miền dữ liệu là một **Domain Profile** (cấu hình YAML + prompt), nên đổi tài liệu không cần sửa mã.

Repo đi kèm ba profile:

| Profile | Dùng để | Ghi chú |
|---|---|---|
| `default` | Hỏi đáp trên PDF bất kỳ | Không cần viết cấu hình; mặc định của hệ thống |
| `liturgy` | Giờ lễ và quy định phụng vụ TP.HCM | Ví dụ nâng cao: có giới hạn phạm vi, citation có link từng giáo xứ |
| `medical` | Triệu chứng bệnh thường gặp (tài liệu dược sĩ) | Ví dụ nâng cao: từ khoá cấp cứu, trường trả lời riêng cho kênh |

---

## Demo

Ảnh chụp từ bot Telegram, dùng các profile trong repo.

| Y tế (`medical`) | Phụng vụ (`liturgy`) |
|---|---|
| <img src="docs/images/demo-medical-differential.png" alt="Medical: multi-turn follow-up distinguishing heartburn from chest pain" width="360" /> | <img src="docs/images/demo-liturgy-constraint-reasoning.png" alt="Liturgy: multi-turn follow-up with time constraints, including a Saturday case with no evening Mass" width="360" /> |
| <img src="docs/images/demo-medical-safety-and-limits.png" alt="Medical: emergency warning, factual answer from the document, and refusal for out-of-scope question" width="360" /> | <img src="docs/images/demo-liturgy-scope-and-rules.png" alt="Liturgy: count question answered with listed results and a scope notice, plus age-based fasting rules" width="360" /> |

Đổi miền ngay trong chat và trả lời theo tài liệu của miền mới:

<img src="docs/images/demo-domain-switching.png" alt="Telegram: switching domains with /domain and receiving answers from the selected profile" width="360" />

---

## Điểm nổi bật

- **Miền là cấu hình:** `config/domains/<tên>/profile.yaml` quyết định thư mục PDF, ngưỡng truy xuất, prompt, từ khoá cấp cứu, trường trả lời và cách trích dẫn.
- **Chọn miền lúc chạy:** một tiến trình phục vụ nhiều miền. HTTP truyền trường `domain`; Telegram dùng `/domains` và `/domain <tên>`.
- **Trả lời có căn cứ:** chỉ dùng các đoạn vượt ngưỡng tương đồng của profile. Không có đoạn nào vượt ngưỡng thì từ chối, không để LLM tự suy đoán.
- **Nguồn được kiểm chứng:** nguồn LLM nêu phải khớp với nguồn đã truy xuất; link và tên tài liệu do server gắn vào.
- **Ngữ cảnh hội thoại có thời hạn:** lịch sử được giữ vĩnh viễn trong PostgreSQL (`chat_turns`), nhưng chỉ lượt trong 30 phút gần nhất được đưa vào ngữ cảnh.
- **Viết lại câu hỏi nối tiếp** (tuỳ chọn): câu như "nhà thờ đó" được viết lại thành câu độc lập trước khi truy xuất.
- **Webhook bền vững:** Telegram và Zalo ghi sự kiện vào Redis Streams. Worker chỉ xác nhận khi xử lý và gửi thành công; lỗi được thử lại và chuyển vào dead-letter sau 3 lần.
- **Fallback model:** khi model chính lỗi 429, 503 hoặc 504, hệ thống chuyển sang model kế tiếp trong `LLM_MODELS`.

---

## Kiến trúc

```text
HTTP client ──► POST /api/v1/chat ─────────────────────────────┐
Telegram ─────► POST /api/v1/telegram/webhook ─► Redis Stream ─┤
Zalo OA ──────► POST /api/v1/zalo/webhook ─────► (worker)      │
                                                               ▼
              Chọn miền ─► Guardrail cấp cứu (từ khoá) ─► Bộ nhớ hội thoại
                                                               ▼
              Viết lại câu hỏi nối tiếp (tuỳ chọn) ─► Embedding ─► pgvector
                                                               ▼
              Top-k đoạn ≥ ngưỡng của profile (không có ⇒ từ chối)
                                                               ▼
              LLM Gemini, JSON theo schema của profile ─► kiểm tra nguồn
                                                               ▼
              Trả lời + nguồn + thông báo ─► adapter của kênh gửi lại
```

Nạp tài liệu chạy riêng bằng CLI: PDF → Markdown (pymupdf4llm) → làm sạch → chia theo tiêu đề rồi theo ký tự → embedding → ghi vào bảng vector của miền.

Thiết kế chi tiết: [docs/SYSTEM_ARCHITECTURE.md](./docs/SYSTEM_ARCHITECTURE.md), [docs/TECHNICAL_DECISIONS.md](./docs/TECHNICAL_DECISIONS.md), [docs/API_DOCUMENTATION.md](./docs/API_DOCUMENTATION.md).

---

## Bắt đầu nhanh (Docker)

Các lệnh dành cho Windows PowerShell. Với macOS hoặc Linux, thay `Copy-Item` bằng `cp`.

1. Tạo `.env` từ mẫu và điền `GEMINI_API_KEY`, `POSTGRES_PASSWORD`, `CHAT_API_KEY`:

   ```powershell
   Copy-Item .env.example .env
   ```

2. Bỏ PDF vào `data/raw_pdfs/default/`, rồi khởi động:

   ```powershell
   docker compose up -d --build
   ```

3. Nạp tài liệu và kiểm tra:

   ```powershell
   docker compose exec app python scripts/ingest_pdfs.py --domain default
   Invoke-RestMethod http://localhost:8000/health
   ```

Để nạp các miền khác: `docker compose exec app python scripts/ingest_pdfs.py --all` nạp mọi thư mục con của `data/raw_pdfs/` có profile cùng tên. PostgreSQL và Redis chỉ mở trên `127.0.0.1`.

Hỏi thử qua API (cần header `X-API-Key` khớp `CHAT_API_KEY` trong `.env`):

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/chat `
  -Headers @{ "X-API-Key" = "<CHAT_API_KEY>" } `
  -ContentType "application/json" `
  -Body '{"user_id":"user-001","message":"Tóm tắt nội dung chính của tài liệu."}'
```

Dừng dịch vụ: `docker compose down`; thêm `-v` để xoá cả dữ liệu PostgreSQL và Redis.

### Chạy trực tiếp trên máy (phát triển)

```powershell
docker compose up -d db redis
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python scripts/migrate.py
python scripts/ingest_pdfs.py --domain default
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Chạy worker ở một cửa sổ khác: `python -m app.worker`. Trước khi chạy hoặc test qua Docker, dừng các tiến trình Python cục bộ còn sót để tránh tranh nhận message từ Redis.

---

## Đổi miền

**Lúc chạy (không khởi động lại):**
- HTTP: thêm `"domain": "liturgy"` vào body của `/api/v1/chat`. Tên không hợp lệ trả `422`.
- Telegram và Zalo: `/domains` liệt kê miền; `/domain liturgy` chuyển miền cho cuộc trò chuyện hiện tại. Chưa chọn thì dùng `DOMAIN_PROFILE`.

**Thêm miền mới:**

1. Tạo cấu hình từ mẫu `default` bằng câu hỏi tương tác:

   ```powershell
   python scripts/new_domain.py <ten_mien>
   ```

2. Bỏ PDF vào `data/raw_pdfs/<ten_mien>/`, rồi nạp:

   ```powershell
   python scripts/ingest_pdfs.py --domain <ten_mien>
   ```

3. Tuỳ chỉnh (không bắt buộc): `retrieval.similarity_threshold`, `prompts/system.md`, `emergency.keywords`, `answer_schema` và `channel_fields` trong `profile.yaml`. Xem `config/domains/medical/` và `config/domains/liturgy/` làm mẫu nâng cao.

Đổi miền mặc định của hệ thống: đặt `DOMAIN_PROFILE=<ten_mien>` trong `.env`.

---

## Cấu hình

Chỉ liệt kê biến quan trọng. Mẫu đầy đủ ở [.env.example](./.env.example); giá trị thật không ghi vào README hay commit.

| Biến | Mặc định | Mô tả |
|---|---|---|
| `GEMINI_API_KEY` | — | Bắt buộc. Khoá Google AI Studio |
| `CHAT_API_KEY` | — | Khoá cho `/api/v1/chat`. Bắt buộc khi gọi API |
| `POSTGRES_PASSWORD` | — | Bắt buộc. Mật khẩu PostgreSQL |
| `POSTGRES_DB` | `rag_db` | Tên database |
| `DOMAIN_PROFILE` | `default` | Miền mặc định |
| `DOMAIN_PROFILE_DIR` | `config/domains` | Thư mục chứa profile |
| `LLM_MODELS` | — | Danh sách model theo thứ tự ưu tiên; model đầu là model chính |
| `QUERY_REWRITE_ENABLED` | `false` | Bật viết lại câu hỏi nối tiếp |
| `QUERY_REWRITE_TIMEOUT_S` | `6.0` | Thời gian tối đa cho bước viết lại |
| `QUERY_REWRITE_MODEL` | rỗng | Để trống thì dùng model chính |
| `CONTEXT_WINDOW_MINUTES` | `30` | Tuổi tối đa của lượt được đưa vào ngữ cảnh |
| `CONTEXT_MAX_TURNS` | `10` | Số lượt tối đa trong ngữ cảnh |
| `TELEGRAM_ENABLED` | `false` | Bật kênh Telegram |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` | — | Cần khi bật Telegram |
| `ZALO_APP_ID`, `ZALO_APP_SECRET`, `ZALO_OA_SECRET_KEY`, `ZALO_OA_ACCESS_TOKEN`, `ZALO_OA_REFRESH_TOKEN` | — | Cần khi bật Zalo |

---

## API

| Method | Đường dẫn | Mô tả | Xác thực |
|---|---|---|---|
| `GET` | `/health` | Trạng thái dịch vụ | Không |
| `POST` | `/api/v1/chat` | Hỏi đáp; trường tuỳ chọn `domain` | `X-API-Key` |
| `POST` | `/api/v1/chat/memory/reset` | Xoá lịch sử hội thoại của một `user_id` | `X-API-Key` |
| `POST` | `/api/v1/telegram/webhook` | Nhận Update từ Telegram | Secret token |
| `POST` | `/api/v1/zalo/webhook` | Nhận sự kiện từ Zalo OA | Chữ ký Zalo |

Phản hồi của `/api/v1/chat` có `reply`, `sources`, `disclaimer`, `urgency_flag` và `notices`. Trường `notices` chứa thông báo giới hạn phạm vi khi có (xem mục sau). Các trường thêm vào tuỳ profile (ví dụ `channel_fields` cho kênh).

Lỗi nghiệp vụ trả về `{"success": false, "error_type": "...", "retryable": ..., "detail": "..."}`.

---

## Phạm vi và giới hạn

Câu trả lời dựa trên các đoạn tài liệu được truy xuất, không phải phép rà soát toàn bộ tài liệu.

- **Top-k là số đoạn tối đa đưa vào ngữ cảnh**, không đảm bảo trả đủ mọi mục. Profile `liturgy` lấy 5 đoạn.
- Khi đã lấy đủ top-k đoạn và điểm tương đồng còn sát nhau, hệ thống gắn thông báo "chỉ truy xuất được một số kết quả". Đây là heuristic: thông báo không bảo đảm danh sách đầy đủ, và không có thông báo không có nghĩa là đầy đủ.
- Với câu hỏi số lượng, câu trả lời nêu các mục tìm thấy và không khẳng định tổng số. Muốn kết quả tốt hơn, hỏi theo khu vực hoặc theo một đối tượng cụ thể.

---

## Kiểm thử

```powershell
pytest -m "not integration"
```

Các test tích hợp (`-m integration`) cần PostgreSQL với pgvector đang chạy. Số liệu đánh giá chất lượng trả lời (Hit@3, tỷ lệ từ chối đúng, tỷ lệ thông báo theo loại câu hỏi) nằm trong [docs/EVALUATION.md](./docs/EVALUATION.md) và chạy bằng `scripts/evaluate.py`.

---

## Giới hạn hiện tại

- `user_id` do client khai báo, chưa liên kết với danh tính đã xác minh.
- `/health` hiện chỉ trả trạng thái tiến trình; chưa kiểm tra kết nối PostgreSQL và Redis.
- Guardrail cấp cứu khớp từ khoá, chưa xử lý tiếng Việt không dấu hoặc viết tắt.
- Ngữ cảnh 30 phút là giá trị chọn tay, chưa được đánh giá riêng.
- LLM có thể nêu thông tin nền ngoài tài liệu khi đoạn truy xuất thiếu. Đây là rủi ro đã biết; cần đo trong đánh giá.
- Thay đổi schema vector ngoài cột `domain` hoặc số chiều vector cần xử lý thủ công.

---

## Định hướng

- Thêm kiểm tra sâu cho `/health` và xác thực danh tính cho `user_id`.
- Đánh giá riêng ngưỡng ngữ cảnh và tỷ lệ nêu thông tin ngoài tài liệu.
- Tự đăng ký webhook Telegram khi khởi động cho môi trường thử nghiệm.
