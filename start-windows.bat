@echo off
cd /d "%~dp0"
if not exist .env (copy .env.example .env >nul & echo Fill .env first. & notepad .env & exit /b 1)
if not exist .venv\Scripts\python.exe py -3 -m venv .venv
if errorlevel 1 exit /b 1
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
.venv\Scripts\python.exe bot.py
pause
