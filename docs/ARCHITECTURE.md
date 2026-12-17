# RAG Adapter Core - Tài liệu kiến trúc hệ thống (Architecture)

> Tài liệu tổng hợp mô tả kiến trúc tổng thể, sơ đồ luồng dữ liệu đầu cuối, cơ chế đa kênh (`InboundDispatcher`) và phân giải miền (`Domain Registry` & `ContextVar`).

---

## 1. Tổng quan kiến trúc & Mục tiêu

**RAG Adapter Core** là hệ thống AI RAG (Retrieval-Augmented Generation) đa miền và đa kênh (Multi-domain, Multi-channel RAG Adapter). Hệ thống cho phép:
1. **Đa kênh linh hoạt**: Hỗ trợ HTTP API, Telegram, Zalo OA và dễ dàng mở rộng kênh mới thông qua giao diện adapter chung.
2. **Đa miền độc lập (Multi-domain)**: Hỗ trợ nhiều miền kiến thức khác nhau (`medical`, `liturgy`, v.v.) với schema, tập tài liệu vector (pgvector), bộ lọc và prompt riêng biệt, được phân tách hoàn toàn trong PostgreSQL và cơ chế cấu hình.
3. **Bảo vệ an toàn & Trích dẫn chính xác**: Kiểm soát guardrail đầu vào, viết lại truy vấn ngữ cảnh (query rewriting), truy xuất vector giới hạn theo miền, lọc nguồn trích dẫn nghiêm ngặt và hiển thị thông báo động (`notices`) tại tầng server.

---

## 2. Phân tầng hệ thống (System Layers)

```
[ Kênh bên ngoài ] (HTTP / Telegram / Zalo Webhook)
       │
       ▼
[ Lớp Adapter & Dispatcher ] (InboundDispatcher, Deduplication, Queue)
       │
       ▼
[ Lớp Quản lý Miền & Vòng đời ] (Domain Registry, ContextVar, Redis Session)
       │
       ▼
[ Lớp Động cơ RAG ] (answer_with_memory -> rewrite_query -> retrieve_contexts -> generate_answer)
       │
       ▼
[ Lớp Hạ tầng Lưu trữ ] (PostgreSQL + pgvector, Redis Cache/Memory)
```

---

## 3. Sơ đồ luồng xử lý đầu cuối (End-to-End Data Flow)

Sơ đồ dưới đây minh họa toàn bộ vòng đời của một yêu cầu (request/message) từ người dùng đến khi trả về kết quả qua kênh:

```mermaid
sequenceDiagram
    autonumber
    actor User as Người dùng (Client)
    participant Channel as Kênh (HTTP / Telegram / Zalo)
    participant Dispatcher as InboundDispatcher
    participant Registry as Domain Registry & ContextVar
    participant Memory as answer_with_memory (Redis)
    participant RAGEngine as RAG Engine (rewrite & retrieve)
    participant DB as PostgreSQL + pgvector
    participant LLM as Google Gemini API

    User->>Channel: Gửi tin nhắn / câu hỏi (+ domain tuỳ chọn)
    Channel->>Dispatcher: Nhận payload, xác thực & chuẩn hóa thành InboundMessage
    Note over Dispatcher: Kiểm tra chống trùng lặp (Dedup qua Redis)
    Dispatcher->>Registry: Xác định miền (Domain) từ payload / lệnh / Redis (khoá chat_domain)
    activate Registry
    Registry->>Registry: Thiết lập ContextVar active_domain
    deactivate Registry
    
    Dispatcher->>Memory: Gọi answer_with_memory(user_id, message)
    activate Memory
    Memory->>Memory: Tải lịch sử hội thoại từ Redis (namespace kênh)
    
    Memory->>RAGEngine: Xử lý RAG với ngữ cảnh hội thoại & miền đang hoạt động
    activate RAGEngine
    
    RAGEngine->>RAGEngine: Kiểm tra Guardrail đầu vào (phát hiện từ khóa cấm/cấp cứu)
    RAGEngine->>LLM: Viết lại truy vấn (rewrite_query) nếu có lịch sử
    LLM-->>RAGEngine: Trả về truy vấn đã chuẩn hóa
    
    RAGEngine->>DB: Truy xuất vector tương đồng (retrieve_contexts)
    Note over DB: Lọc theo domain hiện tại (WHERE domain = $n) & ngưỡng similarity
    DB-->>RAGEngine: Trả về các chunk tài liệu liên quan kèm metadata
    
    RAGEngine->>LLM: Sinh câu trả lời có cấu trúc (generate_answer)
    LLM-->>RAGEngine: Trả về AnswerBase (answer, sources, confidence, notices)
    
    RAGEngine-->>Memory: Trả kết quả & cập nhật bộ nhớ hội thoại Redis
    deactivate RAGEngine
    Memory-->>Dispatcher: Trả kết quả hoàn chỉnh
    deactivate Memory

    Dispatcher->>Dispatcher: Xử lý citation & notices ở server, chia nhỏ tin nếu vượt quá giới hạn ký tự của kênh
    Dispatcher->>Channel: Gửi các đoạn tin nhắn trả lời
    Channel-->>User: Hiển thị câu trả lời cuối cùng
```

---

## 4. Chi tiết các bước trong luồng xử lý chính

### 4.1. Tiếp nhận và điều phối (`InboundDispatcher`)
- Các kênh (`api/v1/chat.py`, `app/services/telegram_adapter.py`, `app/services/zalo_webhook_handler.py`) nhận request webhook/HTTP.
- Chuyển đổi thành cấu trúc chuẩn `InboundMessage`.
- `InboundDispatcher` thực hiện kiểm tra chống trùng lặp (`dedup`) qua Redis để tránh xử lý nhiều lần cùng một event ID.

### 4.2. Chọn miền (`Domain Registry` & `ContextVar`)
- Hệ thống hỗ trợ nhiều miền kiến thức (`medical`, `liturgy`, v.v.) đăng ký trong **Domain Registry**.
- Xác định miền thông qua payload, lệnh đổi miền trong chat (ví dụ `/domain liturgy`), hoặc lấy từ khóa Redis đã lưu (`chat_domain:<channel>:<chat_id>`).
- Sử dụng `ContextVar` (`domain_context`) để thiết lập miền hoạt động trong suốt vòng đời xử lý request bất đồng bộ, đảm bảo an toàn luồng (thread/task safety).

### 4.3. Quản lý bộ nhớ hội thoại (`answer_with_memory`)
- Gọi hàm `answer_with_memory` để quản lý lịch sử hội thoại lưu trên Redis (với namespace phân tách theo kênh và `user_id`).
- Giúp hệ thống ghi nhớ ngữ cảnh các lượt hỏi đáp trước đó.

### 4.4. Viết lại truy vấn (`rewrite_query`)
- Nếu có lịch sử hội thoại, `rag_engine.py` gọi Gemini để viết lại câu hỏi ngắn gọn của người dùng thành câu hỏi đầy đủ ngữ cảnh (`rewrite_query`).

### 4.5. Truy xuất tài liệu (`retrieve_contexts`)
- Nhúng truy vấn và thực hiện tìm kiếm vector trên PostgreSQL (`pgvector`) với toán tử khoảng cách cosine, có **lọc bắt buộc theo `domain` hiện tại**.
- Áp dụng ngưỡng tương đồng (`similarity_threshold`) cấu hình theo profile của miền.

### 4.6. Sinh câu trả lời (`generate_answer`) & Hậu xử lý ở Server
- Ghép các ngữ cảnh truy xuất được vào prompt chuẩn của miền để gọi Gemini sinh câu trả lời cấu trúc (`AnswerBase`).
- **Citation & Notices**: Tầng server tự động đối chiếu và lọc danh sách nguồn trích dẫn từ metadata thực tế, đồng thời gán các thông báo cảnh báo/khẩn cấp (`notices`) dựa trên kết quả truy xuất và quy tắc miền.
- Kênh nhận kết quả, tự động cắt chuỗi nếu vượt quá giới hạn ký tự của nền tảng (ví dụ 4000 ký tự với Telegram) và gửi trả người dùng.
