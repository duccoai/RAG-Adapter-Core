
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