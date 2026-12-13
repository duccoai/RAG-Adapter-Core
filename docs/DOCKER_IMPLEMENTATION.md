# Docker Implementation - Hướng dẫn đóng gói và triển khai

Tài liệu hướng dẫn đóng gói RAG Adapter Core thành Docker image và chạy cùng PostgreSQL/pgvector, Redis bằng Docker Compose. Nội dung được đối chiếu với cấu hình hiện tại trong `Dockerfile`, `docker-compose.yml`, `app/main.py`, `app/core/config.py` và `scripts/ingest_pdfs.py`.

> **Trạng thái hiện tại:** `docker-compose.yml` mới khai báo PostgreSQL/pgvector và Redis; chưa có service ứng dụng. `Dockerfile` chưa cung cấp cấu hình build image ứng dụng. Các bước bên dưới mô tả cấu hình cần triển khai, không có nghĩa các thành phần đó đã được áp dụng trong repository.

---

## 1. Mục tiêu

- Đóng gói FastAPI API và các dependency Python vào một image có thể build lặp lại.
- Khởi chạy API, PostgreSQL/pgvector và Redis bằng một cấu hình Compose.
- Giữ dữ liệu PostgreSQL và Redis trong named volume để không mất khi thay container.
- Cho phép nạp PDF vào pgvector mà không đưa tài liệu vào Docker image.
- Không đưa secret hoặc file `.env` vào image hay Git.

## 2. Thành phần và luồng khởi động

```text
Client / Webhook
       │
       ▼
API container (FastAPI + Uvicorn, port 8000)
       ├── db:5432     PostgreSQL 16 + pgvector
       └── redis:6379  Redis 7

data/raw_pdfs/*.pdf ──► lệnh ingestion chạy trong API image ──► db
```

Khi API khởi động, `app/main.py` gọi `init_vector_db()` và `init_redis()` trong lifespan. PostgreSQL được ứng dụng khởi tạo extension `vector`, bảng và index. Vì vậy, API phải kết nối được tới database trước khi phục vụ request.

Trong mạng Compose, `localhost` bên trong container là chính container đó, không phải máy host hay container dịch vụ khác. Cấu hình ứng dụng cần dùng:

| Biến | Giá trị trong Compose |
|---|---|
| `POSTGRES_SERVER` | `db` |
| `POSTGRES_PORT` | `5432` |
| `REDIS_URL` | `redis://redis:6379/0` |

## 3. Dockerfile ứng dụng

Đặt Dockerfile ở thư mục gốc repository. Một cấu hình runtime tối thiểu nên:

1. Dùng Python 3.10 trở lên; chọn và cố định một phiên bản Python cụ thể cho môi trường triển khai.
2. Đặt working directory, cài dependency từ `requirements.txt`, rồi copy mã nguồn cần thiết (`api/`, `app/`).
3. Chạy dưới user không phải root.
4. Khởi động bằng Uvicorn trên `0.0.0.0:8000`, ví dụ:

   ```text
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

Không bake `.env`, `.git`, môi trường ảo, cache hoặc PDF dữ liệu vào image. Có thể dùng `.dockerignore` ở repository root để loại các đường dẫn đó khỏi build context. Nếu dùng cache pip, chỉ cache trong lúc build; không cần mang cache sang runtime image.

`/health` hiện có trong `app/main.py` có thể dùng làm healthcheck HTTP cho container API. Healthcheck nên kiểm tra endpoint này trên `127.0.0.1:8000`; endpoint hiện phản ánh trạng thái HTTP của ứng dụng, không thay thế kiểm tra sâu chất lượng kết nối LLM hoặc webhook.

## 4. Docker Compose

Thêm service ứng dụng vào `docker-compose.yml` hiện có, giữ lại named volumes `pgdata` và `redisdata`. Cấu hình service cần đảm bảo:

- Build image từ Dockerfile ở thư mục gốc.
- Publish API ra host ở port `8000` (trên máy triển khai có reverse proxy, chỉ expose API qua proxy).
- Đọc secret từ `.env` cục bộ hoặc secret store của môi trường; không ghi giá trị thật vào YAML.
- Ghi đè `POSTGRES_SERVER=db` và `REDIS_URL=redis://redis:6379/0` trong môi trường container. Nếu `.env` chứa `localhost`, giá trị đó không phù hợp giữa các container.
- Chờ PostgreSQL và Redis healthy trước khi khởi tạo API. PostgreSQL hiện có healthcheck nhưng dùng cố định `postgres` và `medical_db`; nếu đổi `POSTGRES_USER` hoặc `POSTGRES_DB`, cần đồng bộ healthcheck. Redis hiện chưa có healthcheck; cần thêm healthcheck `redis-cli ping` trước khi dùng `condition: service_healthy`.
- Bảo đảm dữ liệu nạp vào nằm trong `data/raw_pdfs` của container khi chạy ingestion; mount thư mục này read-only nếu không cần ghi từ container.

Ví dụ cấu hình service ứng dụng (điều chỉnh, không thay thế các service database/cache hiện có):

```yaml
  app:
    build:
      context: .
    env_file:
      - .env
    environment:
      POSTGRES_SERVER: db
      POSTGRES_PORT: 5432
      REDIS_URL: redis://redis:6379/0
    ports:
      - "8000:8000"
    volumes:
      - ./data/raw_pdfs:/app/data/raw_pdfs:ro
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
    restart: unless-stopped
```

Để dependency `redis` đạt trạng thái healthy, thêm vào service Redis hiện tại:

```yaml
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 5
```

`GEMINI_API_KEY` và `POSTGRES_PASSWORD` là cấu hình bắt buộc. Cấu hình Zalo/Telegram chỉ cần khi bật các kênh tương ứng. Không publish port PostgreSQL hoặc Redis ra Internet; với máy phát triển có thể giữ port mapping hiện tại, còn production nên giới hạn truy cập trong network nội bộ hoặc bind vào loopback nếu cần truy cập từ host.

## 5. Cấu hình môi trường

Tạo `.env` từ `.env.example`, sau đó điền secret trong môi trường triển khai. Tối thiểu:

```dotenv
GEMINI_API_KEY=<Google AI Studio API key>
POSTGRES_USER=postgres
POSTGRES_PASSWORD=<strong-password>
POSTGRES_DB=medical_db
```

Compose có thể dùng `.env` để nội suy biến ở YAML và `env_file` để chuyển biến vào container. Dù dùng cách nào, phải bảo đảm các biến ứng dụng bắt buộc được truyền vào container và hai biến host nội bộ được đặt như bảng ở mục 2.

Trong môi trường production:

- Lưu secret trong secret manager hoặc cơ chế bảo mật của nền tảng triển khai.
- Không commit `.env`; cấp quyền file phù hợp và xoay secret nếu đã bị lộ.
- Đặt TLS ở reverse proxy hoặc load balancer trước API nếu endpoint được truy cập qua Internet.
- Cấu hình webhook Telegram/Zalo trỏ tới URL HTTPS công khai, không dùng địa chỉ nội bộ của Compose.

## 6. Build và khởi chạy

Các lệnh sau chạy trong thư mục gốc repository bằng PowerShell:

```powershell
docker compose build
docker compose up -d
docker compose ps
docker compose logs -f app
```

Sau khi service API healthy, kiểm tra endpoint:

```powershell
Invoke-RestMethod http://localhost:8000/health
```

Kết quả mong đợi là JSON có `status` bằng `healthy`, cùng tên và phiên bản project. Swagger UI nằm tại `http://localhost:8000/docs` nếu môi trường cho phép sử dụng tài liệu API.

Để dừng container nhưng vẫn giữ dữ liệu:

```powershell
docker compose down
```

Không thêm `-v` nếu muốn giữ named volumes. Xóa volume sẽ làm mất dữ liệu database/cache tương ứng; cần sao lưu trước khi thực hiện thao tác đó.

## 7. Nạp PDF vào pgvector

Đặt PDF vào `data/raw_pdfs/` trên host. Chạy ingestion bằng image ứng dụng để dùng cùng dependency và cấu hình kết nối:

```powershell
docker compose run --rm app python scripts/ingest_pdfs.py
```

Lệnh cần được chạy sau khi PostgreSQL đã healthy. Script đọc `data/raw_pdfs/*.pdf`, gọi Gemini để tạo embedding và ghi dữ liệu vào PostgreSQL; do đó cần `GEMINI_API_KEY`, cấu hình database đúng và PDF đã được mount vào đúng đường dẫn. Lỗi từng file được ghi vào báo cáo; tiến trình trả mã thoát khác 0 nếu có file thất bại.

PDF không cần được copy vào image. Named volume `pgdata` giữ lại vector sau khi lệnh ingestion container kết thúc hoặc API image được build lại.

## 8. Dữ liệu và sao lưu

| Dữ liệu | Lưu ở đâu | Lưu ý |
|---|---|---|
| Tài liệu vector và schema | Named volume `pgdata` | Sao lưu PostgreSQL định kỳ; volume không thay thế backup |
| Redis cache và memory | Named volume `redisdata` | Redis hiện bật AOF; đánh giá retention/backup theo nhu cầu triển khai |
| PDF nguồn | `data/raw_pdfs/` trên host | Quản lý và sao lưu riêng; mount read-only vào container |
| Secret | `.env` hoặc secret store | Không đưa vào image, Git hay log |

Thử nghiệm khôi phục backup định kỳ. Không dùng `docker compose down -v` như thao tác dọn dẹp thường ngày.

## 9. Checklist triển khai

- [ ] Dockerfile build image từ repository root và container chạy bằng user không phải root.
- [ ] `.dockerignore` loại secret, Git metadata, môi trường ảo, cache và dữ liệu không cần bake vào image.
- [ ] Compose có service API cùng PostgreSQL/pgvector và Redis.
- [ ] API dùng `db` và `redis` làm hostname; không dùng `localhost` cho dịch vụ Compose.
- [ ] PostgreSQL healthy trước khi API khởi tạo schema.
- [ ] `GEMINI_API_KEY` và `POSTGRES_PASSWORD` được cung cấp an toàn.
- [ ] `/health` trả trạng thái healthy sau khi khởi động.
- [ ] PDF được mount đúng đường dẫn trước khi chạy ingestion.
- [ ] PostgreSQL/Redis không bị mở công khai ngoài phạm vi cần thiết.
- [ ] Có quy trình backup và khôi phục PostgreSQL, và chính sách lưu giữ dữ liệu Redis phù hợp.

## 10. Chẩn đoán nhanh

| Hiện tượng | Hướng kiểm tra |
|---|---|
| API lỗi kết nối PostgreSQL | Kiểm tra `POSTGRES_SERVER=db`, mật khẩu/database, healthcheck và trạng thái `db` |
| API lỗi kết nối Redis | Kiểm tra `REDIS_URL=redis://redis:6379/0` và trạng thái service `redis` |
| API không khởi động | Xem `docker compose logs app`; xác nhận `GEMINI_API_KEY` và `POSTGRES_PASSWORD` đã được truyền vào container |
| Ingestion không thấy PDF | Kiểm tra PDF ở `data/raw_pdfs/` trên host và mount đúng `/app/data/raw_pdfs` |
| Mất dữ liệu sau khi dừng stack | Kiểm tra volume mapping; tránh `docker compose down -v` |
| Webhook không gọi được API | Dùng URL HTTPS công khai qua reverse proxy; không cấu hình URL container hoặc `localhost` ở nhà cung cấp webhook |
