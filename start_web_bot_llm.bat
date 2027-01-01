@echo off
rem Start only the Nocturne web server (:8770), using the Seija bot's LLM (:8237).
rem Use this when VRAM is busy (e.g. nightly video generation) and the dedicated :8238 model cannot load.
cd /d "%~dp0"
set NOCTURNE_LLM_BASE=http://127.0.0.1:8237/v1
".venv\Scripts\python.exe" -m uvicorn app.server:app --host 127.0.0.1 --port 8770 >> "%~dp0web.log" 2>&1
