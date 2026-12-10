# Medical RAG Zalo - Tài liệu API

> Tài liệu này mô tả các endpoint thực tế trong `app/main.py` và `api/v1/chat.py`.
> Luồng xử lý phía sau endpoint: [DATA_FLOW.md](./DATA_FLOW.md). Schema bảng: [DATABASE_SCHEMA.md](./DATABASE_SCHEMA.md).

---

## 1. Thông tin chung

| Thuộc tính | Giá trị |
|---|---|
| Base URL (cục bộ) | `http://localhost:8000` |
| Tiền tố API | `/api/v1` |
| Định dạng | JSON (`application/json`) |
| Tài liệu tương tác | `/docs` (Swagger UI), `/redoc` (do FastAPI sinh) |
| CORS | `allow_origins=settings.CORS_ORIGINS`, `allow_methods=["*"]`, `allow_headers=["*"]`, `allow_credentials=True` |
| Header phản hồi | `X-Process-Time-Ms`: thời gian xử lý tính theo mili giây, thêm cho mọi response |

---

## 2. Xác thực và phân quyền

| Hạng mục | Trạng thái |
|---|---|
| Cơ chế | API key qua header `X-API-Key`, cấu hình bằng `CHAT_API_KEY` |
| Phạm vi | `POST /api/v1/chat` và `POST /api/v1/chat/memory/reset` |
| Thiếu hoặc sai khóa | `401`; nếu `CHAT_API_KEY` chưa cấu hình hoặc rỗng, endpoint trả `503` |
| Ngoại lệ | `/health` và các webhook không dùng API key này |
| `user_id` | Client tự khai báo, không xác minh danh tính; lịch sử HTTP dùng khóa `http:<user_id>` |

Không có endpoint đăng ký, đăng nhập hay quản lý người dùng.

---

## 3. Danh sách endpoint

| # | Method | URL | Tags | Mô tả | Xác thực | Trạng thái |
|---|---|---|---|---|---|---|
| 1 | `GET` | `/health` | System | Kiểm tra server còn hoạt động | Không | Hoàn thiện |
| 2 | `POST` | `/api/v1/chat` | Chat | Hỏi đáp tư vấn y tế qua RAG | `X-API-Key` | Hoàn thiện |
| 3 | `POST` | `/api/v1/chat/memory/reset` | Chat | Xóa lịch sử hội thoại của `user_id` | `X-API-Key` | Hoàn thiện |

### 3.1. `GET /health`

| Mục | Nội dung |
|---|---|
| Request | Không có tham số, không có body |
| Response `200` | `{"status": "healthy", "project": "<PROJECT_NAME>", "version": "<VERSION>"}` |
| Service được gọi | Không gọi service nào, đọc trực tiếp `settings` |
| Ghi chú | Không kiểm tra kết nối DB hay Gemini, nên luôn trả 200 khi process còn chạy |

### 3.2. `POST /api/v1/chat`

Handler: `chat_with_bot` trong `api/v1/chat.py`. Router có prefix `/chat`, gắn vào `/api/v1` qua `api_router`.

Gửi API key trong header `X-API-Key`. `user_id` được dùng làm khóa lịch sử `http:<user_id>`, tách biệt với lịch sử của các channel.

#### Request body: `ChatRequest`

| Trường | Kiểu | Bắt buộc | Ràng buộc | Mô tả |
|---|---|---|---|---|
| `user_id` | `string` | Có | `min_length=1` | Mã do client cung cấp, không dùng để xác minh danh tính |
| `message` | `string` | Có | `min_length=2`, `max_length=1000` | Câu hỏi tư vấn |
| `category` | `string \| null` | Không | Không có ràng buộc | Lọc theo `metadata->>'category'`. Giá trị không tồn tại trả về danh sách rỗng |

```json
{
  "user_id": "user-001",
  "message": "Triệu chứng sốt xuất huyết cần theo dõi những gì?",
  "category": "tu_van_nha_thuoc"
}
```

#### Response `200`: `ChatResponse`

| Trường | Kiểu | Mặc định | Nguồn giá trị |
|---|---|---|---|
| `reply` | `string` | Bắt buộc | `MedicalResponseSchema.answer` |
| `sources` | `list[string]` | `[]` | `MedicalResponseSchema.sources` |
| `notices` | `list[string]` | `[]`, trường rỗng được lược bỏ | Thông báo cố định từ cấu hình profile |
| `disclaimer` | `string` | Câu cảnh báo y khoa chuẩn | `MedicalResponseSchema.disclaimer` |
| `recommended_dosage` | `string \| null` | `null` | `MedicalResponseSchema.recommended_dosage` |
| `urgency_flag` | `boolean` | `false` | `MedicalResponseSchema.urgency_flag` |
| `is_mock` | `boolean` | `false` | Luôn `false`, được gán cứng trong `chat.py` |

```json
{
  "reply": "<nội dung tư vấn do LLM sinh từ Context>",
  "sources": ["<tên tài liệu và mục tham khảo>"],
  "disclaimer": "Lưu ý: Thông tin chỉ mang tính chất tham khảo, không thay thế cho chỉ định trực tiếp từ Bác sĩ.",
  "recommended_dosage": null,
  "urgency_flag": false,
  "is_mock": false
}
```

#### Các trường hợp phản hồi của endpoint

| Tình huống | HTTP | Đặc điểm |
|---|---|---|
| Thiếu hoặc sai API key | `401` | `detail` là `API key không hợp lệ.` |
| `CHAT_API_KEY` chưa cấu hình hoặc rỗng | `503` | `detail` là `API chưa cấu hình khóa.` |
| Câu hỏi chứa từ khóa cấp cứu | `200` | `urgency_flag=true`, `reply` là cảnh báo gọi 115, không gọi DB hay LLM |
| Không có tài liệu đạt ngưỡng 0.5 | `200` | `reply` là câu từ chối lịch sự, `sources=[]`, không gọi LLM |
| Có tài liệu, LLM trả lời thành công | `200` | Nội dung do LLM sinh theo `MedicalResponseSchema` |
| Lỗi validation request | `422` | Định dạng mặc định của FastAPI, không đi qua handler của dự án |
| Quá thời gian truy xuất, hoặc embedding lỗi tạm thời | `503` | Định dạng lỗi chuẩn, `retryable=true` |
| Tất cả model LLM quá tải | `503` | Định dạng lỗi chuẩn, `retryable=true` |
| Lỗi LLM không fallback được, hoặc lỗi embedding không retry được | `502` | Định dạng lỗi chuẩn, `retryable=false` |
| Lỗi không xác định (ví dụ DB) | `500` | Thông báo chung, không lộ chi tiết |

#### Ánh xạ sang service

```text
POST /api/v1/chat
  └─ chat_with_bot                       api/v1/chat.py
      └─ answer_medical_query            app/services/rag_engine.py
          ├─ check_input_guardrail
          ├─ retrieve_medical_contexts
          │   ├─ embed_queries           app/services/embedding.py
          │   └─ search_similar_vectors  app/db/pgvector_store.py
          ├─ _format_retrieved_contexts
          └─ generate_medical_answer
              └─ _call_gemini            (lặp qua LLM_MODELS)
```

Tham số truyền từ endpoint: `top_k=3`, `similarity_threshold=0.5`, `category_filter=payload.category`; `user_id` được truyền dưới dạng `http:<payload.user_id>`.

### 3.3. `POST /api/v1/chat/memory/reset`

Yêu cầu cùng header `X-API-Key` như endpoint chat. Request body:

```json
{
  "user_id": "telegram:1"
}
```

Endpoint chỉ xóa lịch sử HTTP có khóa `http:telegram:1`; lịch sử channel `telegram:1` không bị ảnh hưởng. Khi thành công, trả về `{"success": true}`.

---

## 4. Định dạng lỗi chuẩn

Mọi `AppBaseException` và `TransientServiceException` được `app_exception_handler` trả về theo format:

```json
{
  "success": false,
  "error_type": "TransientError",
  "retryable": true,
  "detail": "<thông báo tiếng Việt>"
}
```

| `error_type` | Điều kiện | `retryable` |
|---|---|---|
| `TransientError` | `exc.retryable = True` | `true` |
| `BusinessError` | `exc.retryable = False` | `false` |
| `InternalServerError` | Exception không được xử lý (handler `unhandled_exception_handler`) | `false` |

Lưu ý: lỗi từ phía Gemini (HTTP 502) có `error_type` là `BusinessError`, dù có thể là lỗi hệ thống. Xem [TECHNICAL_DEBT.md](./TECHNICAL_DEBT.md) mục D-12.

Lỗi validation của FastAPI (422) có format riêng: `{"detail": [ ... ]}`.

---

## 5. Giới hạn đã biết

| Hạng mục | Mô tả |
|---|---|
| Lịch sử hội thoại | Lưu theo `user_id` trong Redis; HTTP dùng namespace `http:` để không trùng lịch sử channel |
| Không có rate limit | Không có cơ chế giới hạn số request theo `user_id` hay IP |
| Không có endpoint Zalo | `api/v1/router.py` chỉ có comment, xem [PROJECT_STATUS.md](./PROJECT_STATUS.md) |
| `sources` do LLM tạo | Không được đối chiếu với metadata của chunk đã truy xuất, xem [TECHNICAL_DEBT.md](./TECHNICAL_DEBT.md) mục D-10 |
| Không có endpoint nạp tài liệu | Nạp dữ liệu chỉ thực hiện qua `scripts/ingest_pdfs.py` |
