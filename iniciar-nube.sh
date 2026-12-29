#!/bin/sh
# Arranque de la versión de prueba en la nube (Render): prepara el admin y los datos ficticios
# la primera vez y luego inicia el CRM.
set -e
flask --app app actualizar-db   # columnas nuevas en la base existente (no borra datos)
flask --app app preparar-nube
export CRM_EXPOSICION=1         # dos cooperativas ficticias y la consola, para exponer el producto
exec python app.py
