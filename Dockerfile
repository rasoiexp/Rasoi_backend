# Admin API. Build context: this folder.   docker build -t rasoi-admin .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UPLOAD_DIR=/srv/uploads
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# /srv/data = SQLite volume, /srv/uploads = local photo fallback volume (share both with the user-facing API)
RUN useradd -m appuser && mkdir -p /srv/uploads /srv/data && chown -R appuser /srv
USER appuser
EXPOSE 8001
# ONE worker on purpose: SQLite allows a single writer and the login rate limiter is per process
CMD ["fastapi", "run", "app/main.py", "--host", "0.0.0.0", "--port", "8001"]
