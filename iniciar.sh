#!/usr/bin/env bash
# Inicia el CRM en Linux/Mac. La primera vez instala lo necesario.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "Instalando por primera vez..."
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  .venv/bin/flask --app app crear-admin
  echo "ANOTE la clave del administrador que aparece arriba."
fi
exec .venv/bin/python app.py
