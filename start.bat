@echo off
rem Nocturne - character chat prototype
cd /d "%~dp0"
tasklist /fi "windowtitle eq Nocturne LLM :8238*" | find "cmd.exe" >nul || start "Nocturne LLM :8238" /min cmd /c "%~dp0start_llm.bat"
start "" http://127.0.0.1:8770/
".venv\Scripts\python.exe" -m uvicorn app.server:app --host 127.0.0.1 --port 8770
pause
