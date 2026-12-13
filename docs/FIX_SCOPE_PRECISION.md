# Giới hạn phạm vi truy xuất: Pha 9b (đã merge) và Pha 9c (sửa độ chính xác)

Phạm vi: `app/domain/profile.py` (`ScopeLimitsConfig`), `app/services/rag_engine.py`, `app/services/chat_memory_service.py`, kênh Telegram/Zalo, `scripts/evaluate.py`, `eval/liturgy/*.jsonl`.
Tham chiếu mã: `main` = `0d57a99` (sau PR #47).

---

## Phần A. Pha 9b (đã merge, PR #47; chuyển từ `FIX_HARDCODE_IMPLEMENTATION_v2.md`)

> Phần B (Pha 9c) thay thế nguyên tắc "chặn câu đếm trước truy xuất" của Pha 9b: không còn bộ chặn riêng, mọi câu đi qua một đường và giới hạn được công khai bằng thông báo dựa trên kết quả truy xuất.

#### Pha 9b: `feat/retrieval-driven-scope` (3 commit)

**Mục tiêu:** loại bỏ phụ thuộc vào từ khóa tĩnh `list_patterns` theo từng miền để có thể nạp và kiểm thử nhanh tài liệu/miền mới. Chuyển cảnh báo danh sách chưa đầy đủ sang tín hiệu chạm trần truy xuất (`len(chunks) >= top_k`) và đưa cấu hình mặc định cho giới hạn phạm vi cùng bộ lọc câu hỏi đếm phổ quát về tầng Core.

**Nguyên tắc**

- Không yêu cầu khai báo `list_patterns` trong từng `profile.yaml`. Mọi profile mới tự động kế thừa `ScopeLimitsConfig` mặc định từ Core.
- Truy xuất với `default_top_k` (mặc định `5`). Sau khi lọc ngưỡng tương đồng, nếu `len(chunks) >= top_k` thì đính kèm đúng một lần thông báo giới hạn `list_notice`; nếu ít hơn `top_k` thì không gắn thông báo.
- Chặn câu hỏi đếm trước truy xuất bằng các mẫu mặc định ở Core: `bao nhiêu`, `tổng số`, `số lượng`, `có tất cả`, `how many`, `total number`. Nhánh này không gọi DB/LLM và bỏ qua ghi cache; profile có thể ghi đè danh sách mẫu khi cần.
- Prompt hệ thống yêu cầu cách diễn đạt trung lập như “một số kết quả” hoặc “một số nhà thờ”, không ngụ ý danh sách đầy đủ.

**Commit**

```text
refactor(domain): move universal count patterns and retrieval-driven scope defaults to core
feat(rag): trigger scope truncation notice when retrieved chunks reach top_k
test(eval): update scope limit tests for retrieval-driven truncation and domain-agnostic profiles
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Chuyển `count_patterns`, `default_top_k` và `list_notice` thành mặc định của `ScopeLimitsConfig` tại Core; profile không cần khai báo `list_patterns` hoặc `scope_limits` để dùng các mặc định này. Cho phép profile ghi đè `count_patterns` nếu cần và cập nhật prompt hệ thống theo văn phong trung lập, không hàm ý danh sách đầy đủ. |
| 2 | Đặt `top_k` truy xuất mặc định là `5`. Sau lọc ngưỡng tương đồng, nếu số chunk còn lại đạt `top_k` thì gắn `list_notice` đúng một lần; dưới ngưỡng thì không gắn. Giữ bộ chặn câu hỏi đếm chạy trước truy xuất, không gọi DB/LLM và bỏ qua ghi cache, dùng bộ `count_patterns` mặc định từ Core hoặc giá trị ghi đè của profile. |
| 3 | Cập nhật test scope/eval để xác nhận cảnh báo xuất hiện tại và chỉ tại ngưỡng `top_k`, không lặp thông báo, câu hỏi đếm mặc định bị chặn trước DB/LLM và bỏ qua cache, profile mới không cần `list_patterns`, đồng thời kiểm tra profile có thể ghi đè `count_patterns`. |

**Xong khi:** `pytest` liên quan đến scope/eval xanh; kiểm thử xác nhận cảnh báo chỉ xuất hiện khi `len(chunks) >= top_k` và đúng một lần, câu hỏi đếm mặc định bị chặn trước DB/LLM và không ghi cache, profile mới hoạt động không cần `list_patterns`, và prompt không diễn đạt kết quả như danh sách đầy đủ.

---

## Phần B. Pha 9c: `fix/scope-precision` (4 commit)

### B.1 Kết quả thử trên Telegram (12/12) và nguyên nhân

| # | Câu hỏi | Kết quả | Đánh giá | Nguyên nhân |
|---|---|---|---|---|
| 1 | Chúa nhật nào ở quận 1 | 3 nhà thờ, có thông báo | Đúng | Quận 1 có đúng 3 nhà thờ trong PDF |
| 2 | 17h Chúa nhật ở Thủ Đức | 3/11 nhà thờ, có thông báo | Chấp nhận | Tập con nhưng đã công khai giới hạn |
| 3 | Thánh Linh có **bao nhiêu** khung giờ | Bị từ chối đếm | **Sai** | `count_patterns` có `bao nhiêu` trơ trọi (`profile.py:63-70`); đáp án đúng là 5 khung |
| 4 | Thánh Linh có những khung giờ nào | Đúng, nhưng kèm thông báo | **Sai** | `rag_engine.py:652`: `len(matches) >= top_k` mà `top_k` luôn là 5 nên thông báo gần như luôn hiện |
| 5 | Định dạng | Hiện nguyên `**Nhà thờ ...**` | Lỗi hiển thị | Telegram gửi plain text, LLM viết Markdown |

### B.2 Quyết định thiết kế

- **Bỏ hẳn bộ chặn câu đếm** (`count_patterns`, `count_refusal_message`, nhánh chặn trong `answer_query` và `answer_with_memory`, việc bỏ qua cache cho câu đếm). Mọi câu hỏi đi qua truy xuất; giới hạn được công khai bằng thông báo dựa trên kết quả truy xuất.
- **Không còn chữ nghiệp vụ trong file `.py`**: chữ mặc định của `list_notice` chuyển sang `config/defaults/scope_limits.yaml`; profile có thể ghi đè.
- **Rủi ro chấp nhận có chủ đích:** với câu đếm, LLM vẫn có thể nêu một con số từ các đoạn truy xuất. Giảm nhẹ bằng (a) thông báo giới hạn kèm theo, (b) quy tắc trong prompt không khẳng định tổng số, (c) đo bằng eval. Khóa luận phải ghi rõ đây là lựa chọn "tiết lộ giới hạn kèm đo lường", không phải "chặn bảo đảm".

### B.3 Thiết kế chi tiết

**Thông báo chỉ khi thật sự có thể bị cắt**

`len(matches) >= top_k` chỉ cho biết đã lấy đủ đoạn. Với câu tra cứu một thực thể, đoạn đầu gần câu hỏi hơn hẳn và điểm giảm dần; với câu liệt kê hoặc đếm nhiều thực thể, điểm các đoạn xếp đều. Dùng tín hiệu này, không phụ thuộc từ khóa:

- Thêm `truncation_margin: float` (mặc định `0.05`, khoảng `(0, 1]`) vào `ScopeLimitsConfig`.
- Gắn `list_notice` khi `len(matches) >= top_k` và `max(similarity) - min(similarity) <= truncation_margin`.
- `0.05` chỉ là giá trị khởi đầu; hiệu chỉnh bằng eval (commit 4) rồi ghi giá trị và tỷ lệ đo được vào README/khóa luận. Đây là heuristic, cần nói thẳng điều đó.

**Markdown trên kênh plain text**

- Quy tắc trong `prompts/system.md` của từng profile: viết văn bản thuần, không `**`, không `#`, không bảng.
- `strip_markdown_emphasis()` trong `app/channels/formatting.py` bỏ `**`/`__` và `#` đầu dòng, gọi ở đường gửi Telegram/Zalo làm chốt cuối. Không đụng đường HTTP.

**Quy tắc prompt về số lượng** (cả `liturgy` và `medical`): chỉ nêu những gì có trong các đoạn được cung cấp; không khẳng định tổng số hay mức đầy đủ; với câu hỏi số lượng, nêu các mục tìm thấy và nói rõ đó là các kết quả tìm được.

### B.4 Commit

```text
refactor(rag): remove count pre-filter and rely on retrieval-driven notice
fix(rag): attach truncation notice only when retrieval scores do not tail off
fix(channels): render plain text without markdown emphasis
test(eval): measure notice rates on lookup, listing and count questions
```

Tạo nhánh: `git switch main && git pull && git switch -c fix/scope-precision`; dùng `git add <file>`, không `git add .`.

| # | Việc làm cụ thể |
|---|---|
| 1 | Xoá `count_patterns`, `count_refusal_message`, `classify_scope_question`, `ScopeQuestionType` và nhánh `scope_question_type == "count"` trong `rag_engine.py`, cùng chỗ gọi và nhánh bỏ cache trong `chat_memory_service.py`. Tạo `config/defaults/scope_limits.yaml` (`list_notice`, `default_top_k`) và cho loader đọc làm mặc định; `profile.py` không còn chuỗi tiếng Việt. Sửa `tests/test_domain_profile.py:96`, `tests/test_scope_limits.py`. Kiểm tra `Dockerfile` đã copy `config/defaults/`. Dùng `rg "count_patterns\|count_refusal\|classify_scope"` để chắc không còn sót. |
| 2 | Thêm `truncation_margin` vào `ScopeLimitsConfig`. Sửa điều kiện cuối `answer_query` (~652) theo B.3, đọc điểm từ `matches[i]["similarity"]`. Ghi log `scope notice: n=%d spread=%.3f margin=%.3f attached=%s`. Giữ `result.notices = []` trước khi gắn, vẫn đúng một thông báo. Test: một đoạn thấp dưới `top_k` thì không gắn; đủ `top_k` điểm sát nhau thì gắn một lần; đủ `top_k` nhưng điểm tụt mạnh thì không gắn. |
| 3 | Thêm `strip_markdown_emphasis()` và gọi ở đường gửi Telegram, Zalo. Thêm vào `prompts/system.md` của `liturgy` và `medical` quy tắc văn bản thuần và quy tắc về số lượng ở B.3. Test: `**a**` thành `a`, `# Tiêu đề` thành `Tiêu đề`; văn bản thường và dấu `*` đơn không đổi. |
| 4 | Thêm `expected_scope` (`lookup`, `listing`, `count`) cho mọi dòng `eval/liturgy/{dev,test,Eval_liturgy_seed}.jsonl`; `evaluate.py` kiểm tra giá trị hợp lệ khi load. Báo cáo thêm: tỷ lệ có thông báo trên `lookup` (cần gần 0), trên `listing` và `count` (cần cao), kèm số mẫu từng nhóm. Với `count`, thêm kiểm tra luật đơn giản: câu trả lời có nhắc "một số/các kết quả tìm được" hoặc có thông báo; chấm tay phần còn lại và ghi rõ. Dựa `scripts/sweep_threshold.py` viết `--margin-sweep` thử `0.02 0.03 0.05 0.08 0.10`, chọn giá trị thoả cả hai tỷ lệ, cập nhật mặc định và README. Cần đủ số dòng `count` và `listing` (ít nhất khoảng 8 mỗi nhóm) để tỷ lệ có ý nghĩa; bổ sung từ seed nếu thiếu. |

### B.5 Việc ngoài code

- Kiểm tra `.env` có `QUERY_REWRITE_ENABLED=true`; mặc định `False` là nguyên nhân khả dĩ nhất khiến câu "nhà thờ này" ở lượt sau thất bại.
- Sau khi merge, thử lại đúng 4 câu ở B.1 và một câu nối tiếp.
- Cập nhật README mục "Phạm vi và giới hạn": câu đếm không bị chặn mà được trả lời kèm thông báo; nêu `truncation_margin` đã chọn và đây là heuristic.

### B.6 Xong khi

- Câu 3 trả lời 5 khung giờ; câu "bao nhiêu nhà thờ" được trả lời từ kết quả tìm được kèm thông báo.
- Câu tra cứu một nhà thờ không còn thông báo; câu liệt kê quận 1 và Thủ Đức vẫn có.
- Telegram và Zalo không còn `**`.
- `rg` không còn `count_patterns`, `count_refusal`, `classify_scope`; `profile.py` không còn chuỗi tiếng Việt.
- Báo cáo eval có tỷ lệ thông báo theo `lookup`/`listing`/`count`, `truncation_margin` có dẫn chứng.
