FROM python:3.12-slim

LABEL org.opencontainers.image.title="Redis Cluster Manager" \
      org.opencontainers.image.version="2026.12.1" \
      org.opencontainers.image.source="https://github.com/bmmiller/rediscluster-ui"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SQLITE_PATH=/data/rcm.db

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --system --uid 10001 --home /srv rcm && mkdir -p /data && chown rcm /data
COPY app ./app
COPY demo ./demo

USER rcm
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz').status==200 else 1)"

# Single worker: the live monitor keeps state in-process.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
