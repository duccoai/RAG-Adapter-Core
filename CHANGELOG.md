# Changelog

- Sửa lỗi đứt ngữ cảnh follow-up: tách riêng tầng lưu trữ bền vững (`chat_turns` trong PostgreSQL) khỏi ngữ cảnh làm việc (`chat_ctx:v4` trong Redis) kèm cửa sổ thời gian 30 phút (`CONTEXT_WINDOW_MINUTES`).
- Xóa bỏ nguồn giả / nguồn hardcode trong cảnh báo cấp cứu (Emergency guardrail).
- Tách lưu trữ bền vững lâu dài khỏi bộ nhớ ngữ cảnh ngắn hạn (30 phút, tối đa 10 lượt) để tránh kéo lịch sử quá hạn sau khi `FLUSHALL`.

## 2026-12-13 10:00 (+07:00)

- Đổi database mặc định sang `rag_db` và domain profile mặc định sang `default`.
- Nếu đang dùng volume PostgreSQL cũ, giữ cấu hình tương thích trong `.env` bằng
  `POSTGRES_DB=medical_db` và `DOMAIN_PROFILE=medical`; nếu không, nạp lại dữ liệu
  vào database/profile mới.
