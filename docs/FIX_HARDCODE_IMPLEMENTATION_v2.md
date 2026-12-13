# Hướng dẫn gỡ hardcode: tách Domain Profile khỏi lõi RAG

> Trạng thái: **Bản thiết kế, chưa triển khai.** Tài liệu dựa trên việc đọc mã nguồn hiện tại (commit làm việc hiện tại). Các mục đánh dấu `[XÁC MINH]` cần kiểm tra lại trước khi code.

---

## 1. Bối cảnh và mục tiêu

Lõi RAG hiện đang gắn chặt với miền **y tế**: prompt hệ thống, từ khóa cấp cứu, câu cảnh báo, schema trả lời, tên bảng DB và tên dự án đều viết thẳng trong code. Muốn đổi sang miền khác (ví dụ: pháp luật, tuyển sinh, chăm sóc khách hàng) hiện phải sửa nhiều file Python và chạy lại test.

**Mục tiêu:**

- Đưa toàn bộ nội dung đặc thù miền ra khỏi code, nằm trong một **Domain Profile** (file YAML/Markdown) được chọn bằng biến môi trường.
- Lõi (`rag_engine`, `pgvector_store`, dispatcher, các kênh Zalo/Telegram) chỉ đọc profile, không chứa chữ tiếng Việt nghiệp vụ.
- Giữ nguyên hành vi hiện tại khi profile mặc định là `medical` (không đổi kết quả với người dùng cuối).
- Không phá vỡ dữ liệu đã nạp trong `medical_documents` và cache Redis đang có.

**Không thuộc phạm vi tài liệu này:** đa tenant (nhiều miền chạy đồng thời trong một tiến trình), UI quản trị profile, đổi model embedding.

---

## 2. Kiểm kê hardcode (đã đối chiếu mã nguồn)

### 2.1 Prompt, từ khóa cấp cứu và disclaimer

| # | Vị trí | Nội dung hardcode | Ghi chú |
|---|---|---|---|
| H1 | [app/services/rag_engine.py](app/services/rag_engine.py) dòng 58-65 | `SYSTEM_INSTRUCTION`: vai trò "Trợ lý Y tế Thông minh", quy tắc không suy đoán liều dùng, quy tắc trường `sources` | Được dùng ở dòng 94 và được test khóa cứng ở [tests/test_rag_sources.py](tests/test_rag_sources.py) dòng 163-165 |
| H2 | [app/services/rag_engine.py](app/services/rag_engine.py) dòng 67-70 | `EMERGENCY_KEYWORDS` (tự tử, uống thuốc trừ sâu, ngưng thở, bất tỉnh, co giật...) | Khớp theo substring trên chuỗi đã `lower()` (dòng 76-77) |
| H3 | [app/services/rag_engine.py](app/services/rag_engine.py) dòng 79-81 | Câu cảnh báo "CẢNH BÁO KHẨN CẤP ... gọi ngay cấp cứu 115", nguồn `"Quy trình Sơ cấp cứu Khẩn cấp - Bộ Y tế"` | Số 115 và nguồn là đặc thù Việt Nam/y tế |
| H4 | [app/services/rag_engine.py](app/services/rag_engine.py) dòng 425-431 | Câu từ chối khi không có chunk nào vượt ngưỡng ("...cơ sở dữ liệu y khoa... tham khảo ý kiến bác sĩ hoặc dược sĩ") | Hardcode trong `answer_medical_query` |
| H5 | [app/services/rag_engine.py](app/services/rag_engine.py) dòng 327 | Nguồn mặc định `"Tài liệu y khoa"` trong `_build_citation` | |
| H6 | [app/services/rag_engine.py](app/services/rag_engine.py) dòng 240-241, 375-376, 390 | Nhãn ghép prompt: `Context:`, `Câu hỏi của người dùng:`, `Lịch sử hội thoại ... KHÔNG dùng làm nguồn`, `[Tài liệu {idx} | Nguồn: ... | Độ tương đồng: ...]` | Nhãn này gắn với cách `SYSTEM_INSTRUCTION` mô tả Context |
| H7 | [app/schemas/medical.py](app/schemas/medical.py) dòng 18-21 | `disclaimer` mặc định: "Lưu ý: Thông tin chỉ mang tính chất tham khảo, không thay thế cho chỉ định trực tiếp từ Bác sĩ." | Default nằm trong schema |
| H8 | [app/schemas/medical.py](app/schemas/medical.py) dòng 33 | Thông báo lỗi validator "không đảm bảo ngữ nghĩa y khoa" và ngưỡng 10 ký tự | |
| H9 | [app/channels/formatting.py](app/channels/formatting.py) dòng 3-4 | `DOSAGE_LABEL = "Liều khuyến nghị:"`, `SOURCES_LABEL = "Nguồn tham khảo:"` | Dùng chung cho mọi kênh |
| H10 | `app/channels/messages.py` (tách từ `zalo_message.py`) | `FALLBACK_TEXT`, `HINT_TEXT` | Cần kiểm tra nội dung cụ thể khi triển khai [XÁC MINH] |
| H11 | [app/services/rag_engine.py](app/services/rag_engine.py) dòng 49-53 | Danh sách model `gemini-3.8-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite` | Không thuộc miền, nhưng đang hardcode. Nên đưa vào `Settings` |

### 2.2 Schema trả lời

| # | Vị trí | Nội dung |
|---|---|---|
| S1 | [app/schemas/medical.py](app/schemas/medical.py) dòng 5-34 | `MedicalResponseSchema` với `answer`, `recommended_dosage`, `sources`, `disclaimer`, `urgency_flag` |
| S2 | [app/schemas/chat_schema.py](app/schemas/chat_schema.py) dòng 7, 16-21 | `ChatRequest.category` (mô tả "Danh mục tài liệu y tế") và `ChatResponse` lặp lại `disclaimer`, `recommended_dosage`, `urgency_flag` |
| S3 | `response_schema=MedicalResponseSchema` ở [app/services/rag_engine.py](app/services/rag_engine.py) dòng 96 và `isinstance` ở dòng 101 | Gemini ép output theo schema y tế |
| S4 | Ghi/đọc cache: [app/services/chat_memory_service.py](app/services/chat_memory_service.py) dòng 25, 28 | Cache Redis lưu JSON của `MedicalResponseSchema` |
| S5 | [app/worker.py](app/worker.py) dòng 206, 230; [app/channels/formatting.py](app/channels/formatting.py) dòng 55-72; [app/services/inbound_dispatcher.py](app/services/inbound_dispatcher.py) dòng 32 | Các điểm tiêu thụ schema |
| S6 | [api/v1/chat.py](api/v1/chat.py) dòng 25-38 | Map từng trường từ schema sang response |

### 2.3 Tên gọi và định danh

| # | Vị trí | Giá trị hiện tại | Ảnh hưởng |
|---|---|---|---|
| N1 | [app/core/config.py](app/core/config.py) dòng 5 | `PROJECT_NAME = 'Medical RAG Bot'` | Hiển thị ở [app/main.py](app/main.py) dòng 65 (title Swagger) và 101 (health) |
| N2 | [COMMANDS.md](COMMANDS.md) dòng 2 | "Medical RAG Zalo" | Chỉ là tài liệu, cần đồng bộ |
| N3 | Bảng `medical_documents` tại [app/db/pgvector_store.py](app/db/pgvector_store.py) dòng 62, 73, 77-78, 85-86, 95, 183, 217 | Tên bảng và tên index đều chứa `medical` | Đã có dữ liệu thật, cần migration |
| N4 | [scripts/ingest_pdfs.py](scripts/ingest_pdfs.py) dòng 127 | `default_category: str = "tu_van_nha_thuoc"` | Đưa vào metadata `category` khi nạp (dòng 73) |
| N5 | [README.md](README.md) dòng 164, 190, 240 | Ví dụ dùng `tu_van_nha_thuoc`, bảng `medical_documents` | Cần cập nhật theo profile |
| N6 | [app/core/config.py](app/core/config.py) dòng 29, 37 | `POSTGRES_DB = "medical_db"`, `REDIS_KEY_PREFIX = "medrag"` | Đổi giá trị mặc định sẽ làm mất khóa Redis cũ |
| N7 | [tests/test_phase5_vectorstore.py](tests/test_phase5_vectorstore.py) dòng 70 | Lệnh `DELETE FROM medical_documents ...` | Test tích hợp phụ thuộc tên bảng |
| N8 | `search_similar_vectors` dòng 224 lọc `metadata->>'category'` | Chỉ hoạt động nếu category được ghi đúng khi nạp | |

---

## 3. Kiến trúc đích

### 3.1 Sơ đồ

```mermaid
flowchart LR
    ENV["DOMAIN_PROFILE=medical"] --> LOADER[load_domain_profile]
    FILES[("config/domains/medical/\nprofile.yaml + prompts/*.md")] --> LOADER
    LOADER --> PROFILE[(DomainProfile)]
    PROFILE --> GUARD[Emergency guardrail]
    PROFILE --> PROMPT[Prompt builder]
    PROFILE --> SCHEMA[Response schema factory]
    PROFILE --> LABELS[Formatting labels]
    PROFILE --> DBCFG[Table + category config]
    GUARD --> RAG[rag_engine: lõi RAG]
    PROMPT --> RAG
    SCHEMA --> RAG
    DBCFG --> STORE[pgvector_store]
    RAG --> CH[Kênh Zalo / Telegram]
    LABELS --> CH
```

### 3.2 Cấu trúc thư mục đề xuất

```text
config/
  domains/
    medical/
      profile.yaml            # Từ khóa, nhãn, tên, tên bảng, category mặc định, schema bổ sung
      prompts/
        system.md             # SYSTEM_INSTRUCTION
app/
  domain/
    __init__.py
    profile.py                # Model DomainProfile (pydantic) + load_domain_profile()
    schema_factory.py         # build_answer_model(profile) -> lớp Pydantic dùng cho Gemini
  core/
    config.py                 # Thêm DOMAIN_PROFILE, DOMAIN_PROFILE_DIR, VECTOR_TABLE_NAME, LLM_MODELS
  schemas/
    answer.py                 # AnswerBase: answer, sources, urgency_flag, notices (lõi, trung lập)
    medical.py                # Giữ tạm, re-export từ profile medical để tương thích ngược
```

**Nguyên tắc:** `app/services/rag_engine.py`, `app/db/pgvector_store.py`, `app/channels/` và `api/` không được chứa chuỗi tiếng Việt nghiệp vụ. Chúng chỉ đọc từ `get_profile()`.

### 3.3 Hợp đồng Domain Profile

```yaml
# config/domains/medical/profile.yaml
name: medical
display_name: Medical RAG Bot          # -> PROJECT_NAME khi không set env
vector_table: medical_documents        # -> tên bảng pgvector
default_category: tu_van_nha_thuoc     # -> category khi nạp tài liệu nếu không truyền
prompt_file: prompts/system.md         # -> SYSTEM_INSTRUCTION

emergency:
  keywords:
    - tự tử
    - uống thuốc trừ sâu
    - ngưng thở
    - bất tỉnh
    - co giật
  message: >-
    CẢNH BÁO KHẨN CẤP: Tình trạng bạn mô tả có nguy cơ đe dọa tính mạng.
    Hãy gọi ngay cấp cứu 115 hoặc đưa người bệnh đến cơ sở y tế gần nhất ngay lập tức!
  source: Quy trình Sơ cấp cứu Khẩn cấp - Bộ Y tế

messages:
  no_context: >-
    Xin lỗi, cơ sở dữ liệu hiện tại chưa có thông tin chính thức về vấn đề bạn đang hỏi.
    Bạn vui lòng tham khảo ý kiến trực tiếp của chuyên gia.
  default_citation_source: Tài liệu tham khảo
  disclaimer: >-
    Lưu ý: Thông tin chỉ mang tính chất tham khảo, không thay thế cho chỉ định trực tiếp từ chuyên gia.
  min_answer_chars: 10

labels:
  dosage: "Liều khuyến nghị:"          # Nhãn tùy chọn, bỏ khóa này thì không hiển thị mục
  sources: "Nguồn tham khảo:"
  context: "Context:"
  question: "Câu hỏi của người dùng:"
  history: "Lịch sử hội thoại gần đây (chỉ để hiểu ngữ cảnh, KHÔNG dùng làm nguồn trích dẫn):"

answer_schema:                         # Trường bổ sung ngoài lõi (answer, sources, urgency_flag)
  recommended_dosage:
    type: string | null
    default: null
    description: Liều dùng khuyến nghị trích xuất từ tài liệu (nếu có)
```

**Lõi có sẵn các trường trung lập:** `answer`, `sources`, `urgency_flag`, `notices`. Trường đặc thù (ví dụ `recommended_dosage`) đến từ `answer_schema` của profile.

### 3.4 Giao diện lõi (Python)

```python
# app/domain/profile.py
from functools import lru_cache
from pathlib import Path
from pydantic import BaseModel, Field


class EmergencyConfig(BaseModel):
    keywords: list[str] = Field(default_factory=list)
    message: str
    source: str


class MessagesConfig(BaseModel):
    no_context: str
    default_citation_source: str
    disclaimer: str
    min_answer_chars: int = 10


class LabelsConfig(BaseModel):
    dosage: str | None = None
    sources: str
    context: str
    question: str
    history: str


class DomainProfile(BaseModel):
    name: str
    display_name: str
    vector_table: str
    default_category: str | None = None
    system_instruction: str           # Đã đọc từ prompt_file khi load
    emergency: EmergencyConfig
    messages: MessagesConfig
    labels: LabelsConfig
    answer_schema: dict[str, dict]    # Spec trường bổ sung, dùng bởi schema_factory


@lru_cache(maxsize=1)
def get_profile() -> DomainProfile:
    """Đọc profile theo settings.DOMAIN_PROFILE từ settings.DOMAIN_PROFILE_DIR. Lỗi cấu hình -> raise khi khởi động."""
    ...
```

```python
# app/domain/schema_factory.py
def build_answer_model(profile: DomainProfile) -> type[AnswerBase]:
    """Sinh lớp Pydantic từ answer_schema bằng pydantic.create_model.
    Lớp này được truyền vào response_schema của Gemini và dùng để validate kết quả."""
```

```python
# app/schemas/answer.py
class AnswerBase(BaseModel):
    answer: str
    sources: list[str] = Field(default_factory=list)
    urgency_flag: bool = False
    notices: list[str] = Field(default_factory=list)   # Ví dụ: disclaimer đã render
```

`validate_answer_length` được chuyển thành cấu hình `messages.min_answer_chars`, áp dụng trong `AnswerBase` qua `profile`.

### 3.5 Cấu hình mới trong `Settings`

| Khóa | Mặc định | Ghi chú |
|---|---|---|
| `DOMAIN_PROFILE` | `"medical"` | Tên thư mục trong `DOMAIN_PROFILE_DIR` |
| `DOMAIN_PROFILE_DIR` | `"config/domains"` | Đường dẫn tương đối theo thư mục gốc |
| `PROJECT_NAME` | Lấy từ `display_name` nếu không set | Giữ được override bằng `.env` |
| `VECTOR_TABLE_NAME` | Lấy từ `vector_table` | Có thể ghi đè để test |
| `LLM_MODELS` | `["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]` | Chuỗi, phân tách bằng dấu phẩy `[XÁC MINH]` cách parse list từ env của pydantic-settings |

---

## 4. Ánh xạ thay đổi (trước -> sau)

| Hardcode | Thay bằng | File thay đổi |
|---|---|---|
| H1 `SYSTEM_INSTRUCTION` | `profile.system_instruction` | `rag_engine.py` dòng 94; `prompts/system.md` mới |
| H2 `EMERGENCY_KEYWORDS` | `profile.emergency.keywords` | `rag_engine.py` dòng 67-70, 76-77 |
| H3 câu cảnh báo + nguồn | `profile.emergency.message`, `.source` | `rag_engine.py` dòng 79-81 |
| H4 câu từ chối | `profile.messages.no_context` | `rag_engine.py` dòng 425-431 |
| H5 nguồn mặc định | `profile.messages.default_citation_source` | `rag_engine.py` dòng 327 |
| H6 nhãn prompt | `profile.labels.*` | `rag_engine.py` dòng 238-241, 375-376, 390 |
| H7 disclaimer | `profile.messages.disclaimer` | `schemas/medical.py` dòng 18-21 (xóa default) |
| H8 min length | `profile.messages.min_answer_chars` | `schemas/medical.py` dòng 29-34 |
| H9 nhãn kênh | `profile.labels.dosage`, `.sources` | `channels/formatting.py` dòng 3-4, 58-64 |
| H11 danh sách model | `settings.LLM_MODELS` | `rag_engine.py` dòng 49-53 |
| S1 `MedicalResponseSchema` | `build_answer_model(profile)` + `AnswerBase` | `schemas/medical.py` (giữ alias), `rag_engine.py`, `formatting.py`, `worker.py`, `inbound_dispatcher.py` |
| S2 `ChatRequest.category`, `ChatResponse` | Mô tả trung lập, trường đọc từ profile | `schemas/chat_schema.py` |
| S4 cache Redis | Thêm `profile.name` vào khóa và phiên bản schema | `chat_memory_service.py` dòng 13-15, 19-28 |
| N1 `PROJECT_NAME` | `settings.PROJECT_NAME` đọc từ profile | `core/config.py` dòng 5; `main.py` |
| N3 tên bảng | `settings.VECTOR_TABLE_NAME` | `db/pgvector_store.py` (tất cả câu SQL) |
| N4 category mặc định | `profile.default_category` | `scripts/ingest_pdfs.py` dòng 127 |

---

## 5. Quy trình triển khai theo pha

Mỗi pha phải kết thúc với toàn bộ test pass trước khi sang pha sau.

### Pha 0: Chốt baseline

1. Chạy `pytest` và ghi lại kết quả vào mục ghi chú của PR.
2. Ghi lại một bộ câu hỏi mẫu và câu trả lời đầu ra (ví dụ từ `eval/dev.jsonl`) để so sánh sau khi refactor.

### Pha 1: Đưa chuỗi ra file cấu hình (không đổi hành vi)

1. Tạo `config/domains/medical/profile.yaml` và `prompts/system.md` với nội dung y hệt hiện tại.
2. Tạo `app/domain/profile.py` với `load_domain_profile()`.
3. Thay H1-H6, H9 bằng `get_profile()`. Giữ nguyên giá trị.
4. Test: chạy lại `tests/test_rag_sources.py`. Sửa assert ở dòng 163-165 để đọc từ `get_profile().system_instruction` thay vì so chuỗi cứng.

### Pha 2: Schema trung lập

1. Tạo `app/schemas/answer.py` với `AnswerBase`.
2. Tạo `app/domain/schema_factory.py`, sinh lớp `MedicalAnswer` tương đương `MedicalResponseSchema` hiện tại.
3. Giữ `app/schemas/medical.py` làm alias: `MedicalResponseSchema = get_answer_model()`. Các import hiện tại không cần sửa ngay.
4. Kiểm tra `response_schema` của `google-genai` có nhận lớp sinh động không `[XÁC MINH]`. Nếu không, dùng `response_json_schema` từ `model_json_schema()`.
5. Test: `test_rag_engine.py`, `test_rag_deadline.py`, `test_zalo_message.py`, `test_worker.py`.

### Pha 3: Đổi định danh và cache

1. `PROJECT_NAME` đọc từ profile, vẫn cho override bằng `.env`.
2. Thêm `profile.name` và `ANSWER_SCHEMA_VERSION` vào khóa cache trong `_cache_key`. Cache cũ sẽ tự hết hiệu lực, không cần xóa tay.
3. Giữ `REDIS_KEY_PREFIX = "medrag"` ở giá trị cũ để không mất dữ liệu đang chạy.

### Pha 4: Tên bảng và migration

Tên bảng là thay đổi có rủi ro cao nhất vì đã có dữ liệu thật.

- **Cách an toàn (khuyến nghị):** giữ `VECTOR_TABLE_NAME` mặc định là `medical_documents` cho profile medical. Profile miền mới dùng tên khác. Không chạy migration.
- **Cách đổi tên hẳn:** viết `scripts/migrate_table_name.py`:

```sql
ALTER TABLE medical_documents RENAME TO documents;
ALTER INDEX idx_medical_documents_chunk_key RENAME TO idx_documents_chunk_key;
ALTER INDEX idx_medical_documents_embedding_hnsw RENAME TO idx_documents_embedding_hnsw;
```

Script phải chạy trong transaction và có chế độ `--dry-run`. Sau khi đổi, cập nhật `tests/test_phase5_vectorstore.py` dòng 70.

Tên bảng phải được validate bằng regex `^[a-z_][a-z0-9_]{0,62}$` trước khi nối vào SQL (f-string ở dòng 61), vì tên bảng không dùng được tham số bind.

### Pha 5: Script nạp và tài liệu

1. `scripts/ingest_pdfs.py`: `default_category` mặc định lấy từ `profile.default_category`. Thêm tham số CLI `--category` để ghi đè.
2. Cập nhật [README.md](README.md) và [COMMANDS.md](COMMANDS.md): thay ví dụ bằng giá trị lấy từ profile và ghi rõ cách đổi profile.
3. Thêm mục "Đổi miền" vào README, trỏ tới tài liệu này.

### Pha 6: Dọn dẹp và kiểm tra

1. Xóa default trong `schemas/medical.py` (H7, H8), chỉ giữ alias.
2. Tìm lại chuỗi nghiệp vụ còn sót:

```powershell
rg -n "y tế|bác sĩ|dược sĩ|Medical|tu_van_nha_thuoc|medical_documents" app api scripts config
```

Kết quả chỉ được phép nằm trong `config/domains/medical/` và file alias `schemas/medical.py`.

3. Thêm test mới: `tests/test_domain_profile.py` kiểm tra (a) profile thiếu trường báo lỗi khi khởi động, (b) profile thứ hai (ví dụ `config/domains/_example/`) chạy được emergency guardrail với từ khóa riêng.

---

## 6. Hợp đồng cấu hình profile và kiểm tra lỗi

| Tình huống | Hành vi |
|---|---|
| `DOMAIN_PROFILE` trỏ tới thư mục không tồn tại | Raise `RuntimeError` khi khởi động, không chạy với profile rỗng |
| Thiếu `prompt_file` hoặc file prompt rỗng | Raise khi khởi động |
| `emergency.keywords` rỗng | Cho phép, nhưng ghi log cảnh báo `WARNING` |
| `answer_schema` khai báo tên trùng với lõi (`answer`, `sources`, `urgency_flag`, `notices`) | Raise khi khởi động |
| Từ khóa trùng lặp hoặc có khoảng trắng thừa | Chuẩn hóa bằng `_normalize_source_key` tương tự hiện tại trước khi so khớp |

---

## 7. Rủi ro và cách giảm

| Rủi ro | Giảm thiểu |
|---|---|
| Thay đổi prompt làm lệch hành vi đã được đánh giá | Pha 0 lưu bộ câu hỏi mẫu và so sánh lại sau mỗi pha. Pha 1 giữ nguyên nội dung |
| Mất cache Redis đang chạy | Thêm `profile.name` và phiên bản schema vào khóa. Không đổi `REDIS_KEY_PREFIX` |
| Đổi tên bảng làm hỏng dữ liệu | Mặc định giữ tên cũ. Migration có `--dry-run` và chạy trong transaction |
| `google-genai` không nhận lớp Pydantic sinh động | Dùng `response_json_schema` làm phương án dự phòng `[XÁC MINH]` |
| Test cũ assert chuỗi cứng | Đổi assert sang đọc từ profile, không xóa test |
| Profile sai cấu hình gây lỗi lúc đang phục vụ | Validate toàn bộ profile khi khởi động, fail fast |

---

## 8. Ghi chú ngoài phạm vi (phát hiện thêm)

- Các số trang trong `docs/_audit/*.md` (ví dụ `rag_engine.py` dòng 43, 139) đã lệch so với mã hiện tại. Nên cập nhật hoặc xóa khi triển khai.
- `POSTGRES_DB` mặc định `medical_db` và `REDIS_KEY_PREFIX` mặc định `medrag`: nên đổi qua `.env`, không đổi mặc định trong code.
- Các nhãn ở `app/channels/` (Zalo, Telegram) đang dùng chung `formatting.py`. Khi tách profile, cần kiểm tra lại `messages.py` vì nội dung `FALLBACK_TEXT`, `HINT_TEXT` chưa được đọc trong tài liệu này.

---

## 9. Definition of Done

- [ ] Không còn chuỗi nghiệp vụ y tế nào trong `app/services/rag_engine.py`, `app/db/pgvector_store.py`, `app/channels/` và `api/`, ngoại trừ các giá trị đã được chuyển vào `config/domains/medical/`.
- [ ] `DOMAIN_PROFILE=medical` cho kết quả trả lời tương đương baseline ở Pha 0 trên bộ câu hỏi mẫu.
- [ ] Profile thiếu hoặc sai cấu trúc làm ứng dụng dừng khi khởi động, có thông báo lỗi rõ ràng.
- [ ] Có ít nhất một profile thứ hai (`config/domains/_example/`) và test chứng minh emergency guardrail và nhãn kênh đổi theo profile.
- [ ] Toàn bộ test trong `tests/` pass, bao gồm `test_rag_sources.py` đã đổi sang đọc từ profile.
- [ ] Cache Redis không trả về kết quả của schema cũ sau khi triển khai (khóa có `profile.name` và phiên bản schema).
- [ ] `README.md` và `COMMANDS.md` không còn ví dụ hardcode, và có mục hướng dẫn đổi profile.
- [ ] Mọi mục `[XÁC MINH]` đã được kiểm tra và ghi kết quả vào tài liệu này.

---

## 10. Kết quả xác minh các mục `[XÁC MINH]`

| Mục | Kết quả đã kiểm tra | Hành động |
|---|---|---|
| Parse `LLM_MODELS` phân tách bằng dấu phẩy (mục 3.5) | `pydantic-settings` 2.x **báo `SettingsError`** với `LLM_MODELS=a,b,c` nếu kiểu là `list[str]`; chỉ nhận JSON (`["a","b"]`) | Khai báo `LLM_MODELS: Annotated[list[str], NoDecode]` và thêm `field_validator(mode="before")` tách theo dấu phẩy. Thêm test cho cả hai định dạng |
| `response_schema` nhận lớp Pydantic sinh động (Pha 2 bước 4) | Với `google-genai` 3.3.0 và `pydantic` 2.14, `GenerateContentConfig(response_schema=create_model(...))` được chấp nhận ở bước dựng config (chưa gọi API thật vì hết quota) | Dùng `create_model(..., __base__=AnswerBase)`. Giữ `response_json_schema` làm dự phòng, chỉ bật nếu lần gọi thật đầu tiên báo lỗi |
| `FALLBACK_TEXT`, `HINT_TEXT` trong `channels/messages.py` (mục 8) | Nội dung trung lập, không có chuỗi y tế | Không cần chuyển vào profile. Đóng mục này |

## 11. Bổ sung các thiếu sót của bản đầu

### 11.1 Hardcode còn sót trong kiểm kê (đối chiếu `main` 9e648c8)

| Vị trí | Nội dung | Xử lý ở pha |
|---|---|---|
| `app/services/zalo_message.py` (`format_zalo_reply`) và `tests/test_zalo_message.py` | Dùng `MedicalResponseSchema`, chưa có trong bảng ánh xạ | Pha 2 |
| `app/services/rag_engine.py` dòng 209, 215 | Thông báo timeout có cụm "dữ liệu y tế" | Pha 1 (thêm `messages.timeout`) |
| `app/schemas/chat_schema.py` | Mô tả `ChatRequest` nhắc "y tế"; `ChatResponse` lặp disclaimer mặc định thứ hai, `recommended_dosage`, `urgency_flag` | Pha 2 |
| `api/v1/chat.py` dòng 19 | Summary "Tư vấn y tế qua RAG & LLM Guardrail" | Pha 3 |
| `app/main.py` dòng 65, 67, 101 | Tên và mô tả "Trợ lý Tư vấn Y tế..." | Pha 3 |
| `scripts/ingest_pdfs.py` dòng 47, 171; `scripts/evaluate.py` dòng 248 | Câu hỏi mẫu và chuỗi y tế | Pha 5 |
| `docker-compose.yml` dòng 9, 15; `.env.example` | `medical_db` | Pha 3 (chỉ đổi qua `.env`, giữ mặc định) |
| `docs/*.md`, README dòng 164/190/240, `COMMANDS.md` dòng 2 | Tiêu đề "Medical RAG Zalo" | Pha 5 |
| `eval/dev.jsonl`, `eval/test.jsonl`, `eval/README.md`, `docs/EVALUATION.md` | 60 câu hỏi y tế gắn với miền | Pha 7 (mới) |

### 11.2 Các điểm kỹ thuật phải thêm

1. **Dockerfile không copy thư mục `config/`.** Dockerfile hiện chỉ copy `api`, `app`, `migrations`, `scripts`. Profile nằm ở `config/domains/` nên container sẽ **fail fast ngay khi khởi động** (đúng thiết kế mục 6 nhưng gây lỗi khó hiểu). Thêm `COPY --chown=app:app config ./config` ở Pha 1, và kiểm tra `.dockerignore` không loại `config/`.
2. **Payload đang nằm trong Redis Stream.** `worker.py` (dòng 26, 206, 230) và `inbound_dispatcher.py` (dòng 7, 32) gọi `MedicalResponseSchema.model_validate_json`. Nếu schema đổi trường, message cũ trong stream/cache có thể không parse được. Pha 2 giữ nguyên tập trường của `medical` (không thêm, không đổi tên) và thêm `ANSWER_SCHEMA_VERSION` ở Pha 3. Khi triển khai: drain stream trước (`XLEN = 0`) hoặc chấp nhận dead-letter các message cũ.
3. **Hợp đồng API (đã chốt: cách C, lõi trung lập; thực hiện ở Pha 3b).** `ChatResponse` ở lõi chỉ giữ trường chung: `answer`, `sources`, `urgency_flag`, `notices`, `is_mock`. Trường riêng của miền (ví dụ `recommended_dosage` của `medical`) khai báo trong `answer_schema` của `profile.yaml`, do `schema_factory` thêm vào cả model trả lời lẫn model phản hồi API. Endpoint `chat.py` chỉ chuyển các trường dư theo profile, không nhắc tên trường nào. Với `DOMAIN_PROFILE=medical`, JSON trả về vẫn có `recommended_dosage` như cũ nên client và Zalo bot đang chạy không vỡ. Miền khác không có trường này.
   - Kênh (Zalo, Telegram) không đọc `recommended_dosage` trực tiếp nữa. `profile.yaml` thêm danh sách `channel_fields: [{field: recommended_dosage, label: "Liều dùng"}]`; `formatting.py` và `zalo_message.py` duyệt danh sách này để dựng tin nhắn. Thay cho `labels.dosage` ở H9.
4. **`tests/test_chat_api.py` dòng 164** assert `medrag:memory:http:telegram:1`. Vì Pha 3 giữ `REDIS_KEY_PREFIX="medrag"`, test này không đổi. Nếu sau này đổi prefix thì sửa test cùng commit.
5. **Luồng migration.** `scripts/migrate.py` không được Compose tự chạy. Nếu chọn "đổi tên bảng hẳn" ở Pha 4, đăng ký bước rename vào `migrate.py` thay vì tạo script riêng, và ghi vào README thứ tự: `migrate.py` rồi mới khởi động app.
6. **Validate tên bảng ở mọi nơi nối SQL**, kể cả tên index (`idx_{table}_chunk_key`, `idx_{table}_embedding_hnsw`), không chỉ tên bảng.

### 11.3 Miền thứ hai thực tế thay cho `_example`

Profile `_example` chỉ chứng minh cơ chế. Nên dùng chính bộ dữ liệu giờ lễ, lịch phụng vụ, ăn chay kiêng thịt (nay là `tra_cuu_phung_vu_tphcm.pdf`, xem Pha 7) làm profile `liturgy`:

- `emergency.keywords` rỗng (cho phép theo mục 6, có `WARNING`). Hiện `emergency.message` và `source` đang bắt buộc nên Pha 7a nới thành tùy chọn khi không có từ khóa.
- `messages.disclaimer`: lấy nguyên văn lưu ý cuối tài liệu (giờ lễ có thể điều chỉnh vào Lễ Trọng, Mùa Chay, Tuần Thánh, Giáng Sinh; liên hệ Văn phòng Giáo xứ).
- `vector_table`: `liturgy_documents`. `default_category`: `gio_le_tphcm`.
- Bộ eval mới: xem `Eval_liturgy_seed.jsonl` (24 câu mẫu có `answerable`, `expected_sections`, `reference_answer`, `evidence_quote`).

## 12. Phân phối branch và commit

### 12.1 Quy ước (giống lộ trình trước)

- Mỗi pha một branch, tạo từ `main` mới nhất: `git switch main && git pull && git switch -c <branch>`.
- Commit nhỏ theo Conventional Commits. Dùng `git add <file>` rồi `git diff --staged`, không dùng `git add .`.
- Mỗi branch kết thúc bằng `pytest` xanh, mở PR, merge bằng merge commit. Sau khi merge: `git switch main && git pull`, rồi mới tạo branch kế tiếp.
- Thứ tự cứng: 0 -> 1 -> 2 -> 3 -> 3b -> 4 -> 5 -> 6 -> 7a -> 7b. Pha 5 và 7b có thể làm song song sau pha 4 nếu muốn, nhưng khuyến nghị tuần tự để tránh xung đột `README.md`.

### 12.2 Bảng tổng hợp

| Pha | Branch | Số commit | Mục tiêu | Merge khi |
|---|---|---|---|---|
| 0 | `chore/domain-baseline` | 2 (đã merge, PR #31) | Chốt baseline test và đầu ra mẫu | Có file baseline, `pytest` xanh |
| 1 | `refactor/domain-profile-loader` | 5 (đã merge, PR #32) | Chuỗi ra file YAML/prompt, không đổi hành vi | Test cũ xanh, container khởi động được |
| 2 | `refactor/neutral-answer-schema` | 4 | Schema sinh từ profile, giữ alias | Đã merge (PR #33) |
| 3 | `refactor/domain-identity-cache` | 5 | Tên dự án, cache key, `LLM_MODELS` | Đã merge (PR #34), có thêm commit fix import vòng |
| 3b | `refactor/profile-driven-response` | 7 | API, kênh, lõi RAG không còn trường riêng của miền | JSON `medical` không đổi, Zalo vẫn đúng |
| 4 | `refactor/vector-table-config` | 3 (đã merge, PR #36) | Tên bảng cấu hình được, có validate | Test vectorstore xanh, dry-run đúng |
| 5 | `docs/domain-switch-guide` | 3 (đã merge, PR #37) | Script nạp, README, COMMANDS | Đổi profile theo README chạy được |
| 6 | `test/domain-second-profile` | 4 (đã merge, PR #38) | Profile `_example`, test chứng minh | `rg` dọn sạch, test mới xanh |
| 7a | `refactor/ingest-profile-config` | 3 | Cấu hình nạp theo profile (thư mục, chunk, h4) | Nạp lại y tế ra cùng số chunk |
| 7b | `feat/liturgy-domain` | 4 (đã merge, PR #40) | Profile `liturgy`, tài liệu, eval mới | Eval chạy ra số liệu thật |
| 8a | `fix/chat-path-correctness` | 4 | Ngưỡng, disclaimer, lịch sử theo profile | Chat dùng đúng ngưỡng và disclaimer của profile |
| 8b | `fix/liturgy-corpus-headings` | 3 | Sửa tiêu đề nguồn, kiểm tra khi nạp, gán lại eval | h4 sạch, eval chạy lại |
| 8c | `feat/query-rewriting` | 4 | Viết lại câu hỏi nối tiếp | Hit@3 đa lượt tăng so với khi tắt |
| 8d | `feat/citation-links` | 6 | Nguồn có link repo và link từng nhà thờ | Telegram hiện đủ hai loại link, `medical` không đổi |

Tag sau milestone: `v0.5.0-domain-profile` sau pha 3, `v0.5.1-neutral-response` sau pha 3b, `v0.6.0-domain-agnostic` sau pha 6, `v0.6.1-ingest-profile` sau pha 7a, `v0.7.0-liturgy` sau pha 7b.

### 12.3 Chi tiết từng branch

#### Pha 0: `chore/domain-baseline`

```
test: record pytest baseline before domain refactor
chore(eval): snapshot sample answers for regression comparison
```

- Lưu kết quả `pytest -q` vào `docs/refactor/baseline.md`.
- Dùng 10 câu từ `eval/dev.jsonl`, chạy với mock LLM hoặc lưu đầu ra thật nếu còn quota, ghi vào `eval/baseline_answers.jsonl`.
- **Xong khi:** hai file tồn tại, số test pass/fail được ghi rõ.

#### Pha 1: `refactor/domain-profile-loader`

```
feat(domain): add DomainProfile model and loader with fail-fast validation
feat(domain): add medical profile.yaml and system prompt with current content
refactor(rag): read system instruction and emergency config from profile
refactor(rag): read refusal, citation source and timeout messages from profile
refactor(channels): read dosage and sources labels from profile
build(docker): copy config directory into image
```

- Commit 1: `app/domain/profile.py`, `Settings.DOMAIN_PROFILE`, `DOMAIN_PROFILE_DIR`, validate theo bảng mục 6, có `lru_cache`.
- Commit 2: nội dung YAML và `prompts/system.md` **y hệt** chuỗi hiện tại (so bằng test so khớp).
- Commit 3-5: thay H1-H6, H9 và hai thông báo timeout ở `rag_engine.py` dòng 209, 215.
- Commit 6: `COPY` `config/` trong Dockerfile. Chạy `docker compose build` ở máy bạn.
- Sửa `tests/test_rag_sources.py` dòng 163-165 cùng commit 3.
- **Xong khi:** `pytest` xanh, `docker compose up` khởi động và gọi `/chat` ra kết quả như baseline.

#### Pha 2: `refactor/neutral-answer-schema` (ĐÃ MERGE, PR #33)

Thực tế đã làm 4 commit, không có commit `response_json_schema` dự phòng (không cần vì lớp sinh động chạy được):

```
d681b72 feat(schema): add AnswerBase with core fields
8fedaec feat(domain): build answer model from profile via schema factory
51bd517 refactor(schema): alias MedicalResponseSchema to generated model
050fe71 refactor(services): use get_answer_model in worker, dispatcher and cache
```

Phần hợp đồng API (`ChatResponse`, `chat.py`) và kênh (`formatting.py`) **chưa đổi** trong pha này. Chuyển sang Pha 3b.

#### Pha 3: `refactor/domain-identity-cache` (ĐÃ MERGE, PR #34)

```
feat(config): derive PROJECT_NAME from profile display_name
feat(cache): include profile name and schema version in cache key
feat(config): make LLM_MODELS configurable with comma-separated parsing
refactor(api): neutral titles and field descriptions in app, chat route and schemas
```

- `ANSWER_SCHEMA_VERSION` là hằng số trong `answer.py`; tăng khi đổi trường.
- Test mới: cache key khác nhau giữa hai profile; `LLM_MODELS` nhận cả `a,b,c` lẫn JSON.
- Giữ `REDIS_KEY_PREFIX="medrag"`.
- **Xong khi:** test cache mới xanh và `test_chat_api.py` dòng 164 vẫn đúng. Gắn tag `v0.5.0-domain-profile`.

#### Pha 3b: `refactor/profile-driven-response` (MỚI, chèn trước Pha 4)

**Vì sao cần.** Kiểm tra `main` (6b26f9d) sau PR #34 cho thấy lõi vẫn còn khái niệm riêng của miền y tế dù đã có profile:

| Vị trí | Hiện trạng | Hệ quả với miền khác |
|---|---|---|
| `app/schemas/chat_schema.py` dòng 19 | `ChatResponse.recommended_dosage` cố định | Miền `liturgy` vẫn trả trường "liều dùng" |
| `api/v1/chat.py` dòng 35, 37 | `ai_result.recommended_dosage`, `ai_result.disclaimer` đọc trực tiếp | Profile không khai báo hai trường này sẽ **lỗi `AttributeError`** trên endpoint |
| `app/services/rag_engine.py` dòng 64, 414 | Truyền `recommended_dosage=None` khi dựng câu trả lời | Tên trường y tế nằm trong lõi RAG |
| `app/channels/formatting.py` dòng 68-74 | Đọc `recommended_dosage` và `labels.dosage` | Nhãn "Liều khuyến nghị" gắn cứng trong cơ chế dựng tin |
| `app/domain/profile.py` (`LabelsConfig.dosage`) | Nhãn `dosage` là trường của lõi | Khái niệm y tế nằm trong khuôn của profile |
| `app/services/zalo_message.py` | Docstring nhắc `recommended_dosage` | Chỉ là chú thích, sửa cho nhất quán |

**Quyết định (cách C).** Lõi chỉ biết trường chung. Trường riêng của miền khai báo trong `answer_schema`, và nhãn hiển thị trên kênh khai báo trong `channel_fields`. Với `DOMAIN_PROFILE=medical`, JSON API và tin Zalo **giữ nguyên** như trước, nên client và Zalo bot đang chạy không vỡ.

`disclaimer` được xử lý như khái niệm chung (nhiều miền đều cần thông báo miễn trừ). Trường này luôn có trong `ChatResponse`, lấy từ hàm trợ giúp dùng chung để không lỗi khi profile không khai báo `disclaimer` (khi đó lấy từ `notices`).

**Hợp đồng profile mới (chỉ thêm, không phá profile cũ):**

```yaml
channel_fields:                       # Trường bổ sung hiển thị trên kênh nhắn tin
  - field: recommended_dosage         # Phải có trong answer_schema
    label: "Liều khuyến nghị:"
```

Bỏ `labels.dosage` khỏi `LabelsConfig` ở commit cuối. Validate khi khởi động: mỗi `field` trong `channel_fields` phải có trong `answer_schema`, nếu không thì `RuntimeError`.

**Commit:**

```
feat(domain): add channel_fields to profile contract with startup validation
feat(schema): build chat response model from profile and add disclaimer helper
refactor(channels): render extra fields from channel_fields in formatting
refactor(api): build chat response from profile extra fields in chat route
refactor(rag): remove recommended_dosage from guardrail and no-context answers
test(api): medical keeps recommended_dosage, profile without it still responds
chore(domain): drop labels.dosage and clean docstrings
```

| # | Việc làm cụ thể |
|---|---|
| 1 | `profile.py`: thêm `ChannelField(field, label)` và `channel_fields: list[ChannelField] = []`. Validate khớp `answer_schema`. `medical/profile.yaml` thêm `channel_fields`. Vẫn giữ `labels.dosage` để các commit sau chuyển dần |
| 2 | `schema_factory.py`: thêm `build_response_model(profile)` dùng `create_model` trên lớp `ChatResponseBase` (`reply`, `sources`, `disclaimer`, `urgency_flag`, `is_mock`) cộng các trường của `answer_schema` trừ `disclaimer`. Thêm `get_disclaimer(result)`: ưu tiên `result.disclaimer`, nếu không có thì nối `notices`. `chat_schema.py` đặt `ChatResponse = get_response_model()` giống kiểu alias ở Pha 2 |
| 3 | `formatting.py`: thay khối `recommended_dosage` bằng vòng lặp trên `profile.channel_fields`, dùng `getattr(result, item.field, None)`; dùng `get_disclaimer` thay đoạn tự xử lý. Thứ tự tin giữ nguyên: answer, các trường bổ sung, nguồn, disclaimer |
| 4 | `chat.py`: `extras = {f: getattr(ai_result, f, None) for f in response_extra_fields()}`, trả `ChatResponse(reply=..., disclaimer=get_disclaimer(ai_result), **extras, ...)` |
| 5 | `rag_engine.py` dòng 64 và 414: bỏ `recommended_dosage=None` (mặc định của model đã là `None`) |
| 6 | Test: (a) tập khóa JSON của `/api/v1/chat` với `medical` giống `eval/baseline_answers.jsonl`/baseline Pha 0; (b) dùng profile thử nghiệm không có `recommended_dosage` và `disclaimer`, gọi endpoint vẫn trả 200; (c) `test_zalo_message.py` đổi các assert `labels.dosage` sang đọc nhãn từ `channel_fields` |
| 7 | Xóa `LabelsConfig.dosage` và `labels.dosage` trong YAML, sửa docstring ở `zalo_message.py` và `formatting.py`. Chạy `rg "recommended_dosage|dosage" app api` thì không còn kết quả nào |

**Điểm cần cẩn thận**
- Test hiện có dựng `MedicalResponseSchema(recommended_dosage=None)` ở `test_rag_engine.py`, `test_rag_deadline.py`, `test_chat_api.py`, `test_chat_memory.py`, `test_rag_sources.py`. Với profile `medical` chúng vẫn chạy; chỉ sửa nếu lúc đó có test chạy profile khác.
- FastAPI cần `response_model` tĩnh khi import. Vì vậy dựng model từ profile ở mức module (cùng cách `MedicalResponseSchema` đã làm ở Pha 2), không dựng theo từng request.
- Trong commit 2 và 3, giữ đường đọc cũ cho tới khi commit 3 và 4 chạy xanh, tránh Zalo bot hỏng giữa chừng.

**Xong khi:** `pytest` xanh, JSON của `medical` không đổi, kiểm tra thủ công một tin nhắn Zalo thật vẫn có dòng "Liều khuyến nghị:", và `rg "recommended_dosage|DOSAGE" app api` trống. Gắn tag `v0.5.1-neutral-response`.

#### Pha 4: `refactor/vector-table-config`

```
feat(db): add VECTOR_TABLE_NAME setting with identifier validation
refactor(db): build SQL and index names from validated table name
test(db): cover invalid table names and custom table name
feat(scripts): add migrate_table_name with dry-run (chỉ nếu chọn đổi tên hẳn)
```

- Mặc định vẫn `medical_documents`. Nếu bỏ qua đổi tên hẳn thì chỉ 3 commit đầu.
- Regex `^[a-z_][a-z0-9_]{0,62}$` áp dụng cho cả tên index.
- **Xong khi:** `test_phase5_vectorstore.py` xanh, dry-run in đúng câu SQL, không đụng dữ liệu.

#### Pha 5: `docs/domain-switch-guide`

```
feat(scripts): take default category from profile and add --category flag
refactor(scripts): neutral sample queries in ingest and evaluate
docs: add "Đổi miền" section to README and neutralize examples
docs: update COMMANDS.md and rename doc titles
```

- Đồng thời cập nhật hoặc xóa `docs/_audit/*.md` đã lệch dòng (mục 8).
- **Xong khi:** làm theo README đổi `DOMAIN_PROFILE` và nạp tài liệu thành công trên DB sạch.

#### Pha 6: `test/domain-second-profile`

```
feat(domain): add _example profile with distinct keywords and labels
test(domain): invalid profile fails at startup
test(domain): emergency guardrail and channel labels follow profile
chore(schema): remove medical defaults, keep alias only
```

- Chạy lệnh `rg` ở Pha 6 mục 2, kết quả chỉ được nằm trong `config/domains/medical/` và alias.
- **Xong khi:** toàn bộ checklist mục 9 đạt, gắn tag `v0.6.0-domain-agnostic`.

#### Pha 7: miền `liturgy` (tách thành 7a lõi và 7b miền, tổng 7 commit)

**Đã đối chiếu tài liệu `tra_cuu_phung_vu_tphcm.pdf` (16 trang) và thử nạp bằng pipeline hiện tại trên `main` (fa1b492).** Kết quả khiến kế hoạch 6 commit cũ phải đổi thành 7 commit chia hai branch.

**Tài liệu gồm:** Phần 1 quy ước (1.1, 1.2), Phần 2 quy định (2.1 lịch phụng vụ, 2.2 ăn chay kiêng thịt), Phần 3 gồm **43 nhà thờ** (Q1: 3, Q3: 3, Q4: 2, Q5: 3, Q6: 2, Q8: 1, Gò Vấp: 1, Tân Bình: 1, Phú Nhuận: 1, TP. Thủ Đức: 26), Phần 4 nguồn. Mỗi nhà thờ có cùng một khuôn: tiêu đề `####`, mô tả, dòng metadata (địa chỉ, giáo hạt, năm thành lập, bổn mạng, điện thoại) và bảng giờ lễ.

**Kết quả chạy thử nạp (pipeline hiện tại, chunk 600/100):**

| Kiểm tra | Kết quả | Ý nghĩa |
|---|---|---|
| Header/footer chạy trang, số trang | Bị lọc sạch | Không cần xử lý thêm |
| Giờ lễ (343 giá trị) và số điện thoại (37) so với `pdftotext` | Khớp 100% | Thông báo "Using Tesseract for OCR" không làm sai số liệu |
| Cấp tiêu đề | `HEADERS_TO_SPLIT_ON` chỉ có h1 đến h3, nhà thờ là **h4** | Chunk chỉ biết tên khu vực, tên nhà thờ nằm lẫn trong thân văn bản. Đã thấy chunk bảng giờ lễ của Đức Bà kết thúc bằng tiêu đề của Huyện Sĩ |
| Số chunk | 66 chunk, 13/16 mục bị cắt thành nhiều chunk | Mô tả bị tách khỏi bảng giờ lễ |
| Độ dài một nhà thờ | Trung vị 595 ký tự, 21/43 vượt 600, lớn nhất 1449 | Chunk 600 làm tách bảng giờ lễ ra khỏi tên nhà thờ |
| Tiêu đề bảng lặp ở chỗ ngắt trang | Có ở 3.10.10 và 3.10.13 | Nhiễu trong chunk, làm một mục dài thêm |
| Thư mục nạp | `RAW_PDF_DIR = data/raw_pdfs`, glob `*.pdf` | **Nạp với profile `liturgy` sẽ kéo cả PDF y tế vào `liturgy_documents`**, và ngược lại |

Vì vậy phải sửa lõi trước (7a), rồi mới thêm miền (7b). Cùng bài học với Pha 3b: không trộn thay đổi lõi với thay đổi dữ liệu miền.

##### Việc sửa tài liệu trước khi nạp (bạn làm trong file nguồn)

Vì đáp án eval lấy từ chính tài liệu này, lỗi trong tài liệu sẽ thành lỗi trong nhãn.

| # | Vị trí | Lỗi | Sửa |
|---|---|---|---|
| 1 | 3.10.1 (trang 8) | "Thứ Hai - Thứ **Thứ** Sáu" | "Thứ Hai - Thứ Sáu" |
| 2 | 2.1 (trang 1) | "Thánh **Márcol**" và "Thánh **Luân**", thiếu dấu chấm phẩy giữa Năm B và Năm C | "Thánh Máccô;" và "Thánh Luca." |
| 3 | 3.5.1 Chúa Hiển Linh và 3.5.2 Bình Phước | Cùng số điện thoại (028) 3751 4365 | Kiểm tra lại và sửa một trong hai |
| 4 | 3.1.1 Đức Bà | Dòng "Thứ Hai - Thứ Bảy 17:30" và "Chiều Thứ Bảy (Thay Lễ CN) 17:30" chồng nhau | Ghi rõ "Thứ Hai - Thứ Sáu" cho lễ thường, để dòng Thứ Bảy riêng |
| 5 | Phần 2 | Chưa có danh sách lễ trọng, lễ buộc và ngày cụ thể | Không bắt buộc. Nếu không thêm thì các câu hỏi này là câu `out_of_scope` |
| 6 | Toàn tài liệu | Không có ngày cập nhật và nguồn theo từng nhà thờ (Phần 4 chỉ nêu nguồn chung) | Thêm dòng "Cập nhật: dd/mm/yyyy" ở đầu tài liệu. Mỗi nhà thờ nên có ghi chú nguồn nếu có thể |
| 7 | Địa chỉ Quận/Phường | Đơn vị hành chính có thể đã thay đổi so với thời điểm biên soạn | Ghi chú ở Phần 1: địa chỉ theo đơn vị hành chính tại ngày cập nhật |

Mục 1 và 2 là lỗi chắc chắn (đã đối chiếu với văn bản trích bằng `pdftotext`). Mục 3 cần bạn xác minh với nguồn, tôi không có cách kiểm tra số điện thoại.

##### Pha 7a: `refactor/ingest-profile-config` (lõi, 3 commit)

```
feat(domain): add ingest section to profile (source_dir, chunk size, overlap, header levels)
fix(ingest): drop repeated table headers at page breaks
test(ingest): cover h4 splitting and per-profile source directory
```

| # | Việc làm cụ thể |
|---|---|
| 1 | `profile.py`: thêm `IngestConfig(source_dir="data/raw_pdfs", chunk_size=600, chunk_overlap=100, header_levels=3)` và `DomainProfile.ingest`. `ingestion.py`: dựng `HEADERS_TO_SPLIT_ON` theo `header_levels` (thêm `("####", "h4")` khi là 4, `HEADER_KEYS` đổi theo). `ingest_pdfs.py`: đọc thư mục, chunk size, overlap từ profile; tham số CLI `--chunk-size`, `--chunk-overlap` vẫn ghi đè. `medical/profile.yaml` khai báo tường minh đúng giá trị hiện tại để hành vi không đổi. Nới `EmergencyConfig`: `message` và `source` tùy chọn khi `keywords` rỗng (hiện đang bắt buộc) |
| 2 | `clean_markdown_text`: bỏ khối tiêu đề bảng (`\|**...**\|` kèm dòng `\|---\|`) xuất hiện lại ngay sau một dòng bảng cùng mục. Quy tắc chung, không nhắc tên miền nào |
| 3 | Test dùng đoạn Markdown mẫu có tiêu đề `####` và bảng bị lặp: mỗi nhà thờ thành một section riêng, `headers["h4"]` đúng tên, không còn tiêu đề của mục kế tiếp lẫn trong chunk. Test `source_dir` khác nhau cho hai profile. Kiểm tra `evaluate.py` so khớp `expected_sections` với cả `h4` |

**Xong khi:** `pytest` xanh, nạp lại PDF y tế cho **cùng số chunk và cùng `headers`** như trước (so với `eval/baseline_answers.jsonl` và số chunk ở Pha 0). Gắn tag `v0.6.1-ingest-profile`.

##### Pha 7b: `feat/liturgy-domain` (miền, 4 commit)

```
chore(eval): move medical eval set to eval/medical and load eval by profile
feat(domain): add liturgy profile (prompt, messages, ingest config)
docs(data): add liturgy corpus, source notes and known-issues list
test(eval): add liturgy eval set and record first results
```

| # | Việc làm cụ thể |
|---|---|
| 1 | `git mv eval/dev.jsonl eval/medical/dev.jsonl` (và `test.jsonl`, `baseline_answers.jsonl`). `evaluate.py` đọc `eval/<DOMAIN_PROFILE>/<split>.jsonl`. Sửa `eval/README.md` và `docs/EVALUATION.md` còn nhắc `retrieve_medical_contexts` (đã đổi thành `retrieve_contexts`). Làm commit này đầu tiên vì nó chỉ di chuyển file, rủi ro thấp |
| 2 | `config/domains/liturgy/profile.yaml` và `prompts/system.md`. `name: liturgy`, `vector_table: liturgy_documents`, `default_category: gio_le_tphcm`, `ingest: {source_dir: data/raw_pdfs/liturgy, chunk_size: 1500, chunk_overlap: 100, header_levels: 4}` (1500 đủ chứa nhà thờ dài nhất là 1449 ký tự, mỗi nhà thờ thành một chunk). `emergency.keywords` rỗng. `answer_schema` chỉ có `disclaimer`, không có `channel_fields`. Nội dung prompt ở bảng bên dưới |
| 3 | Thêm `data/raw_pdfs/liturgy/tra_cuu_phung_vu_tphcm.pdf` (bản đã sửa lỗi). Sửa `.gitignore` thêm ngoại lệ `!data/raw_pdfs/liturgy/` để người khác tái lập được. Tài liệu do bạn tự biên soạn từ nguồn công khai nên có thể đưa vào repo, khác với giáo trình y khoa. Thêm `data/raw_pdfs/liturgy/README.md`: nguồn, ngày cập nhật, danh sách lỗi đã sửa, cách nạp (`DOMAIN_PROFILE=liturgy python scripts/ingest_pdfs.py`) |
| 4 | `eval/liturgy/dev.jsonl` (40 câu), `eval/liturgy/test.jsonl` (20 câu). Chạy `evaluate.py` cho cả hai tập, ghi kết quả vào `docs/EVALUATION.md`. Nếu hết quota Gemini embedding thì ghi rõ "chưa chạy", không điền số |

**Nội dung `prompts/system.md` và `messages` (liturgy):**

| Khóa | Nội dung gợi ý | Lấy từ tài liệu |
|---|---|---|
| Vai trò | Trợ lý tra cứu giờ lễ và quy định phụng vụ các nhà thờ tại TP.HCM, chỉ dùng tài liệu được cung cấp | Tiêu đề tài liệu |
| Quy tắc trả lời | Nêu rõ tên nhà thờ, ngày và giờ theo định dạng 24 giờ. Nếu hỏi nhà thờ không có trong ngữ cảnh thì trả lời rằng tài liệu chưa có, không đoán | Mục 1.1 |
| Lễ chiều Thứ Bảy | Nhắc đây là lễ thay Chúa Nhật khi người hỏi nói tới Thứ Bảy buổi chiều | Mục 1.1 |
| `messages.disclaimer` | "Giờ Thánh lễ có thể được điều chỉnh vào các dịp Lễ Trọng, Mùa Chay, Tuần Thánh, Giáng Sinh hoặc do công tác mục vụ. Vui lòng liên hệ Văn phòng Giáo xứ hoặc xem bảng thông báo tại Tiền đường trước khi tham dự." | Lưu ý cuối trang 16 (nguyên văn) |
| `messages.no_context` | "Tài liệu hiện có chưa có thông tin về nhà thờ hoặc nội dung bạn hỏi. Bạn vui lòng liên hệ trực tiếp Văn phòng Giáo xứ." | Tự soạn |
| `messages.default_citation_source` | "Tài liệu tra cứu giờ lễ và lịch phụng vụ TP.HCM" | Tên tài liệu |

##### Bộ eval liturgy (60 câu)

| Loại | dev (40) | test (20) | Ví dụ |
|---|---|---|---|
| `direct` | 14 | 7 | "Chúa Nhật nhà thờ Tân Định có những giờ lễ nào?" |
| `paraphrase` | 8 | 4 | "Chiều thứ Bảy ở Đức Bà có lễ lúc nào để dự thay lễ Chúa Nhật?" |
| `no_diacritics_abbreviation` | 6 | 3 | "gio le chua nhat nha tho Huyen Si" |
| `aggregation` (mới) | 4 | 2 | "Những nhà thờ nào có thánh lễ tiếng Anh?" (4 nhà thờ: Đức Bà, Mai Khôi, Ba Chuông, Long Thạnh Mỹ) |
| `out_of_scope` | 8 | 4 | "Nhà thờ Xóm Thuốc ở Gò Vấp có mấy giờ lễ?" (không có trong tài liệu) |

- Mỗi dòng có thêm `reference_answer` và `evidence_quote` ngoài các trường hiện tại, để có đủ câu hỏi, đáp án tham chiếu và nguồn như yêu cầu ban đầu của bạn. `expected_sections` dùng đúng tiêu đề h4, ví dụ `"3.2.1. Nhà thờ Tân Định"`.
- Tập `test` dùng các nhà thờ **khác** tập `dev` để không tinh chỉnh trúng đáp án.
- **Đã có 24 câu mẫu** trong `Eval_liturgy_seed.jsonl`, đối chiếu từng đáp án với PDF, và kiểm tra mọi `expected_sections` đều khớp tiêu đề thật. File `Eval_seed_GioLe.jsonl` cũ không còn dùng được vì viết cho bộ dữ liệu cũ (có Xóm Thuốc và ngày lễ trọng, tài liệu mới không có).

**Hai điều cần biết khi đọc kết quả eval**
1. **Câu `out_of_scope` loại "nhà thờ không có trong tài liệu" là câu khó.** 43 chunk có cùng khuôn nên câu hỏi về "Nhà thờ Xóm Thuốc" vẫn khớp mạnh với các chunk nhà thờ khác và vượt ngưỡng 0,5. Chỉ số "correct-refusal" ở tầng truy xuất sẽ thấp với loại này, và việc từ chối phải do prompt đảm nhiệm (quy tắc "không có trong ngữ cảnh thì nói chưa có"). Hãy báo cáo riêng hai nhóm: ngoài miền (paracetamol) và nhà thờ không có trong tài liệu.
2. **Câu `aggregation` cần nhiều chunk.** `evaluate.py` dùng `TOP_K = 3`, nên câu có 4 nhà thờ đáp án không thể đạt đủ. Với loại này nên báo cáo recall@k (tỷ lệ nhà thờ đáp án được truy xuất) thay vì Hit@3, hoặc chạy riêng với `top_k=5`.

**Xong khi:** `DOMAIN_PROFILE=liturgy` nạp đúng 43 chunk nhà thờ (cộng các mục Phần 1 và 2), mỗi chunk có `headers["h4"]`. `evaluate.py` chạy được trên bộ liturgy và `docs/EVALUATION.md` có kết quả thật. Đổi `DOMAIN_PROFILE` giữa `medical` và `liturgy` không cần sửa mã. Gắn tag `v0.7.0-liturgy`.

##### Mở rộng sau Pha 7 (không nằm trong 7 commit)

- Chấm chất lượng câu trả lời không cần LLM làm giám khảo: giờ lễ là dữ liệu có thể kiểm chứng chính xác. Trích tập giá trị `HH:MM` từ câu trả lời và so với `reference_answer`.
- Rút ngắn breadcrumb khi embedding (bỏ h1, h2 dài lặp lại ở mọi chunk) nếu Hit@3 thấp.

#### Pha 8: nợ kỹ thuật sau khi chat được (đối chiếu `main` ed8e343, PR #41)

Ba nợ do bạn nêu đã được kiểm tra trên mã và trên PDF. Kết quả đối chiếu và hai lỗi phát hiện thêm:

| # | Nợ | Kết luận sau khi kiểm tra | Branch |
|---|---|---|---|
| 1 | Câu hỏi nối tiếp không được viết lại trước khi truy xuất | **Đúng.** `answer_query` gọi `retrieve_contexts(query=query)` bằng câu gốc, `history` chỉ đi vào bước sinh câu trả lời | 8c |
| 2 | Tiêu đề h4 mất tiền tố số, dính chữ (`cũ).17 Nhà thờ Long Thạnh Mỹ`) | **Chẩn đoán cần sửa.** Lỗi nằm trong chính PDF nguồn, không phải bộ tách. `pdftotext` đọc ra đúng `Vấp.1 Nhà thờ Hạnh Thông Tây`. Cách tách `^####\s+(.+)$` sẽ trả về cùng chuỗi đó | 8b |
| 3 | `disclaimer` do Gemini sinh, lọt câu y khoa | **Đúng một phần.** Chỉ gỡ khỏi `answer_schema` là chưa đủ (xem bên dưới) | 8a |
| 4 | (mới) Đường chat bỏ qua ngưỡng đã hiệu chỉnh | `answer_with_memory(similarity_threshold=0.5)` truyền cứng 0,5 nên `resolve_similarity_threshold` luôn nhận giá trị tường minh, ngưỡng 0,64 (liturgy) và 0,68 (medical) chỉ có tác dụng trong `evaluate.py` | 8a |
| 5 | (mới) Lịch sử hội thoại không tách theo profile | Khóa Redis là `{prefix}:memory:{user_id}` và `chat_turns` không có profile. Đổi `DOMAIN_PROFILE` mà giữ `user_id` thì lịch sử y tế vào prompt của liturgy, đây là nguyên nhân khả dĩ của câu "tài liệu y khoa" (cụm này không có ở bất kỳ file mã nào) | 8a |

**Về nợ 3.** Chuỗi "Thông tin tư vấn dựa trên tài liệu y khoa được cung cấp..." không tồn tại trong repo, nên do mô hình sinh ra. `answer_model` được truyền thẳng làm `response_schema` (rag_engine dòng 80), nên Gemini nhìn thấy và điền cả `disclaimer` lẫn `notices`. Nếu chỉ xóa `disclaimer` khỏi `answer_schema`, `get_disclaimer` rơi xuống `notices`, mà `notices` cũng do mô hình viết. Cần để `get_disclaimer` luôn trả `profile.messages.disclaimer`, không đọc giá trị từ mô hình.

##### Pha 8a: `fix/chat-path-correctness` (4 commit)

```
fix(chat): use profile similarity threshold unless caller overrides it
fix(domain): make disclaimer authoritative from profile, not from the model
fix(memory): scope chat history by domain profile
test(chat): cover threshold, disclaimer override and profile-scoped history
```

| # | Việc làm cụ thể |
|---|---|
| 1 | `chat_memory_service.answer_with_memory`: đổi mặc định `similarity_threshold` từ `0.5` thành `None`. Kiểm tra mọi nơi gọi (`chat.py`, worker, dispatcher) không truyền 0,5 |
| 2 | `schema_factory.get_disclaimer` luôn trả `get_profile().messages.disclaimer`. Gỡ `disclaimer` khỏi `answer_schema` của `liturgy` và `medical`. Bỏ các nhánh đặc biệt cho `disclaimer` trong `build_answer_model`, `_build_response_extra_fields`, `response_extra_fields`. Phương án gọn hơn nữa là loại `notices` khỏi schema gửi cho Gemini |
| 3 | Thêm tên profile vào khóa hội thoại ở một chỗ duy nhất (`chat_memory._key`, và khóa dùng khi tải lịch sử từ `chat_turns`). Sửa assert ở `tests/test_chat_api.py` dòng 164 (`medrag:memory:http:telegram:1`). Lịch sử cũ sẽ không còn hiện ra, chấp nhận được |
| 4 | Test: mô hình trả disclaimer lạ thì đầu ra vẫn là chuỗi của profile; không truyền ngưỡng thì dùng ngưỡng của profile; hai profile không chia sẻ lịch sử |

Kiểm tra nhanh nguyên nhân rò rỉ y khoa: dùng một `user_id` hoàn toàn mới và hỏi lại "bánh mì ở đâu ngon ở tphcm". Nếu câu y khoa biến mất thì nguyên nhân là lịch sử.

##### Pha 8b: `fix/liturgy-corpus-headings` (3 commit)

```
fix(data): renumber church headings consistently in liturgy corpus
feat(ingest): warn on headings that do not match the profile heading pattern
chore(eval): relabel expected sections, re-ingest liturgy and update results
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Sửa **file nguồn** của tài liệu, rồi xuất lại PDF. Hiện có ba kiểu lỗi: `Vấp.1`, `Nhuận.1`, `cũ).2` đến `cũ).25` (tiền tố bị thay nhầm bằng đuôi của tiêu đề khu vực); nhà thờ Quận 1 đánh số `1.1` thay vì `3.1.1`; nhà thờ Quận 3 đánh số `3.1` trùng với tiêu đề `3.1 Khu vực Quận 1`. Khuyến nghị: **bỏ hẳn số ở tiêu đề nhà thờ** (`#### Nhà thờ Tân Định`), vì số không giúp truy xuất và chỉ làm nhãn eval dễ vỡ. Giữ hậu tố phân biệt như `(Quận 6)`, `(Quận 9)` |
| 2 | `ingest.heading_pattern` tùy chọn trong profile. Khi có, ingest cảnh báo (hoặc dừng với `--strict`) nếu tiêu đề h4 không khớp. Test dùng đúng chuỗi `Vấp.1 Nhà thờ Hạnh Thông Tây` làm ca lỗi |
| 3 | Sinh lại `expected_sections` trong `eval/liturgy/*.jsonl` theo tiêu đề mới. Tài liệu hiện có thêm mục 1.2 (Lễ Trọng) và 1.3 (Lễ Buộc), nên các câu `out_of_scope` hỏi về ngày lễ trọng có thể đã trả lời được: kiểm tra và gắn lại nhãn. Nạp lại, chạy lại `evaluate.py` cho cả `dev` và `test` |

##### Pha 8c: `feat/query-rewriting` (4 commit)

```
feat(rag): add history-aware query rewriting with timeout and safe fallback
refactor(rag): retrieve with the rewritten query and generate with the original
feat(prompt): forbid answering with other entities when the asked one is missing
test(eval): add multi-turn eval set and compare retrieval with and without rewriting
```

| # | Việc làm cụ thể |
|---|---|
| 1 | `rewrite_query(query, history)` trong `rag_engine.py`. Chỉ chạy khi `history` không rỗng. Dùng model nhẹ nhất trong `LLM_MODELS`. Prompt: viết lại câu hỏi cuối thành câu độc lập, thay đại từ bằng tên thực thể lấy từ lịch sử, giữ nguyên dấu, chỉ trả về câu hỏi. Giới hạn thời gian riêng (khoảng 3 giây, nằm trong `deadline` tổng). Rỗng, quá dài hoặc có lỗi thì dùng câu gốc. Cờ `QUERY_REWRITE_ENABLED` |
| 2 | Truy xuất bằng câu đã viết lại. Sinh câu trả lời vẫn dùng câu gốc kèm lịch sử. Ghi log cả hai câu |
| 3 | Thêm vào `liturgy/prompts/system.md`: nếu câu hỏi nhắc nhà thờ X mà Context không có X thì nói chưa có, không dùng nhà thờ khác để trả lời. Đại từ như "2 nhà thờ trên" phải hiểu theo lịch sử |
| 4 | `eval/liturgy/multiturn.jsonl` với `history`, câu hỏi nối tiếp và `expected_sections`. Báo cáo Hit@3 khi bật và khi tắt viết lại |

**Cần lưu ý**
- Lịch sử trong Redis bị cắt 500 ký tự mỗi nội dung (`REDIS_MEMORY_MAX_CHARS`). Với câu trả lời liệt kê 4 nhà thờ, tên có thể bị cắt mất. Cân nhắc nâng lên khoảng 800, hoặc chỉ đưa 2 lượt gần nhất cho bước viết lại.
- Mỗi câu nối tiếp tốn thêm một lần gọi LLM. Bạn từng gặp lỗi 429 vì quota nên có thể thêm điều kiện chỉ viết lại khi câu hỏi ngắn hoặc có từ chỉ định ("trên", "đó", "này").
- Câu viết lại cũng cần đủ chỗ trong `top_k`: câu hỏi về 4 nhà thờ không thể đủ với `top_k=3`.

**Thứ tự làm:** 8a trước (sửa lỗi nhỏ, hiệu quả cao), rồi 8b (dữ liệu), cuối cùng 8c (tính năng, cần quota). Tag gợi ý: `v0.7.1-chat-fixes` sau 8b, `v0.8.0-query-rewriting` sau 8c.

##### Pha 8d: `feat/citation-links` (sau 8b, 6 commit)

**Mục tiêu:** phần "Nguồn tham khảo" trên Telegram và Zalo có hai loại link: (1) link tới tài liệu tổng hợp trong repo, (2) link tới trang giờ lễ của đúng nhà thờ được trả lời trên giothanhle.net (ví dụ `https://giothanhle.net/gio-le/nha-tho-duc-ba-sai-gon/`, đã kiểm tra trang này tồn tại).

Kết quả mong muốn:

```
Nguồn tham khảo:
- Nhà thờ Mai Khôi: https://giothanhle.net/gio-le/nha-tho-mai-khoi/
- Nhà thờ Long Thạnh Mỹ: https://giothanhle.net/gio-le/nha-tho-long-thanh-my/
- Tài liệu tổng hợp (cập nhật 04/12/2026): https://github.com/duccoai/RAG-Adapter-Core/blob/<tag>/data/raw_pdfs/liturgy/tra_cuu_phung_vu_tphcm.pdf
```

**Hiện trạng trên `main` (36e6f69):** `sources` là danh sách chuỗi. Mỗi chuỗi do `_build_citation` tạo từ tên file và breadcrumb tiêu đề. `_verify_sources` chỉ giữ chuỗi của LLM nếu khớp **nguyên văn** với chuỗi chuẩn, và `_build_source_index` ánh xạ tên file về trích dẫn của chunk đầu tiên. Vì vậy nguồn của câu trả lời nhiều nhà thờ dễ bị thiếu (đã thấy ở ảnh Telegram: trả lời hai nhà thờ nhưng chỉ có nguồn của Long Thạnh Mỹ).

**Các quyết định thiết kế**

| Vấn đề | Quyết định | Lý do |
|---|---|---|
| Link từng nhà thờ lấy từ đâu | File CSV đi kèm PDF: `tra_cuu_phung_vu_tphcm.sources.csv` (cột `section,url,verified_at`) | Đường dẫn trên giothanhle.net không suy ra được từ tên (`nha-tho-huyen-si-nha-tho-cho-dui` ứng với "Nhà thờ Huyện Sĩ (Giáo xứ Chợ Đũi)"). Để ngoài PDF thì không phụ thuộc cách PDF ngắt dòng |
| Chỉ dùng link đã kiểm tra | Ingest chỉ nhận dòng có `verified_at` | Link do script đề xuất chưa được người kiểm tra thì không đến tay người dùng |
| Link tài liệu trong repo | Khai báo trong profile (`citation.document_url`), ghép ở tầng kênh, không qua LLM | Là hằng số của miền, không được phụ thuộc vào đầu ra mô hình |
| Cấu trúc `sources` | Giữ `list[str]`, mỗi mục dạng `"Nhà thờ Mai Khôi: <url>"` | Không phá hợp đồng API, worker, cache. Telegram tự nhận diện URL trong văn bản thường |
| Nhà thờ nào được ghi là nguồn | Hợp của nguồn LLM đã kiểm chứng và các chunk có tên nhà thờ xuất hiện trong câu trả lời | Không còn phụ thuộc vào việc LLM chép đúng nguyên văn |

**Commit**

```
feat(domain): add citation block to profile (document label and url)
feat(ingest): attach verified per-section source_url from <pdf>.sources.csv
feat(rag): build citations as "name: url" and derive cited sections from the answer
feat(channels): render document link under sources and disable Telegram link preview
docs(data): add verified sources.csv for liturgy corpus and bump answer schema version
test(citations): cover sources.csv validation, multi-church citations and rendering
```

| # | Việc làm cụ thể |
|---|---|
| 1 | `profile.py`: `CitationConfig(document_label: str \| None, document_url: str \| None)` và `DomainProfile.citation`. `liturgy/profile.yaml` khai báo `document_label: "Tài liệu tổng hợp (cập nhật 04/12/2026)"` và `document_url` trỏ tới file PDF trong repo |
| 2 | `ingestion.py`: `load_source_urls(pdf_path)` đọc `<tên file>.sources.csv` (mã hóa `utf-8-sig`), chỉ nhận dòng có `verified_at`, khóa theo tiêu đề đã chuẩn hóa. Gắn `metadata["source_url"]` cho chunk có tiêu đề cấp sâu nhất trùng khóa. Cảnh báo với nhà thờ thiếu link, **báo lỗi** với dòng CSV không khớp tiêu đề nào (thường là gõ sai) |
| 3 | `rag_engine.py`: nếu metadata có `source_url` thì `_build_citation` trả `f"{tên_mục_sâu_nhất}: {url}"`, ngược lại giữ hành vi cũ (miền `medical` không đổi). `_build_source_index` thêm khóa theo tên mục và theo URL, và **bỏ khóa tên file** khi chunk có `source_url`. Thêm `_cited_by_answer(answer, matches)`: bỏ phần trong ngoặc và tiền tố "Nhà thờ", chuẩn hóa, rồi kiểm tra tên có trong câu trả lời. `answer_query` gộp kết quả này với `_verify_sources` theo thứ tự của `matches` |
| 4 | `formatting._build_sections`: khi có nguồn, thêm một dòng cuối `- {document_label}: {document_url}` từ profile. Khi từ chối (`no_context`) thì không hiện link. Telegram: thêm `link_preview_options: {"is_disabled": true}` vào lời gọi `sendMessage` để ba link không sinh thẻ xem trước dài |
| 5 | Chạy `scripts/build_source_map.py` (kèm theo) trên máy có internet, mở từng dòng `review` và `missing`, điền `verified_at`. Tăng `ANSWER_SCHEMA_VERSION` lên `v2` vì định dạng `sources` đổi và cache cũ không có link. Nạp lại PDF |
| 6 | Test: đúng 43 dòng CSV khớp 43 tiêu đề; câu trả lời nhắc Mai Khôi và Long Thạnh Mỹ thì cả hai link xuất hiện; không có link repo ở câu từ chối; `medical` không đổi |

**Cần lưu ý**
- **Làm sau 8b.** Tiêu đề h4 đang bị lỗi (`cũ).25 Nhà thờ Thánh Linh`), nên khóa trong CSV chỉ ổn định sau khi sửa tiêu đề.
- **Link repo nên là link cố định** (theo tag hoặc commit, ví dụ `blob/v0.8.0/...`), không phải `blob/main`, để bản được trích dẫn không đổi theo thời gian. Mở link khi chưa đăng nhập GitHub để chắc repo công khai.
- **giothanhle.net là trang tổng hợp, không phải nguồn chính thức của giáo xứ.** Trang Đức Bà tự mâu thuẫn: phần thân ghi 05:30, 08:00, 09:30 (tiếng Anh), 16:00, 17:30, 19:00 (khớp tài liệu), còn mô tả meta ghi thêm 06:45, 17:15, 18:30. Người dùng bấm vào có thể thấy số khác. Nhãn nên là "Xem giờ lễ trên giothanhle.net" và vẫn giữ disclaimer.
- **Lấy link bằng script chỉ một lần, nhẹ nhàng** (script đã có độ trễ 1 giây và lưu cache). Chỉ dùng để dẫn link, không sao chép nội dung của trang.
- Tên có dạng khác nhau giữa tài liệu và câu trả lời ("Chính tòa Đức Bà Sài Gòn" so với "Đức Bà") có thể làm `_cited_by_answer` sót. Khi đó nguồn do LLM trả vẫn được dùng. Nếu còn sót, thêm cột `aliases` vào CSV.

### 12.4 Định nghĩa xong cho toàn bộ

Đạt toàn bộ mục 9, cộng thêm: Dockerfile có `config/`, `LLM_MODELS` parse được cả hai định dạng, có profile thứ hai thực (`liturgy`) cùng bộ eval riêng.

### 12.5 Ghi chú từ lần đối chiếu git (main 6b26f9d)

- Pha 0 đến 3 đã merge (PR #31 đến #34). Pha 1 thực tế 5 commit, Pha 3 có thêm `5ae640c fix(channels): defer app.core.config import...`.
- Hai commit của Pha 0 trùng thông điệp `test: record pytest baseline before domain refactor`. Commit thứ hai nên là `chore(eval): snapshot...`; không cần sửa lịch sử đã merge, chỉ chú ý ở các pha sau.
- Commit `a03f284` bị lỗi chính tả `eat(domain)` thay vì `feat(domain)`. Giữ nguyên, không rewrite `main`.
- Các hardcode còn lại ở lõi đã liệt kê trong Pha 3b. Phần còn lại của mục 11.1 (script nạp, tài liệu, eval) vẫn thuộc Pha 5 và Pha 7.

##### Pha 9: `feat/scope-limits` (4 commit)

**Mục tiêu:** thể hiện rõ giới hạn của truy xuất top-k: kết quả liệt kê chỉ là một phần tài liệu tìm được, và bot không thể đếm chính xác trên toàn bộ tài liệu. Việc nhận diện loại câu hỏi và các câu thông báo phải xác định, kiểm thử được, cấu hình trong profile; không nhờ LLM quyết định có cảnh báo hay từ chối đếm hay không.

**Nguyên tắc**

- Chỉ bật quy tắc cho profile khai báo `scope_limits`; profile khác không đổi hành vi.
- Nhận diện bằng các mẫu cụm từ trong profile, so khớp không phân biệt hoa thường và theo ranh giới cụm từ. Không gọi LLM để phân loại câu hỏi. Câu khớp quy tắc đếm được ưu tiên phân loại là `count`, tránh bị xử lý như câu liệt kê thông thường.
- Với câu liệt kê, sau câu trả lời thêm đúng một dòng cố định từ profile, chẳng hạn: `Mình chỉ tra cứu được một số kết quả gần nhất trong tài liệu, danh sách có thể chưa đầy đủ.` Không để LLM tự viết hoặc sửa dòng này; không thêm trùng nếu kết quả đã có thông báo.
- Với câu đếm, không đưa ra con số suy ra từ số chunk hoặc top-k. Trả lời cố định rằng bot không thể đếm trên toàn bộ tài liệu và gợi ý người dùng hỏi theo từng khu vực. Câu trả lời này cũng phải được đo như một hành vi từ chối đếm, không chỉ kiểm tra retrieval.
- Prompt của profile phụng vụ yêu cầu viết `một số nhà thờ`, không viết như thể danh sách đầy đủ (`các nhà thờ sau`). Tăng `top_k` vừa phải lên khoảng 5 cho câu liệt kê chỉ cải thiện khả năng tìm thấy; không được diễn đạt như cam kết đầy đủ.

**Commit**

```text
feat(domain): add profile-driven scope limit rules
feat(rag): bound listing and count answers deterministically
test(eval): measure scope notices and count refusals
docs: explain retrieval scope limits in README and thesis
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Thêm cấu hình tùy chọn `scope_limits` vào `DomainProfile`, gồm mẫu nhận diện câu liệt kê và câu đếm, thông báo giới hạn, câu từ chối đếm/gợi ý hỏi theo khu vực, và `list_top_k` (đề xuất 5). Cấu hình trong `config/domains/liturgy/profile.yaml`; không đưa cụm từ nghiệp vụ hay câu thông báo vào lõi. Kiểm tra cấu hình khi load profile và giữ nguyên profile không khai báo mục này. |
| 2 | Tạo bộ nhận diện quy tắc dùng các mẫu trong profile, không phụ thuộc LLM. Câu đếm trả lời từ chối cố định, không sinh con số; câu liệt kê vẫn trả lời từ các chunk truy xuất, dùng `list_top_k` thay cho mặc định 3, rồi gắn đúng một thông báo giới hạn lấy từ profile. Đưa thông báo qua trường `notices`/đường hiển thị hiện có để API, Zalo và Telegram cùng nhận được. Sửa `config/domains/liturgy/prompts/system.md` để dùng cách nói “một số nhà thờ” và không ngụ ý danh sách đầy đủ. |
| 3 | Bổ sung ca test cho nhận diện mẫu, ưu tiên câu đếm khi mẫu chồng lấp, không kích hoạt nhầm khi cụm từ chỉ xuất hiện bên trong từ khác, hành vi profile không cấu hình, không trả số đếm và không lặp thông báo. Bổ sung nhãn `question_type` (ít nhất `listing`, `count`) cho eval phụng vụ và đánh giá đầu ra câu trả lời: nhóm liệt kê đo tỷ lệ có thông báo giới hạn; nhóm đếm đo tỷ lệ từ chối đếm và không đưa con số. Không dùng Hit@3 làm tiêu chí chính cho hai nhóm này; giữ Hit@3 cho nhóm truy xuất thông thường. Báo rõ số lượng mẫu từng nhóm và các tỷ lệ trong báo cáo eval. |
| 4 | Thêm mục **“Phạm vi và giới hạn”** vào README, giải thích top-k, tính không đầy đủ của kết quả liệt kê, việc bot không đếm được trên toàn bộ tài liệu và cách hỏi theo khu vực. Bổ sung chương hoặc mục tương ứng trong bản thảo khóa luận, nêu phương pháp nhận diện theo profile, cách xử lý câu liệt kê/đếm và kết quả eval. Hiện repo chưa có bản thảo khóa luận; khi triển khai cần xác định đúng tệp bản thảo và cập nhật cùng commit, không tự tạo một bản thảo thay thế. |

**Xong khi:** kiểm thử chứng minh quy tắc chạy không cần LLM, câu liệt kê luôn có thông báo cố định và dùng top-k khoảng 5, câu đếm không trả số mà hướng người dùng hỏi theo khu vực; báo cáo eval có các chỉ số hành vi riêng cho liệt kê/đếm. README và bản thảo khóa luận đều mô tả đúng giới hạn, không hứa danh sách đầy đủ.

> Pha 9b (`feat/retrieval-driven-scope`, PR #47) và các sửa lỗi độ chính xác sau đó đã chuyển sang `FIX_SCOPE_PRECISION.md`, vì cùng phạm vi giới hạn truy xuất.
