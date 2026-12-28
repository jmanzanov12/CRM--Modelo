# Imagen para publicar el CRM en un servidor o en la nube.
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client tesseract-ocr tesseract-ocr-spa && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PORT=8000
EXPOSE 8000
# Los datos (base SQLite y documentos) quedan en /app/instance: móntelo como volumen.
VOLUME ["/app/instance"]
CMD ["python", "app.py"]
