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
| 10h | `feat/tunnel-auto-webhook` | 6 | Cloudflare Tunnel trong compose và tự đăng ký webhook Telegram: một lệnh `docker compose up -d` là chạy |
| 10i | `chore/release` | 3 | LICENSE, CHANGELOG, tag, mô tả repo |

Thứ tự cứng: 10a -> 10b -> 10c -> 10d -> 10e -> 10f -> 10g -> 10h -> 10i. 10h cần endpoint `/health/live` và `/health/ready` của 10g. 10e sau 10c và 10d vì tài liệu phải mô tả cơ chế đổi miền mới và dùng số liệu eval thật.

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
| 2 | Đổi `POSTGRES_DB` mặc định từ `medical_db` sang `rag_db` ở `app/core/config.py:62`, `.env.example:16`, `docker-compose.yml:9` và `pg_isready -d` ở dòng 15 (dùng `${POSTGRES_DB:-rag_db}` cho cả hai). Đổi `DOMAIN_PROFILE` mặc định sang `default` (config và `.env.example`). Cập nhật README (bảng biến môi trường) và `docs/EVALUATION.md` (các chỗ ghi `medical_db`). **Máy đang dùng volume cũ:** đặt `POSTGRES_DB=medical_db` và `DOMAIN_PROFILE=medical` trong `.env`, hoặc nạp lại; ghi vào CHANGELOG ở 10i. Kiểm tra `scripts/evaluate.py` và `scripts/ingest_pdfs.py` không còn giả định `medical_db`. |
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

## Pha 10h: `feat/tunnel-auto-webhook` (6 commit)

**Mục tiêu:** chạy demo khoá luận trên máy cá nhân chỉ bằng `docker compose up -d`: DB, Redis, app, worker, tunnel công khai và webhook Telegram tự thông suốt.

### Đối chiếu với mã hiện tại (điều chỉnh so với đề xuất ban đầu)

| Điểm | Đề xuất ban đầu | Thực tế trong repo / cách làm |
|---|---|---|
| Đường dẫn webhook | `/api/v1/webhooks/telegram` | **`/api/v1/telegram/webhook`** (router `prefix="/telegram"`, `@router.post("/webhook")`). Định nghĩa một hằng số duy nhất dùng cho cả router lẫn đăng ký |
| Tham số `setWebhook` | chỉ `url` | Phải kèm `secret_token` (`TELEGRAM_WEBHOOK_SECRET`) và `allowed_updates=["message"]` như `scripts/set_telegram_webhook.py` đang làm, nếu không webhook sẽ bị từ chối hoặc không an toàn |
| Gọi API | URL dạng `setWebhook?url=...` | Dùng `POST` JSON như script hiện có; token bot không được in ra log |
| Tránh trùng lặp | viết mới trong `lifespan` | Tách logic của `scripts/set_telegram_webhook.py` thành module dùng chung, script và `lifespan` cùng gọi |
| "Đợi `/health/ready` xanh" | gọi trong `lifespan` | `lifespan` chạy **trước** khi server nhận request nên không tự gọi `/health/ready` ngay được. Dùng **tác vụ nền** khởi động từ `lifespan` (không chặn khởi động), đợi readiness rồi mới đăng ký |
| Named Tunnel "dạng `bot.tenban.workers.dev`" | miễn phí, có sẵn tên miền | Tunnel **không dùng `workers.dev`**: muốn có hostname cố định cần một tên miền của bạn đã thêm vào Cloudflare (có thể dùng gói miễn phí). Không có tên miền thì dùng Quick Tunnel (URL đổi mỗi lần chạy lại) |
| Quick Tunnel: ghi log URL ra volume | script đọc log | Dùng cổng metrics của `cloudflared`: chạy với `--metrics 0.0.0.0:2000` rồi gọi `http://tunnel:2000/quicktunnel` để lấy `hostname` (không phải phân tích log, không cần volume). Xác minh trên đúng phiên bản `cloudflared` đã ghim |

### Thiết kế

- **Compose profiles:** hai service `tunnel-named` (profile `named`) và `tunnel-quick` (profile `quick`). Đặt `COMPOSE_PROFILES=quick` hoặc `named` trong `.env` thì `docker compose up -d` vẫn là một lệnh duy nhất; không đặt thì không có tunnel, chạy local như cũ.
  - Named: `cloudflare/cloudflared:<phiên bản ghim>`, lệnh `tunnel --no-autoupdate run --token ${CLOUDFLARE_TUNNEL_TOKEN}`; hostname công khai trỏ tới `http://app:8000` cấu hình trong bảng điều khiển Cloudflare Zero Trust. `PUBLIC_BASE_URL` điền tay bằng hostname đó.
  - Quick: lệnh `tunnel --no-autoupdate --metrics 0.0.0.0:2000 --url http://app:8000`, không cần tài khoản.
- **Đăng ký tự động (opt-in):** `TELEGRAM_AUTO_WEBHOOK=false` mặc định. Chỉ khi bật mới có tác vụ nền. Lý do: `setWebhook` **ghi đè** webhook hiện tại của bot; chạy thử trên máy dev có thể vô tình cướp webhook của bot đang chạy ở nơi khác.
- **Thứ tự của tác vụ nền** (có timeout tổng, ví dụ 120 giây, và retry lùi dần):
  1. Xác định URL công khai: `PUBLIC_BASE_URL` nếu có; nếu không và có `QUICK_TUNNEL_METRICS_URL` thì lấy từ `/quicktunnel`. Bắt buộc `https://`.
  2. Đợi `/health/ready` nội bộ (`127.0.0.1:8000`) trả 200.
  3. Đợi tunnel thật sự tới được app: `GET <URL công khai>/health/live` trả 200 (hostname Quick Tunnel mới cần vài giây để phân giải).
  4. `getWebhookInfo`; nếu URL đã đúng thì bỏ qua (idempotent, tránh gọi lại mỗi lần khởi động).
  5. `setWebhook` với `url`, `secret_token`, `allowed_updates`.
  6. Ghi log kết quả (không có token); lỗi thì ghi cảnh báo và thôi, **không làm sập app**.
- **Bảo mật khi đưa app ra Internet:** tunnel công khai toàn bộ route, kể cả `/api/v1/chat` và tài liệu Swagger. Vì vậy chế độ tunnel phải đi kèm: `CHAT_API_KEY` bắt buộc (`ENVIRONMENT=production` từ 10g), rate limit đã bật, tắt `/docs` và `/openapi.json` ở production, và đổi `ports` của `app` thành `127.0.0.1:8000:8000` khi dùng tunnel (không mở cổng ra mạng LAN). Webhook Telegram vẫn xác thực bằng `secret_token`, Zalo bằng chữ ký.
- Không thêm Zalo: phạm vi chỉ là Telegram; Zalo vẫn cấu hình webhook thủ công trên trang quản trị của họ.

```text
refactor(telegram): extract webhook registration into a reusable module
feat(config): add public base url, auto webhook and quick tunnel settings
feat(telegram): register webhook in background after readiness with retry
chore(docker): add cloudflared named and quick tunnel services under compose profiles
test(telegram): cover automatic webhook registration paths
docs: document tunnel setup and update telegram webhook section
```

| # | Việc làm cụ thể |
|---|---|
| 1 | Tạo `app/channels/telegram/webhook.py` với: hằng số `TELEGRAM_WEBHOOK_PATH = "/api/v1/telegram/webhook"` (router dùng cùng nguồn), `validate_public_url()`, `build_payload()`, `get_webhook_info()`, `set_webhook()`. Sửa `scripts/set_telegram_webhook.py` gọi module này, giữ nguyên giao diện dòng lệnh, mã thoát (0/1/2) và việc không in token. Test cũ của script phải vẫn xanh. |
| 2 | `Settings`: `TELEGRAM_AUTO_WEBHOOK: bool = False`, `PUBLIC_BASE_URL: str \| None`, `QUICK_TUNNEL_METRICS_URL: str \| None`, `WEBHOOK_REGISTER_TIMEOUT: float = 120`. Validator: `PUBLIC_BASE_URL` phải `https://`, bỏ `/` cuối; bật `TELEGRAM_AUTO_WEBHOOK` thì yêu cầu `TELEGRAM_ENABLED`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` và một trong hai nguồn URL, nếu thiếu thì báo lỗi cấu hình rõ ràng khi khởi động. |
| 3 | Thêm `register_webhook_when_ready()` vào module trên theo thứ tự thiết kế; khởi động bằng `asyncio.create_task` trong `lifespan` chỉ khi `TELEGRAM_AUTO_WEBHOOK`, giữ tham chiếu tác vụ và `cancel()` khi tắt app. Mọi chuỗi mặc định/log đặt rõ ràng, không chứa token. Phụ thuộc `/health/ready` và `/health/live` của 10g. |
| 4 | `docker-compose.yml`: thêm `tunnel-named` (profile `named`, `CLOUDFLARE_TUNNEL_TOKEN`) và `tunnel-quick` (profile `quick`, metrics `2000`), cả hai `depends_on: app: condition: service_healthy`, `restart: unless-stopped`, image ghim phiên bản. Đổi `ports` của `app` thành `127.0.0.1:8000:8000`. `.env.example`: thêm `COMPOSE_PROFILES=`, `CLOUDFLARE_TUNNEL_TOKEN=`, `PUBLIC_BASE_URL=`, `QUICK_TUNNEL_METRICS_URL=http://tunnel-quick:2000`, `TELEGRAM_AUTO_WEBHOOK=false`, kèm chú thích từng chế độ. |
| 5 | Test (mock `httpx`, không gọi mạng thật): cờ tắt thì không gọi gì; thiếu token/secret/URL thì lỗi cấu hình; URL không phải `https` bị từ chối; lấy hostname từ `/quicktunnel` thành URL đầy đủ có `TELEGRAM_WEBHOOK_PATH`; `getWebhookInfo` đã đúng URL thì bỏ qua `setWebhook`; payload có `secret_token` và `allowed_updates`; retry rồi thành công; hết timeout thì ghi cảnh báo và không ném lỗi; token không xuất hiện trong log; tác vụ bị huỷ sạch khi tắt app; script CLI vẫn hoạt động như cũ. |
| 6 | Cập nhật README mục "Đưa webhook Telegram lên môi trường thử nghiệm" (hiện hướng dẫn chạy `cloudflared` tay và `python scripts/set_telegram_webhook.py`) thành ba lựa chọn: (1) Quick Tunnel một lệnh cho demo, (2) Named Tunnel với tên miền riêng, (3) thủ công như cũ. Ghi rõ lưu ý bảo mật ở trên, việc `setWebhook` ghi đè webhook cũ, và rằng Quick Tunnel đổi URL mỗi lần chạy lại nên chỉ phù hợp demo. |

**Xong khi:** với `COMPOSE_PROFILES=quick`, `TELEGRAM_ENABLED=true`, `TELEGRAM_AUTO_WEBHOOK=true` và token trong `.env`, chạy `docker compose up -d` rồi nhắn bot trên Telegram nhận được trả lời mà không chạy thêm lệnh nào; `docker compose restart` không đăng ký lại khi URL không đổi (với Named Tunnel); `getWebhookInfo` hiển thị đúng URL và không có lỗi giao hàng; tắt cờ `TELEGRAM_AUTO_WEBHOOK` thì app không đụng tới webhook; log và `docker compose config` không lộ token; `pytest` xanh.

**Kiểm thử thủ công** (nhờ thêm một người thử): từ máy sạch làm đúng theo README; kiểm tra gọi `/api/v1/chat` qua URL công khai mà không có `CHAT_API_KEY` bị từ chối; `/docs` không truy cập được qua URL công khai ở production.

---

## Pha 10i: `chore/release` (3 commit)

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
- `docker compose up -d` với `COMPOSE_PROFILES=quick` và `TELEGRAM_AUTO_WEBHOOK=true` đưa bot Telegram vào hoạt động không cần thêm lệnh.
- CI xanh với lint, kiểu, unit, integration; `docker compose up` từ máy sạch chạy được theo README; `/health/ready` phản ánh trạng thái thật.
- `docs/EVALUATION.md` có số liệu hai miền, tái lập được. Có `LICENSE`, `CHANGELOG.md`, tag `v0.9.0`.

## Ghi chú và rủi ro

- **Rò miền giữa các request** là rủi ro lớn nhất của 10c. Phải có test đồng thời (mục 6) và mọi `lru_cache`/biến toàn cục phụ thuộc profile phải được rà bằng `rg` trước khi merge.
- Mặc định `similarity_threshold` của `default` chưa hiệu chỉnh theo tài liệu của người dùng; README phải nói rõ và chỉ cách chạy `sweep_threshold.py`. Đây là giới hạn thật, không nên che.
- Cột `domain` cần backfill cho dữ liệu cũ; kiểm tra trên bản sao DB trước khi chạy thật.
- Danh sách xoá lấy từ `main` ở `84b38ff`; chạy các lệnh `rg` đầu mỗi pha trước khi xoá vì repo có thể đã thay đổi.
- **Quick Tunnel** đổi URL mỗi lần chạy lại và có thể bị Cloudflare giới hạn; chỉ dùng cho demo. **Named Tunnel** cần tên miền riêng đã thêm vào Cloudflare.
- 10f và 10g độc lập nhau, có thể làm song song nhưng nên tuần tự để tránh xung đột `ci.yml` và `README.md`.

---

## Nhánh hotfix: `fix/followup-retrieval` (4 commit)

**Nguồn lỗi:** kiểm thử demo ngày 15/12 cho thấy hai lỗi.

- **Lỗi 1 (câu hỏi nối tiếp truy xuất sai):** ở phụng vụ, lượt "Nhà thờ đó có lễ buổi tối không?" bị trả lời "không có thông tin", trong khi PDF ghi Đức Bà có lễ Chúa nhật 19:00. Ở y tế, lượt "Với trường hợp đó có cần đi khám ngay không?" trả lời "không có thông tin" và lạc sang bệnh trĩ, trong khi PDF (mục Cảm/Cúm, "Cần điều trị khi") nêu người lớn tuổi là trường hợp cần điều trị. Cả hai đều là câu hỏi dùng đại từ, phụ thuộc lịch sử.
- **Lỗi 3 (nguồn bịa trong cảnh báo cấp cứu):** cảnh báo cấp cứu hiện ghi "Nguồn tham khảo: Quy trình Sơ cấp cứu Khẩn cấp - Bộ Y tế". Chuỗi này nằm cứng tại `config/domains/medical/profile.yaml:28`, không phải đoạn được truy xuất từ tài liệu.

**Nguyên tắc:**

- Chưa kết luận nguyên nhân Lỗi 1 khi chưa có log. Commit 2 chỉ thêm quan sát; commit 3 chỉ được thiết kế lại theo kết quả log (xem bảng quyết định bên dưới).
- Mọi thay đổi chỉ tác động tới lượt có lịch sử. Câu hỏi đơn lẻ (single-turn) phải có kết quả eval không đổi.
- Lỗi 3 sửa độc lập, không chờ Lỗi 1.

**Commit** (commit message kết thúc bằng hai dòng `Co-Authored-By` và `Claude-Session` theo quy ước của repo):

```text
test(eval): add follow-up cases for liturgy and medical multi-turn
fix(rag): log query rewrite outcome for each retrieval
fix(rag): keep previous topic in retrieval query when rewrite does not run
fix(medical): drop invented source label from emergency alert
```

| # | Việc làm cụ thể |
|---|---|
| 1 | **Test trước, sửa sau.** Thêm vào `eval/liturgy/multiturn.jsonl` đúng các lượt đã gây lỗi, theo định dạng hiện có của file (kiểm tra trước khi thêm). Lượt 2: "Nhà thờ đó có lễ buổi tối không? Tôi chỉ rảnh sau 18h", đáp án: Chúa nhật có 19:00, các giờ 17:30 và 16:00 không đủ điều kiện. Lượt 3: "Còn nếu tôi đi thứ Bảy thì sao?", đáp án: thứ Bảy chỉ có 05:30 và 17:30, không có lễ sau 18h. Tạo `eval/medical/multiturn.jsonl` với lượt 2 của ảnh y tế (đáp án tham chiếu phải đối chiếu lại với PDF, mục Cảm/Cúm, "Cần điều trị khi"). Với mỗi dòng ghi `question_type: "followup"` để báo cáo tách riêng. Chạy eval trước khi sửa để ghi nhận baseline: các lượt này phải đang thất bại. |
| 2 | Trong `answer_query` (`app/services/rag_engine.py`), mở rộng dòng log hiện có `Query rewrite for retrieval` thêm trường `status` với giá trị `disabled`, `unchanged`, `rewritten`, `timeout`, `error`, và thêm `has_history=True/False`. Thêm test: mock rewrite ở từng trạng thái, kiểm tra log đúng trạng thái. Chỉ thêm quan sát, không đổi hành vi. |
| 3 | Chạy lại đúng hai lượt lỗi với log từ commit 2 (xem bảng quyết định). Sau đó: khi có lịch sử nhưng rewrite không chạy hoặc lỗi (`disabled`, `timeout`, `error`), truy xuất bằng câu hỏi trước của người dùng cộng câu hiện tại. Câu trả lời vẫn sinh từ câu hỏi gốc. Khi không có lịch sử, hành vi không đổi. Test: không có lịch sử thì `retrieve_contexts` nhận đúng câu gốc; có lịch sử và rewrite lỗi thì nhận câu ghép; có lịch sử và rewrite thành công thì nhận câu đã viết lại. |
| 4 | Trong `config/domains/medical/profile.yaml`, bỏ khoá `source` của cảnh báo cấp cứu (dòng 28). Tìm mọi nơi đọc khoá này bằng `rg -n "emergency" app config` và sửa cùng lúc. Nếu cần nhãn, đặt "Cảnh báo an toàn của hệ thống" và không kèm mục "Nguồn tham khảo". Test: câu chứa từ khoá cấp cứu không có dòng "Nguồn tham khảo", trên cả ba kênh (HTTP, Telegram, Zalo) vì cùng đi qua một hàm. Kiểm tra cảnh báo chỉ được đặt bởi profile, không bởi LLM. |

**Bảng quyết định cho commit 3** (đọc log từ commit 2 khi chạy lại hai lượt lỗi):

| Quan sát trong log | Nguyên nhân | Việc làm |
|---|---|---|
| `status=disabled` | `QUERY_REWRITE_ENABLED=false` | Bật lại trong `.env` và chạy lại eval; commit 3 vẫn giữ làm lưới an toàn |
| `status=timeout` hoặc `error` | Rewrite quá 3 giây hoặc lỗi model | Tăng ngân sách thời gian hoặc đổi model nhẹ hơn; commit 3 xử lý khi lỗi |
| `status=rewritten` nhưng câu viết lại mất chủ đề | Prompt viết lại kém | Sửa prompt viết lại (cần giữ tên thực thể lượt trước); commit 3 không cần thiết, bỏ khỏi nhánh |
| `status=rewritten` và đúng chủ đề nhưng vẫn sai | Truy xuất hoặc ngưỡng | Không thuộc nhánh này; ghi vào `docs/DECISIONS.md` để điều tra riêng |

Nếu bảng cho kết quả "disabled" thì bước đầu tiên là bật lại rewrite, không sửa code. Đây là lý do commit 3 được viết lại theo log, không viết trước.

**Xong khi:**

- Hai lượt phụng vụ và hai lượt y tế trong eval từ thất bại (baseline) chuyển sang đạt, hoặc có ghi chú rõ lý do chưa đạt.
- Eval đơn lẻ (dev và test của cả hai miền) không giảm Hit@3 so với trước nhánh. Ghi số trước và sau vào `docs/EVALUATION.md`.
- Cảnh báo cấp cứu không còn chuỗi "Bộ Y tế" hay bất kỳ nguồn nào không được truy xuất từ tài liệu.
- `pytest` xanh; log có trường `status` khi chạy thử.

**Vị trí trong lộ trình:** nhánh này nên merge trước Pha 10d (chạy eval cuối) để số liệu và ảnh demo phản ánh hành vi đã sửa. Ảnh demo phải được chụp lại sau khi merge.

---

## Tiếp tục nhánh `fix/followup-retrieval`: commit 5–8 (đối tượng của câu trả lời)

**Trạng thái:** nhánh hotfix (commit 1–4) đã được sửa trên máy cá nhân và chưa push. Phần này mô tả commit 5–8 nối tiếp trên cùng nhánh, không mở nhánh mới. Chưa có code cho phần này.

**Chẩn đoán đã xác nhận từ kết quả thử:** lượt 2 ("Nhà thờ đó có lễ buổi tối không? Tôi chỉ rảnh sau 18h") bị hỏi lại vì lịch sử có ba tên nhà thờ ngang vai trò. Câu trả lời lượt 1 nêu Huyện Sỹ và Cầu Kho dù hai nhà thờ này không có lễ tiếng Anh, nên không phải đối tượng của câu hỏi. Đức Bà là đối tượng duy nhất thoả mãn ràng buộc "lễ tiếng Anh", nhưng lịch sử không lưu điều đó.

Hai thứ cần đối chiếu trong code trước khi làm (đã kiểm tra trên `main` 84b38ff, cần kiểm tra lại trên nhánh hotfix):
- `_format_history` (`app/services/rag_engine.py:531`) chỉ ghép văn bản `role: content`. Lịch sử là danh sách dict `{role, content}` qua `append_turn`/`load_history` (`app/services/chat_memory.py`). Muốn lưu thêm trường `focus` cho lượt trợ lý, phải xác nhận lớp lưu (Redis) serialize được trường thừa.
- `answer_schema` của profile (`app/domain/profile.py:90`, dùng bởi `schema_factory.py`) hiện là `{}` ở `liturgy`. Trước khi thêm trường, kiểm tra `schema_factory` có hỗ trợ kiểu cần dùng (dòng 25–43 báo lỗi với kiểu không hỗ trợ). Nếu không hỗ trợ `list`, dùng `string`.

**Nguyên tắc:**
- Không dùng đoán từ văn bản để suy ra đối tượng. LLM điền trường `focus` theo schema, và `AnswerBase` vẫn là lớp chuẩn.
- Trường `focus` là tên một thực thể duy nhất mà câu trả lời nói tới. Rỗng nếu câu trả lời không nhắm một thực thể cụ thể (ví dụ "có bao nhiêu nhà thờ ở quận 1").
- Chỉ thay đổi hành vi khi có lịch sử. Câu hỏi đơn lẻ không đổi.
- `focus` là trường của profile (`answer_schema`), nên lõi không chứa từ "nhà thờ". Đây là cách giữ tính trung lập đã đặt ra ở các pha trước.

**Commit:**

```text
test(eval): add expected referent for follow-up rows
feat(domain): add focus field to liturgy answer schema
feat(memory): store focus on assistant turns and use it for rewriting
fix(liturgy): name only churches that satisfy the question in answers
```

| # | Việc làm cụ thể |
|---|---|
| 5 | Thêm trường `expected_referent` cho các dòng `followup` trong `eval/liturgy/multiturn.jsonl` và `eval/medical/multiturn.jsonl`. Lượt 2 của phụng vụ: `Đức Bà Sài Gòn`. Lượt 3 (thứ Bảy): không có referent mới, kế thừa từ lượt 2. Trong `scripts/evaluate.py`, với dòng có `expected_referent`, đánh dấu "đúng đối tượng" nếu câu trả lời có tên đó và **không** có tên nhà thờ khác trong danh sách mục tiêu. Test: loader từ chối dòng `followup` thiếu `expected_referent`. |
| 6 | Thêm `focus: string` vào `answer_schema` của `config/domains/liturgy/profile.yaml`, kèm chỉ dẫn trong `prompts/system.md`: "Điền `focus` bằng tên nhà thờ mà câu trả lời nói tới; để trống nếu câu hỏi không nhắm một nhà thờ cụ thể." Test: schema sinh ra có `focus`; profile `medical` và `default` không đổi (không có trường này). |
| 7 | Trong `chat_memory_service.answer_with_memory`, lưu `focus` của câu trả lời vào lượt trợ lý trong lịch sử (trường tuỳ chọn, mặc định rỗng). Trong `rewrite_query`, nếu lượt trợ lý gần nhất có `focus` thì đưa tên đó vào prompt viết lại như một thông tin cố định: "Thực thể đang được nhắc tới: <focus>". Nếu không có `focus` và lịch sử có nhiều tên, giữ nguyên hành vi hỏi lại hiện tại. Test: lịch sử có `focus` thì câu viết lại chứa tên đó; lịch sử cũ (không có `focus`) vẫn hoạt động. |
| 8 | Trong prompt phụng vụ, thêm quy tắc: "Chỉ nêu nhà thờ thoả mãn điều kiện câu hỏi. Không liệt kê nhà thờ không khớp; nếu cần, nói chung: các nhà thờ khác trong kết quả không ghi nhận điều này." Nguồn trích dẫn đã bị giới hạn bởi `_verify_sources` (chỉ giữ nguồn LLM đã nêu và tồn tại trong `source_index`), nên không cần đổi mã truy xuất. Test: với lượt 1 mô phỏng, câu trả lời không chứa "Huyện Sỹ" hoặc "Cầu Kho". |

**Kiểm tra trước khi merge:**
- Lượt 1 phụng vụ: chỉ nêu Đức Bà, không nêu Huyện Sỹ và Cầu Kho trong câu trả lời lẫn nguồn.
- Lượt 2: trả lời đúng 19:00 Chúa nhật; không đưa giờ 17:30 hoặc 16:00 như lễ sau 18h.
- Lượt 3: thứ Bảy chỉ có 05:30 và 17:30; không bịa lễ sau 18h.
- Y tế: lượt "triệu chứng này" của mụn cóc vẫn trả lời đúng về độ tuổi (đã đạt trong ảnh thử).
- Eval đơn lẻ (dev và test) của cả hai miền không giảm Hit@3 so với trước nhánh; ghi số vào `docs/EVALUATION.md`.

**Việc ngoài nhánh này (ghi nhận, không sửa ở đây):**
- Lượt 1 phụng vụ vẫn hiện "Tôi chỉ truy xuất được một số kết quả liên quan" dù câu trả lời đủ. Đây là lỗi hiện oan của điều kiện `truncation_margin` (Pha 9c). Cần đo lại ngưỡng sau khi nhánh này merge.
- Telegram vẫn in `**` ở một số câu trả lời trước khi `strip_markdown_emphasis` được áp dụng đầy đủ. Kiểm tra lại đường gửi tin nhắn.

**Vị trí trong lộ trình:** commit 5–8 phải xong trước khi merge `fix/followup-retrieval` vào `main`, và nhánh này vẫn phải merge trước Pha 10d như đã ghi.

---

## Chốt nhánh `fix/followup-retrieval`: dọn dẹp, commit 9–12 và checklist trước khi merge

**Trạng thái (theo báo cáo của bạn, chưa kiểm chứng lại):** nhánh có 8 commit (`2fc1d16` → `da26889`), 489 unit test xanh, chuỗi 3 lượt Telegram đạt sau khi xoá `chat_turns` và `FLUSHALL`. Mục này bổ sung commit 9–12 và danh sách dọn dẹp. Các commit chưa push nên có thể gộp lại (squash) trước khi push; nhánh `main` vẫn giữ nguyên.

**Chẩn đoán lỗi tầng lưu trữ (từ báo cáo):** `app/db/chat_history_store.py` lưu toàn bộ lịch sử vào `chat_turns` (PostgreSQL) và tự nạp ngược vào Redis khi gặp cache miss, không giới hạn theo thời gian. Vì vậy sau khi `FLUSHALL`, lịch sử cũ (`history_count=10`) vẫn quay lại và đè lên câu hỏi mới. Đây là lỗi thiết kế, không phải lỗi của bước viết lại câu hỏi.

**Nguyên tắc tách hai tầng:**
- **Lưu trữ bền vững:** `chat_turns` trong PostgreSQL. Chỉ ghi thêm (append-only), không xoá, không đặt TTL. Mọi lượt đều có `created_at` (UTC) và `domain`.
- **Ngữ cảnh làm việc của AI:** chỉ gồm các lượt trong `CONTEXT_WINDOW_MINUTES` (mặc định 30) gần nhất và tối đa `CONTEXT_MAX_TURNS` lượt. Đây là thứ duy nhất được đưa vào `rewrite_query` và prompt trả lời. Nằm trong Redis, có TTL bằng cửa sổ.
- Chiều đọc: Redis trước; khi cache miss, truy vấn PostgreSQL với điều kiện `created_at >= now_utc - window` và `LIMIT`, không đọc toàn bộ lịch sử. Không bao giờ ghi ngược từ Redis vào PostgreSQL.
- Ngữ cảnh được khoá theo `(channel, chat_id, domain)` thay vì chỉ `user_id`. Chuyển miền bằng `/domain` bắt đầu ngữ cảnh mới, để tránh nhiễu giữa hai miền.

**Commit (nối tiếp sau commit 8):**

```text
feat(memory): keep chat_turns as full durable log and add context window
fix(memory): load only in-window turns on cache miss and never rehydrate stale history
test(memory): cover window boundary, flush recovery and domain isolation
chore(config): move rewrite timeout, model and context settings out of code
```

| # | Việc làm cụ thể |
|---|---|
| 9 | Trong `app/db/chat_history_store.py`: giữ `append_turn` ghi vào `chat_turns`, không thay đổi hàm xoá trong code thường (chỉ dùng trong script dev). Thêm hàm `load_context_window(channel, chat_id, domain, now)` truy vấn PostgreSQL với `created_at >= now - window ORDER BY created_at DESC LIMIT max_turns`, đảo lại theo thứ tự thời gian. Trong `app/services/chat_memory.py`, `load_history` đọc Redis; nếu miss thì gọi hàm trên và ghi kết quả vào Redis với TTL bằng cửa sổ. Thêm trường `created_at` vào mỗi lượt. Dùng `focus` và khoá phiên bản `chat_ctx:v4:` như commit 7; key cũ hết hạn theo TTL, không migrate. |
| 10 | Bỏ đường nạp ngược toàn bộ lịch sử khi cache miss (đường hiện tại). Khi đọc từ Redis, lọc thêm theo `created_at` để không dùng lượt đã quá hạn còn sót trong key. Ghi log một dòng `context: turns=%d window_min=%d source=%s` với `source` là `redis` hoặc `db` để chẩn đoán. Không ghi nội dung câu hỏi vào log. |
| 11 | Test: (a) lượt cách 29 phút vẫn được dùng làm ngữ cảnh; (b) lượt cách 31 phút không được dùng, dù còn trong `chat_turns`; (c) sau `FLUSHALL`, câu "Nhà thờ đó..." không kéo lịch sử cũ, bot hỏi lại nếu không còn ngữ cảnh; (d) cùng `chat_id` khác `domain` không chia sẻ ngữ cảnh; (e) cùng `user_id` khác kênh không lẫn; (f) `chat_turns` không bị xoá sau khi ngữ cảnh hết hạn (kiểm tra số dòng trước và sau); (g) số lượt nạp không vượt `CONTEXT_MAX_TURNS`. Dùng thời gian giả (`now` truyền vào) để không phải chờ thật. |
| 12 | Chuyển vào `Settings` (`app/core/config.py`) và `.env.example`: `QUERY_REWRITE_TIMEOUT_S` (mặc định 6.0), `QUERY_REWRITE_MODEL` (mặc định rỗng: dùng model được chọn hiện tại; ghi rõ trong README thay vì suy từ chuỗi `"lite"`), `CONTEXT_WINDOW_MINUTES=30`, `CONTEXT_MAX_TURNS=10`. Bỏ phép chọn model dựa trên chuỗi `"lite"` trong `rewrite_query`. Test: giá trị mặc định đúng và biến môi trường ghi đè được. |

**Quyết định cần bạn xác nhận trước khi làm commit 9:**
- Cửa sổ 30 phút tính từ lượt cuối hay từ lượt đầu của phiên? Đề xuất: tính từ lượt cuối (trò chuyện liên tục vẫn giữ ngữ cảnh; nghỉ đủ 30 phút thì phiên mới).
- Chuyển miền có reset ngữ cảnh không? Đề xuất: có, để tránh lẫn giữa hai miền.

## Dọn dẹp trước khi merge (checklist)

Làm trên nhánh trước khi push. Không xoá gì khỏi `main`.

**A. Lịch sử commit**
1. Gộp các commit debug (`timeout`, `log status`, `xoá nguồn giả`, `thử lại`) theo chủ đề, mỗi chủ đề một commit rõ nghĩa. Dùng message theo Conventional Commits. Chỉ làm khi nhánh chưa push.
2. Không để commit có message kiểu "fix again" hoặc "try". Kiểm tra bằng `git log --oneline origin/main..HEAD`.
3. Mỗi commit phải xanh: chạy `pytest -m "not integration"` tại từng commit quan trọng (`git rebase --exec` hoặc chạy tay).

**B. Mã nguồn**
4. Xoá mọi `print`, `logger.debug` tạm, cờ thử nghiệm và giá trị cứng (`6.0`, `"lite"`, tên model). Tìm bằng `rg -n "print\(|TODO|FIXME|XXX|lite|6\.0" app api`.
5. Khoá Redis `chat_ctx:v4` và các khoá cũ: kiểm tra không còn chỗ nào đọc khoá không có phiên bản.
6. Xác nhận `strip_markdown_emphasis` đã phủ mọi đường gửi Telegram và Zalo; `rg -n "\*\*" app/channels` để chắc không còn chỗ thêm `**` thủ công.
7. Xác nhận không có file tạm trong repo: `git status --short`, kiểm tra thư mục `scratch` hoặc file `.bak`.

**C. Cấu hình và tài liệu**
8. `.env.example` có đủ biến mới (10 `QUERY_REWRITE_*`, `CONTEXT_*`), chú thích đơn vị.
9. `docs/DECISIONS.md`: ghi quyết định tách lưu trữ bền vững với ngữ cảnh làm việc, lý do và giới hạn (30 phút là giá trị chọn tay, chưa tối ưu).
10. `docs/EVALUATION.md`: chạy lại `evaluate.py` cho cả hai miền (dev, test, multiturn), ghi số trước và sau nhánh, và thêm chỉ số "đúng đối tượng". Ghi rõ lần chạy này dùng quota nào và số lượt LLM đã dùng; `gemini-3.8-flash` đã chạm 20 lượt/ngày, nên cần chạy theo đợt hoặc dùng model khác khi đánh giá.
11. Ghi vào CHANGELOG (mục Fixed): sửa đường đứt ngữ cảnh, nguồn giả cấp cứu đã xoá, tách lưu trữ bền vững và ngữ cảnh 30 phút.

**D. Vận hành và dữ liệu**
12. Lệnh `TRUNCATE chat_turns` và `FLUSHALL` chỉ dùng trên môi trường dev. Ghi rõ trong README và `COMMANDS.md` (nếu còn), không đưa vào script triển khai. Chỉ dùng cho dev, không dùng để "dọn" dữ liệu thật.
13. Khi phát triển trên Windows, dừng mọi tiến trình `python` cục bộ trước khi test Docker (`Get-Process python`). Ghi vào `docs/DEV_SETUP.md` hoặc README mục "Phát triển".
14. Kiểm tra `docker compose up -d --build` tạo lại image sạch, `app` và `worker` dùng cùng phiên bản mã.

**E. Kiểm thử trước merge**
15. `pytest -m "not integration"` xanh (489 test đã báo cáo, cần chạy lại trên commit cuối).
16. Kịch bản thủ công trên Telegram: ba lượt như báo cáo; sau `FLUSHALL` và chờ quá 30 phút, hỏi "Nhà thờ đó có lễ mấy giờ?" phải hỏi lại, không trả lời theo lịch sử cũ.
17. Chụp lại ảnh demo sau khi merge (theo danh sách tên ảnh đã gợi ý), không dùng ảnh cũ đã có lịch sử hỏi lại.

**Xong khi:** `git log origin/main..HEAD` chỉ có commit có nghĩa rõ, `pytest` xanh tại commit cuối, checklist A–E đã đánh dấu, eval đã ghi số liệu và kịch bản 30 phút đạt. Sau đó mới merge vào `main` và tiếp tục Pha 10d.

**Ghi chú:** báo cáo nói nhánh có 489 unit test xanh và "sẵn sàng chạy evaluate". Mình chưa kiểm chứng số này trên repo; cần chạy lại trước khi ghi vào tài liệu.
