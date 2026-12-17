# RAG Adapter Core - Hướng dẫn thêm miền mới (Adding a Domain)

> Tài liệu này hướng dẫn chi tiết cách mở rộng và thêm một **Domain (Miền kiến thức)** mới vào hệ thống **RAG Adapter Core** theo 3 mức độ, đảm bảo mục tiêu **"chỉ thêm file, không sửa mã lõi"**.

---

## 1. Nguyên tắc cốt lõi: Độc lập cấu hình & Domain Profile

Trong **RAG Adapter Core**, mọi tham số đặc thù của miền đều nằm trong thư mục cấu hình `config/domains/<tên_miền>/`:
- `profile.yaml`: Chứa cấu hình nạp tài liệu (`ingest`), ngưỡng truy xuất (`retrieval`), từ khóa cấp cứu/bảo vệ (`emergency`), cấu trúc schema phản hồi (`answer_schema`), trường hiển thị kênh (`channel_fields`), giới hạn phạm vi (`scope_limits`) và đường dẫn file prompt (`prompt_file`).
- `<prompt_file>.txt`: Chứa system prompt chuyên biệt cho miền đó.

---

## 2. Bảng chứng minh: Số file phải sửa để thêm miền

| Mức độ | Các bước thực hiện | Số file mã nguồn lõi phải sửa | Số file cấu hình/tài nguyên cần thêm |
|---|---|---|---|
| **Mức 0: Dùng profile `default`** | Bỏ file PDF vào `data/raw_pdfs/default/`, chạy lệnh nạp | **0** | **0** (Dùng sẵn `config/domains/default/`) |
| **Mức 1: Dùng script tự động** | Chạy `python scripts/new_domain.py <ten_mien>`, bỏ PDF và nạp | **0** | **2** (`profile.yaml`, `<prompt>.txt`) |
| **Mức 2: Tự tạo/Sửa tay thủ công** | Tạo thư mục, viết `profile.yaml` và prompt dựa trên mẫu (`medical`/`liturgy`) | **0** | **2+** |

> **Kết luận cho khóa luận / báo cáo:** Việc thêm một miền kiến thức mới trong hệ thống hoàn toàn tuân thủ thiết kế hướng cấu hình (Configuration-driven design). **Không có bất kỳ file mã nguồn Python nào (`app/**/*.py`) bị sửa đổi**, chứng minh tính đóng gói, mở rộng cao và tách biệt rõ ràng giữa logic xử lý cốt lõi và dữ liệu nghiệp vụ.

---

## 3. Chi tiết 3 mức thêm miền

### Mức 0: Sử dụng profile mặc định (`default`)
Phù hợp cho kiểm tra nhanh hoặc các tài liệu chung không yêu cầu prompt hay guardrail chuyên biệt.
1. Đặt file tài liệu PDF vào thư mục:
   `data/raw_pdfs/default/`
2. Chạy lệnh nạp tài liệu:
   ```powershell
   docker compose run --rm app python scripts/ingest_pdfs.py --domain default
   ```
3. Khởi chạy và hỏi đáp với bot qua HTTP hoặc Telegram/Zalo.

---

### Mức 1: Tạo miền nhanh bằng script tự động (`new_domain.py`)
Phù hợp khi muốn thiết lập nhanh một miền mới có cấu trúc chuẩn dựa trên mẫu.
1. Chạy lệnh tạo miền mới:
   ```powershell
   python scripts/new_domain.py <ten_mien>
   ```
   Script sẽ tự động tạo:
   - Thư mục `config/domains/<ten_mien>/` kèm `profile.yaml` mẫu và file prompt.
   - Thư mục chứa tài liệu `data/raw_pdfs/<ten_mien>/`.
2. Đặt file PDF vào `data/raw_pdfs/<ten_mien>/`.
3. Chạy nạp tài liệu cho miền đó:
   ```powershell
   docker compose run --rm app python scripts/ingest_pdfs.py --domain <ten_mien>
   ```

---

### Mức 2: Tự thiết kế thủ công (Lấy `medical` / `liturgy` làm mẫu)
Phù hợp khi cần cấu hình chuyên sâu, tinh chỉnh guardrail, schema và định dạng hiển thị kênh riêng biệt.

#### Cấu trúc thư mục cần tạo:
```text
config/domains/<ten_mien>/
├── profile.yaml
└── prompt.txt
```

#### Giải thích chi tiết các khối cấu hình trong `profile.yaml`:

1. **`ingest`**: Cấu hình thư mục nguồn PDF và category mặc định cho miền.
   ```yaml
   ingest:
     source_dir: data/raw_pdfs/<ten_mien>
     default_category: <danh_muc>
   ```

2. **`retrieval`**: Cấu hình ngưỡng tương đồng tối thiểu (`similarity_threshold`) và số lượng chunk tối đa (`top_k`) khi truy xuất vector từ `pgvector`.
   ```yaml
   retrieval:
     similarity_threshold: 0.5
     top_k: 3
   ```

3. **`emergency`**: Khai báo các từ khóa cấp cứu/bảo vệ đầu vào. Nếu câu hỏi của người dùng khớp các từ khóa này, hệ thống sẽ kích hoạt guardrail ngay lập tức mà không gọi DB hay LLM tốn kém.
   ```yaml
   emergency:
     keywords:
       - từ_khóa_1
       - từ_khóa_2
   ```

4. **`answer_schema`**: Định nghĩa các trường thông tin bổ sung ngoài các trường lõi (`answer`, `sources`, `notices`, `urgency_flag`) để sinh schema Pydantic động qua `schema_factory`.
   ```yaml
   answer_schema:
     ten_truong_bo_sung:
       type: string | null
       default: null
   ```

5. **`channel_fields`**: Cấu hình các trường sẽ được hiển thị khi định dạng tin nhắn trả về cho các kênh chat (như Zalo, Telegram).
   ```yaml
   channel_fields:
     - field: ten_truong_bo_sung
       label: "Nhãn hiển thị:"
   ```

6. **`scope_limits`**: Cấu hình các thông báo giới hạn phạm vi truy xuất, số lượng top-k mặc định và biên độ cắt ngắn (`truncation_margin`).
   ```yaml
   scope_limits:
     list_notice: "Thông báo khi kết quả bị giới hạn."
     default_top_k: 5
     truncation_margin: 0.05
   ```

7. **`citation`**: Cấu hình hiển thị và quy tắc kiểm chứng nguồn trích dẫn.
   ```yaml
   citation:
     require_source_match: true
   ```

---

## 4. Kiểm thử miền mới
Sau khi tạo profile và nạp dữ liệu, kiểm thử bằng script đánh giá:
```powershell
python scripts/evaluate.py --domain <ten_mien>
```
Đảm bảo kết quả truy xuất và sinh câu trả lời đúng với ngữ cảnh của miền mới mà không ảnh hưởng đến các miền khác (`medical`, `liturgy`, `default`).
