# Hoàn thiện dự án RAG-Adapter-Core: dọn dẹp, dễ dùng, đổi miền lúc chạy và phát hành

Tham chiếu mã: `main` = `84b38ff` (đã gồm Pha 9c). Quy ước giống các pha trước: mỗi pha một branch tạo từ `main` mới nhất, commit nhỏ theo Conventional Commits, `git add <file>` (không `git add .`), `pytest` xanh trước khi mở PR, merge bằng merge commit.

Nguyên tắc dọn dẹp: **file không còn phục vụ người dùng, người đóng góp hay CI thì xoá**. Lịch sử đã có trong git và các tag.

## 0. Tổng quan

| Pha | Branch | Commit | Mục tiêu |
|---|---|---|---|
| 10a | `chore/repo-cleanup` | 4 | Xoá file thừa, đổi tên ảnh, dọn `.gitignore` |
| 10b | `feat/zero-config-default` | 4 | Profile `default` dùng ngay không cần YAML, script tạo miền mới, bỏ tên y tế khỏi mặc định |
| 10c | `feat/runtime-domain-switching` | 6 | Đổi miền lúc chạy (theo request/chat), không cần khởi động lại |
| 10d | `feat/eval-final` | 4 | Eval y tế ngang phụng vụ, số liệu cuối |
| 10e | `docs/refresh-after-refactor` | 5 | Viết lại tài liệu, rút gọn, hướng dẫn cho người không rành kỹ thuật |
| 10f | `chore/quality-gates` | 4 | Lint, kiểu, test tích hợp trong CI |
| 10g | `feat/ops-hardening` | 5 | Health check thật, log `request_id`, rate limit, Docker |
| 10h | `chore/release` | 3 | LICENSE, CHANGELOG, tag, mô tả repo |

Thứ tự cứng: 10a -> 10b -> 10c -> 10d -> 10e -> 10f -> 10g -> 10h. 10e sau 10c và 10d vì tài liệu phải mô tả cơ chế đổi miền mới và dùng số liệu eval thật.

## 0.1 Ba mức sử dụng (thiết kế cho người không rành kỹ thuật)

| Mức | Người dùng | Phải làm gì | Có sẵn từ pha |
|---|---|---|---|
| 0. Mặc định | Người phổ thông | Bỏ PDF vào `data/raw_pdfs/default/`, chạy một lệnh nạp, hỏi đáp ngay. Không đụng YAML, không đụng code | 10b |
| 1. Tạo miền mới có hướng dẫn | Người biết dùng terminal | `python scripts/new_domain.py <tên>`: script hỏi vài câu (tên hiển thị, lời từ chối, câu miễn trừ) rồi tự sinh thư mục và YAML từ mẫu `default` | 10b |
| 2. Tuỳ biến sâu | Lập trình viên | Sửa tay `config/domains/<tên>/`, lấy `medical/` và `liturgy/` làm mẫu nâng cao (từ khoá cấp cứu, `channel_fields`, `scope_limits`, `citation`, `sources.csv`) | có sẵn |

`config/domains/liturgy/` và `medical/` giữ nguyên đường dẫn (dữ liệu, eval, Docker đang dùng); đầu mỗi `profile.yaml` thêm dòng chú thích "Ví dụ nâng cao, xem docs/ADDING_A_DOMAIN.md".

---

## Pha 10a: `chore/repo-cleanup` (4 commit)

**Trước khi xoá, kiểm tra không còn tham chiếu:**

```bash
rg -n "_audit|refactor/baseline|baseline_answers|list_models|clinerules|clineignore|COMMANDS" -g '!docs/_audit/**'
rg -n "schemas.medical|MedicalResponseSchema"
```

```text
chore: remove refactor working notes and stale baselines
refactor(schemas): drop medical.py alias and use get_answer_model directly
chore: remove personal tooling files and debug script
chore(docs): rename demo images and simplify gitignore
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Xoá `docs/_audit/` (6 file), `docs/refactor/baseline.md`, `eval/medical/baseline_answers.jsonl`. Xoá các dòng trỏ tới chúng trong `docs/PROJECT_OVERVIEW.md` và `docs/PROJECT_STATUS.md` để không còn link gãy (hai file này được xử lý ở 10e). |
| 2 | `app/schemas/medical.py` chỉ là alias `MedicalResponseSchema = get_answer_model()`, còn 4 test import: `test_channel_dispatcher.py`, `test_chat_memory.py`, `test_inbound_queue.py`, `test_rag_deadline.py`. Đổi sang `from app.domain.schema_factory import get_answer_model` rồi xoá `medical.py`. (`app/schemas/chat.py` rỗng đã được xoá; `chat_schema.py` đang được `api/v1/chat.py` và `schema_factory.py` dùng nên giữ.) |
| 3 | Xoá `list_models.py` (lỗi cú pháp, chỉ để gỡ lỗi), `.clineignore`, `.clinerules`, `COMMANDS.md` (lệnh chung chung; 3 lệnh hữu ích `uvicorn`, `docker compose up -d --build`, `pytest` chuyển vào README ở 10e). Thêm `.clineignore` và `.clinerules` vào `.gitignore`. |
| 4 | Đổi tên ảnh `docs/images/` sang kebab-case: `demo-edge-cases-1.png`, `demo-edge-cases-2.png`, `demo-redis-memory.png`, `demo-safety-guardrail.png`; cập nhật 4 thẻ `<img>` trong README (hiện còn `%20` và ngoặc). Trong `.gitignore` bỏ cặp `docs/*.md` + `!docs/EVALUATION.md` (dễ làm mất file mới). Chạy `git ls-files | grep -E "pycache|\.pyc"` để chắc không file rác nào được theo dõi. |

**Xong khi:** `pytest` xanh, `rg` ở trên không còn kết quả, `git ls-files` không còn file trong danh sách xoá, README không còn ảnh vỡ.

---

## Pha 10b: `feat/zero-config-default` (4 commit)

Mục tiêu: người không rành kỹ thuật nạp PDF và dùng ngay, không tạo thư mục, không viết YAML.

```text
feat(domain): add zero-config default profile
refactor(config): use neutral default database name rag_db and default profile
feat(scripts): add new_domain scaffold that generates a profile from questions
chore: rename project titles away from medical-specific wording
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Tạo `config/domains/default/profile.yaml` và `prompts/system.md` cho **mọi** tài liệu. Prompt trung lập: chỉ trả lời từ đoạn được cung cấp, nêu nguồn, cùng ngôn ngữ với câu hỏi, văn bản thuần (không Markdown), không khẳng định tổng số hay mức đầy đủ, nói rõ khi tài liệu không có thông tin. `emergency.keywords: []`, `answer_schema: {}`, `scope_limits: {}`, câu từ chối và miễn trừ trung lập (không nhắc y tế hay phụng vụ). `similarity_threshold` đặt mức vừa phải (ví dụ `0.55`) và ghi chú rằng ngưỡng tối ưu phụ thuộc tài liệu, hiệu chỉnh bằng `scripts/sweep_threshold.py`. Nếu `config/domains/_example/` chỉ phục vụ test của Pha 6 thì `git mv` thành `default` và cập nhật test; kiểm tra bằng `rg "_example"` trước khi đổi. Thêm test: profile `default` load được và trả lời (mock LLM) không chứa chữ nghiệp vụ nào. |
| 2 | Đổi `POSTGRES_DB` mặc định từ `medical_db` sang `rag_db` ở `app/core/config.py:62`, `.env.example:16`, `docker-compose.yml:9` và `pg_isready -d` ở dòng 15 (dùng `${POSTGRES_DB:-rag_db}` cho cả hai). Đổi `DOMAIN_PROFILE` mặc định sang `default` (config và `.env.example`). Cập nhật README (bảng biến môi trường) và `docs/EVALUATION.md` (các chỗ ghi `medical_db`). **Máy đang dùng volume cũ:** đặt `POSTGRES_DB=medical_db` và `DOMAIN_PROFILE=medical` trong `.env`, hoặc nạp lại; ghi vào CHANGELOG ở 10h. Kiểm tra `scripts/evaluate.py` và `scripts/ingest_pdfs.py` không còn giả định `medical_db`. |
| 3 | Viết `scripts/new_domain.py <tên>`: kiểm tra tên hợp lệ (chữ thường, số, `-`, `_`) và chưa tồn tại; hỏi tiếng Việt vài câu (tên hiển thị, câu trả lời khi không tìm thấy, câu miễn trừ, từ khoá cấp cứu tuỳ chọn, bật giới hạn phạm vi hay không); copy mẫu `default` sang `config/domains/<tên>/`, điền câu trả lời, tạo `data/raw_pdfs/<tên>/`, rồi in ba bước tiếp theo (bỏ PDF vào, nạp, đặt miền). Mọi chuỗi mặc định đọc từ mẫu `default`, không viết cứng trong script. Test: chạy với đầu vào giả, profile sinh ra load được bằng `get_profile` và qua kiểm tra cấu hình. |
| 4 | Đổi mọi tiêu đề còn "Medical RAG Zalo" (README, docs, comment) thành "RAG Adapter Core". Tìm bằng `rg -n -i "medical rag|y tế" -g '!config/domains/medical/**' -g '!eval/medical/**' -g '!data/**'`. Thêm dòng chú thích "Ví dụ nâng cao" vào đầu `profile.yaml` của `medical` và `liturgy`. |

**Xong khi:** từ máy sạch, chỉ cần bỏ một PDF vào `data/raw_pdfs/default/`, chạy `docker compose up -d` và một lệnh nạp là hỏi đáp được; `python scripts/new_domain.py demo` tạo ra profile chạy được; `rg "medical_db"` không còn kết quả; `pytest` xanh.

---

## Pha 10c: `feat/runtime-domain-switching` (6 commit)

**Vấn đề hiện tại:** miền chọn bằng biến môi trường `DOMAIN_PROFILE` lúc khởi động `app` và `worker`, và bằng cờ CLI khi nạp. Muốn dùng hai miền thì phải chạy hai container hoặc khởi động lại.

**Thiết kế:**

- **Registry:** khi khởi động quét `config/domains/*`, kiểm tra từng profile (profile hỏng thì ghi log và bỏ qua, không làm sập app). `DOMAIN_PROFILE` trở thành **miền mặc định** khi request không nói gì.
- **Miền hiện tại theo request:** dùng `ContextVar`. `get_profile()` đọc miền từ `ContextVar`, nếu trống dùng miền mặc định. Đặt giá trị ở biên request/message và **luôn reset trong `finally`** để không rò sang tác vụ khác. `get_answer_model()` và các hàm được cache phải cache **theo tên miền** (không cache toàn cục).
- **Dữ liệu:** thêm cột `domain` vào bảng chunk, lọc theo miền khi truy xuất; chỉ mục theo `(domain)`. Trước khi làm, đọc cơ chế tên bảng của Pha 4: nếu bảng đã cấu hình theo miền thì giữ nguyên; mặc định khuyến nghị cột `domain` vì không cần tạo bảng động.
- **Khoá cache, bộ nhớ hội thoại:** đã kèm tên profile từ Pha 3; kiểm tra lại để chắc cả hai chứa tên miền thật của request chứ không phải giá trị tĩnh.
- **Chọn miền:** HTTP có trường tuỳ chọn `domain`; Telegram và Zalo dùng lệnh `/domains` (liệt kê) và `/domain <tên>` (chọn), lưu theo chat trong Redis. Miền không tồn tại trả lỗi rõ ràng (422 với API, tin nhắn hướng dẫn với kênh).

```text
refactor(domain): add profile registry and per-request current domain
feat(db): add domain column with migration and domain-scoped retrieval
feat(api): accept optional domain field validated against registry
feat(channels): per-chat domain selection with /domains and /domain commands
feat(ingest): infer domain from folder, add --all and scope replacement by domain
test(domain): prove isolation between domains and concurrent requests
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Thêm `app/domain/registry.py` (`list_domains()`, `get_profile(name=None)`, `domain_context(name)` là context manager đặt và reset `ContextVar`). `get_profile()` hiện tại đọc qua registry; dùng `rg "get_profile\(\)|lru_cache|@cache"` để tìm mọi chỗ cache theo profile toàn cục (`schema_factory`, `get_answer_model`, prompt, ngưỡng) rồi chuyển sang cache theo tên miền. |
| 2 | `migrations/002_domain_column.sql`: thêm cột `domain TEXT NOT NULL DEFAULT '<giá trị>'` và chỉ mục; script `scripts/migrate.py` nhận `--backfill-domain <tên>` để gán miền cho dữ liệu cũ (dữ liệu cũ của bạn là `medical`/`liturgy` tuỳ DB). Mọi truy vấn truy xuất và `replace_source_chunks` thêm điều kiện `domain = $n`. |
| 3 | `api/v1/chat.py`: thêm `domain: str \| None` vào `ChatRequest`, kiểm tra theo registry (422 nếu sai), bọc xử lý bằng `domain_context`. Cập nhật `docs/API.md` ở 10e. |
| 4 | Lệnh `/domains`, `/domain <tên>` cho Telegram và Zalo; lưu khoá Redis `chat_domain:<channel>:<chat_id>`; `InboundDispatcher` và `worker` đọc giá trị này và đặt `domain_context` trước khi trả lời. Nếu người dùng chưa chọn thì dùng miền mặc định. Chuỗi hướng dẫn của hai lệnh đặt trong `config/defaults/` (không viết cứng trong `.py`). |
| 5 | `scripts/ingest_pdfs.py`: bỏ phụ thuộc biến môi trường; thêm `--domain` (mặc định suy ra từ thư mục `data/raw_pdfs/<tên>/` chứa file), `--all` (nạp mọi thư mục có profile tương ứng), in bảng tóm tắt từng miền (số file, số chunk). `evaluate.py` thêm `--domain`. |
| 6 | Test: (a) hai miền có chunk khác nhau, cùng câu hỏi nhưng truy xuất không lẫn; (b) hai request đồng thời khác miền (`asyncio.gather`) mỗi bên dùng đúng prompt và ngưỡng của mình; (c) `ContextVar` được reset sau lỗi; (d) miền lạ bị từ chối; (e) khoá cache và bộ nhớ hội thoại chứa tên miền; (f) `medical` và `liturgy` vẫn trả JSON như trước. |

**Xong khi:** một container `app` phục vụ đồng thời hai miền, chọn qua trường `domain` hoặc `/domain` trên Telegram mà không khởi động lại; nạp nhiều miền bằng `ingest_pdfs.py --all`; test cô lập xanh; kết quả eval của miền cũ không đổi.

---

## Pha 10d: `feat/eval-final` (4 commit)

```text
test(eval): add multiturn and out-of-scope sets for medical domain
test(eval): add expected_scope to medical eval rows
chore(eval): sweep truncation margin and set default
docs(eval): record final metrics for both domains
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Thêm `eval/medical/multiturn.jsonl` và nhóm `out_of_scope` vào `dev`/`test` y tế, cùng định dạng `eval/liturgy`. Mỗi nhóm khoảng 8 mẫu trở lên; không báo phần trăm trên 2-3 mẫu. Đáp án tham chiếu đối chiếu lại với PDF nguồn. |
| 2 | Thêm `expected_scope` (`lookup`, `listing`, `count`) cho các dòng y tế còn thiếu (liturgy đã có từ 9c). |
| 3 | Chạy `--margin-sweep` `0.02 0.03 0.05 0.08 0.10` trên liturgy dev; chọn giá trị làm tỷ lệ thông báo trên `lookup` gần 0 và trên `listing`/`count` cao. Cập nhật mặc định `truncation_margin` nếu khác 0.05. |
| 4 | Chạy eval cuối cho cả hai miền (dev, test, multiturn) và điền `docs/EVALUATION.md`: Hit@3, MRR, tỷ lệ từ chối đúng/sai, tỷ lệ thông báo theo nhóm, số mẫu từng nhóm, ngày chạy, commit, model, cấu hình (`similarity_threshold`, `top_k`, `QUERY_REWRITE_ENABLED`) và lệnh để tái lập. |

**Xong khi:** bảng số liệu đủ hai miền, mọi con số truy ngược được tới một lệnh.

---

## Pha 10e: `docs/refresh-after-refactor` (5 commit)

Mục tiêu: **ít tài liệu, đúng với mã**.

| Giữ / tạo | Nội dung |
|---|---|
| `README.md` | Giới thiệu, **"Bắt đầu trong 3 bước"** cho người không rành kỹ thuật, chọn miền, phạm vi và giới hạn, kiểm thử |
| `docs/ARCHITECTURE.md` | Gộp `PROJECT_OVERVIEW` + `SYSTEM_ARCHITECTURE` + `DATA_FLOW` |
| `docs/DATABASE_SCHEMA.md` | Sửa theo cột `domain` và bảng cấu hình được |
| `docs/API.md` | Đổi tên từ `API_DOCUMENTATION.md`; thêm `domain`, `notices`, `channel_fields` |
| `docs/DECISIONS.md` | Đổi tên từ `TECHNICAL_DECISIONS.md`, loại quyết định lỗi thời |
| `docs/ADDING_A_DOMAIN.md` | Mới: ba mức sử dụng ở mục 0.1 |
| `docs/EVALUATION.md` | Từ 10d |

```text
docs: remove stale status and technical debt snapshots
docs(architecture): merge overview, system and data flow into ARCHITECTURE.md
docs: update API, database schema and decisions for runtime domains
docs: add ADDING_A_DOMAIN guide with three usage levels
docs(readme): shorten README with three-step quickstart and demos by domain
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Xoá `docs/PROJECT_STATUS.md` và `docs/TECHNICAL_DEBT.md` (ảnh chụp cũ, đã sai). Giới hạn còn thật chuyển vào README mục "Giới hạn hiện tại" hoặc GitHub Issues; không giữ danh sách D-xx. |
| 2 | Viết `ARCHITECTURE.md` theo luồng thật: kênh -> `InboundDispatcher` -> chọn miền (registry và `ContextVar`) -> `answer_with_memory` -> `rewrite_query` -> `retrieve_contexts` (lọc `domain`) -> `generate_answer` -> citation và `notices` ở server -> kênh. Một sơ đồ. Xoá ba file cũ sau khi gộp. |
| 3 | Đổi tên `API_DOCUMENTATION.md` -> `API.md`, `TECHNICAL_DECISIONS.md` -> `DECISIONS.md`; cập nhật `DATABASE_SCHEMA.md`; trong `DECISIONS.md` xoá tham chiếu `MedicalResponseSchema`, `recommended_dosage` cố định và ghi các quyết định mới: Domain Profile, `channel_fields`, đổi miền lúc chạy bằng `ContextVar`, thông báo dựa trên truy xuất, không chặn câu đếm. |
| 4 | `ADDING_A_DOMAIN.md` theo 3 mức: mức 0 (`default`), mức 1 (`new_domain.py`), mức 2 (sửa tay, lấy `medical`/`liturgy` làm mẫu: nói rõ từng khối `ingest`, `retrieval`, `emergency`, `channel_fields`, `scope_limits`, `citation` để làm gì). Có bảng "số file phải sửa để thêm miền" (mục tiêu: chỉ thêm file, không sửa mã lõi) làm bằng chứng cho khoá luận. |
| 5 | Rút README còn khoảng 200-250 dòng. Mục "Bắt đầu trong 3 bước": (1) sao chép `.env.example` thành `.env` và điền `GEMINI_API_KEY`; (2) bỏ PDF vào `data/raw_pdfs/default/` rồi `docker compose up -d --build`; (3) `docker compose run --rm app python scripts/ingest_pdfs.py --all` rồi hỏi bot. Thêm 3 lệnh lấy từ `COMMANDS.md`. Demo chia theo miền (y tế: guardrail, Redis memory; phụng vụ: câu liệt kê, thông báo giới hạn, link nguồn); chụp thêm ảnh phụng vụ. Ghi nguồn dữ liệu và lưu ý bản quyền nội dung `giothanhle.net`. |

**Xong khi:** `rg -n -i "medical rag|MedicalResponseSchema|PROJECT_STATUS|TECHNICAL_DEBT"` không còn kết quả ngoài `config/domains/medical/**`; mọi link nội bộ mở được; người ngoài làm theo "3 bước" trên máy sạch chạy được (nhờ một người không phải bạn thử).

---

## Pha 10f: `chore/quality-gates` (4 commit)

```text
chore(ci): add ruff lint and format check
chore(ci): add mypy for app and api packages
test(integration): add pgvector retrieval test with service container
chore(ci): run integration tests in a separate job
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Thêm `ruff` vào `requirements-dev.txt`, cấu hình trong `pyproject.toml` (luật `E,F,I,B`), chạy `ruff check` và `ruff format --check` trong CI. Sửa cảnh báo sẵn có ở commit riêng nếu nhiều (`style: apply ruff fixes`). |
| 2 | `mypy` mức nhẹ cho `app/` và `api/` (`ignore_missing_imports`, không bật `strict`); sửa lỗi thật. |
| 3 | Test đánh dấu `integration` dựng Postgres + pgvector: nạp vài chunk cho hai miền, truy xuất, kiểm tra ngưỡng, `source_url` và **cô lập theo `domain`**. Embedding dùng vector giả, không gọi Gemini. |
| 4 | Tách job `integration` trong `.github/workflows/ci.yml` với service container `pgvector/pgvector:pg16`; giữ job unit nhanh. |

**Xong khi:** CI có ba job (lint/kiểu, unit, integration) đều xanh, badge CI hiển thị trong README.

---

## Pha 10g: `feat/ops-hardening` (5 commit)

**Hiện trạng đã xác nhận:** `/health` trả cố định `status: "healthy"`, không ping PostgreSQL hay Redis. `lifespan` chỉ gọi `init_vector_db()` và `init_redis()` một lần khi khởi động. `CHAT_API_KEY` đang tuỳ chọn.

```text
feat(api): add liveness and readiness endpoints that probe database and redis
chore(docker): add healthcheck, non-root user and pinned base image
feat(core): add request_id to structured logs
feat(api): add rate limit to chat endpoint
feat(core): require chat api key in production
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Tách hai endpoint: `/health/live` (luôn 200 khi tiến trình sống, dùng cho Docker để tránh vòng lặp khởi động lại khi DB tạm hỏng) và `/health/ready` (chạy `SELECT 1` qua pool và `PING` Redis, mỗi lần có timeout ngắn 1-2 giây; 200 khi cả hai tốt, 503 kèm trạng thái từng phần `{"database": "ok", "redis": "down"}`). Giữ `/health` làm bí danh của `/ready` để không phá client cũ. Test bằng cách giả lập lỗi từng thành phần. |
| 2 | `Dockerfile`: user không phải root, `HEALTHCHECK` gọi `/health/live`, ghim phiên bản base image; `docker-compose.yml` dùng `/health/ready` cho `depends_on: condition: service_healthy` của worker. Kiểm tra `config/` đã được copy vào image. |
| 3 | Middleware `request_id` (đọc `X-Request-ID` hoặc tạo mới), đưa vào mọi dòng log và header phản hồi; worker nhận `request_id` từ tin nhắn đã xếp hàng. |
| 4 | Giới hạn tốc độ cho `/api/v1/chat` theo `user_id` hoặc IP (đếm bằng Redis, có sẵn); ngưỡng cấu hình qua `Settings`; vượt ngưỡng trả 429 có `Retry-After`. |
| 5 | Thêm `ENVIRONMENT` (`development`/`production`). Ở `production` ứng dụng từ chối khởi động nếu thiếu `CHAT_API_KEY`; ghi vào README và `.env.example`. |

**Xong khi:** tắt Redis thì `/health/ready` trả 503 còn `/health/live` vẫn 200; log của một request có cùng `request_id`; vượt ngưỡng nhận 429; container không chạy bằng root.

---

## Pha 10h: `chore/release` (3 commit)

```text
chore: add MIT license
docs: add CHANGELOG covering domain profile refactor, scope limits and runtime domains
chore: add project metadata and release notes
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Thêm `LICENSE` (MIT hoặc giấy phép bạn chọn). Với PDF phụng vụ và y tế, ghi nguồn và quyền sử dụng; nếu chưa chắc về quyền công khai, bỏ PDF khỏi repo công khai và hướng dẫn tự nạp (`default` vẫn hoạt động với PDF của người dùng). |
| 2 | `CHANGELOG.md` theo Keep a Changelog: `0.5.0` (Domain Profile) đến `0.8.0` (giới hạn phạm vi), `0.9.0` (bản hoàn thiện). Mục **Breaking**: đổi DB mặc định, `DOMAIN_PROFILE` mặc định `default`, xoá `MedicalResponseSchema`, thêm cột `domain` (cần `migrate.py --backfill-domain`), `/health` đổi ngữ nghĩa. |
| 3 | Đặt phiên bản trong `pyproject.toml`; mô tả và topics GitHub (`rag`, `fastapi`, `pgvector`, `telegram-bot`, `gemini`). Sau merge: `git tag -a v0.9.0`, tạo GitHub Release từ CHANGELOG; bổ sung tag còn thiếu `v0.5.0-domain-profile`, `v0.5.1-neutral-response`, `v0.6.0-domain-agnostic`, `v0.7.0-liturgy`, `v0.8.0-scope-limits` gắn vào commit merge tương ứng. |

---

## Định nghĩa xong cho toàn bộ

- `rg -n -i "medical_db|MedicalResponseSchema|Medical RAG|PROJECT_STATUS|TECHNICAL_DEBT"` không còn kết quả ngoài `config/domains/medical/**`, `eval/medical/**`, `data/**`.
- `git ls-files` không còn: `docs/_audit/*`, `docs/refactor/*`, `list_models.py`, `.clineignore`, `.clinerules`, `COMMANDS.md`, `eval/medical/baseline_answers.jsonl`, `app/schemas/medical.py`, `app/schemas/chat.py`.
- Người không rành kỹ thuật dùng được ngay với profile `default` theo "3 bước"; người biết terminal tạo miền mới bằng `new_domain.py`; lập trình viên tuỳ biến sâu theo mẫu `medical`/`liturgy`.
- Một container phục vụ nhiều miền, chọn lúc chạy (HTTP `domain`, Telegram `/domain`) mà dữ liệu và bộ nhớ không lẫn giữa các miền.
- CI xanh với lint, kiểu, unit, integration; `docker compose up` từ máy sạch chạy được theo README; `/health/ready` phản ánh trạng thái thật.
- `docs/EVALUATION.md` có số liệu hai miền, tái lập được. Có `LICENSE`, `CHANGELOG.md`, tag `v0.9.0`.

## Ghi chú và rủi ro

- **Rò miền giữa các request** là rủi ro lớn nhất của 10c. Phải có test đồng thời (mục 6) và mọi `lru_cache`/biến toàn cục phụ thuộc profile phải được rà bằng `rg` trước khi merge.
- Mặc định `similarity_threshold` của `default` chưa hiệu chỉnh theo tài liệu của người dùng; README phải nói rõ và chỉ cách chạy `sweep_threshold.py`. Đây là giới hạn thật, không nên che.
- Cột `domain` cần backfill cho dữ liệu cũ; kiểm tra trên bản sao DB trước khi chạy thật.
- Danh sách xoá lấy từ `main` ở `84b38ff`; chạy các lệnh `rg` đầu mỗi pha trước khi xoá vì repo có thể đã thay đổi.
- 10f và 10g độc lập nhau, có thể làm song song nhưng nên tuần tự để tránh xung đột `ci.yml` và `README.md`.
