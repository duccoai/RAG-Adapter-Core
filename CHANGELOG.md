# Changelog

## 2026-12-13 10:00 (+07:00)

- Đổi database mặc định sang `rag_db` và domain profile mặc định sang `default`.
- Nếu đang dùng volume PostgreSQL cũ, giữ cấu hình tương thích trong `.env` bằng
  `POSTGRES_DB=medical_db` và `DOMAIN_PROFILE=medical`; nếu không, nạp lại dữ liệu
  vào database/profile mới.
