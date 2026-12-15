FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY nora ./nora
RUN useradd --system --uid 10001 nora && mkdir -p /data && chown -R nora:nora /app /data
USER nora
EXPOSE 8000
CMD ["sh", "-c", "uvicorn nora.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
