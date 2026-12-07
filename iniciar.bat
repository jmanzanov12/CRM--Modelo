@echo off
REM Inicia el CRM en Windows. La primera vez instala lo necesario.
cd /d %~dp0
if not exist .venv (
  echo Instalando por primera vez...
  python -m venv .venv
  .venv\Scripts\pip install -r requirements.txt
  .venv\Scripts\flask --app app crear-admin
  echo.
  echo ANOTE la clave del administrador que aparece arriba.
  pause
)
.venv\Scripts\python app.py
