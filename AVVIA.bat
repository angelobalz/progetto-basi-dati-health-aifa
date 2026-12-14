@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Creazione ambiente virtuale Python...
    python -m venv .venv
    echo Installazione dipendenze...
    ".venv\Scripts\pip.exe" install -r requirements.txt
)
echo Avvio Osservatorio Farmaci Innovativi su http://127.0.0.1:8050 ...
start "" "http://127.0.0.1:8050"
".venv\Scripts\python.exe" run_webapp.py
pause
