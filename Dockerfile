FROM python:3.15-slim

# Set by the release workflow from the release tag; "dev" for local builds.
ARG VERSION=dev
LABEL org.opencontainers.image.title="Redis Cluster Manager" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/bmmiller/rediscluster-ui"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SQLITE_PATH=/data/rcm.db \
    HOME=/srv \
    PUID=10001 \
    PGID=10001 \
    APP_VERSION=${VERSION}

WORKDIR /srv

# Pick up Debian security fixes released after the base image was built.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# Install dependencies, then remove the packaging tools: they are not needed at
# runtime, and removing them takes them (and their CVEs) out of the image.
RUN pip install --upgrade pip && pip install -r requirements.txt \
 && pip uninstall -y pip setuptools wheel \
 && rm -rf /usr/local/lib/python3.*/ensurepip/_bundled /root/.cache

RUN useradd --system --uid 10001 --home /srv rcm && mkdir -p /data && chown rcm /data
COPY app ./app
COPY demo ./demo
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# The entrypoint starts as root only to give the data folder to PUID:PGID, then runs the
# app as that user (setpriv, no capabilities, no-new-privs). Set PUID/PGID to the owner of a
# bind-mounted host folder. Running with --user / compose "user:" skips the root step.
VOLUME ["/data"]
# 8080: HTTP. 8443: HTTPS, served once a certificate is installed in the UI.
EXPOSE 8080 8443

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz').status==200 else 1)"

# One process: the live monitor keeps state in memory. app.serve runs the HTTP listener and
# starts/reloads the HTTPS listener when a certificate is installed, replaced or removed.
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["python", "-m", "app.serve"]
