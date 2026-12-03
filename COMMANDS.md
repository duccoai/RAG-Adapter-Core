
# Medical RAG Zalo - Commands

## Activate virtual environment (CMD)
venv\Scripts\activate.bat

## Activate virtual environment (PowerShell)
.\.venv\Scripts\Activate.ps1


## Deactivate virtual environment
deactivate

## Check Python version
python --version

## Install dependencies
pip install -r requirements.txt

## Update requirements
pip freeze > requirements.txt

## Run project
uvicorn app.main:app --host 0.0.0.0 --port 8000


## Startup for Docker Desktop
docker compose up -d
docker compose up -d --build

## mở đường hầm HTTPS công khai
cloudflared tunnel --url http://localhost:8000

## đăng kí link HTTPS mới
python scripts/set_telegram_webhook.py https://recreational-words-enclosure-safe.trycloudflare.com/api/v1/telegram/webhook

## chữa cháy!! Chuyển sang dùng Pinggy (nhận link miễn phí)
ssh -p 443 -R0:localhost:8000 a.pinggy.io
## copy link trên và dán lên trình duyệt
https://api.telegram.org/bot<TOKEN_BOT>/setWebhook?url=<LINK>/api/v1/telegram/webhook&secret_token=<MA_SECRET_TRONG_ENV>


