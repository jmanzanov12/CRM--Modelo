#!/bin/sh
# Arranque de la versión de prueba en la nube (Render): prepara el admin y los datos ficticios
# la primera vez y luego inicia el CRM.
set -e
flask --app app actualizar-db   # columnas nuevas en la base existente (no borra datos)
flask --app app preparar-nube
exec python app.py
