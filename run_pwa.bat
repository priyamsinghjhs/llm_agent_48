@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" app.py --host 127.0.0.1 --port 8080
) else (
    python app.py --host 127.0.0.1 --port 8080
)
