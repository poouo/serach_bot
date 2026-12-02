# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8080

LABEL org.opencontainers.image.title="TG Search Bot" \
      org.opencontainers.image.description="Self-hosted Telegram public channel search bot with PostgreSQL and web admin" \
      org.opencontainers.image.source="https://github.com/poouo/serach_bot" \
      org.opencontainers.image.version="1.7.31" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 tgsearch \
    && useradd -u 10001 -g tgsearch -m -s /usr/sbin/nologin tgsearch

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh \
    && mkdir -p /data \
    && chown -R tgsearch:tgsearch /data /app

USER tgsearch

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request,sys;port=os.environ.get('PORT','8080');sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+port+'/healthz',timeout=4).status==200 else 1)"]

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "app"]
