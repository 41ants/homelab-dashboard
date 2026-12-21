FROM python:3.12-alpine

# Filled in by the GitHub build (see .github/workflows/build.yml)
ARG VERSION=dev
ARG REPO=

LABEL org.opencontainers.image.title="homelab-dashboard" \
      org.opencontainers.image.description="Homelab start page with live status, setup screen and phone alerts" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/${REPO}"

ENV APP_VERSION=${VERSION} \
    APP_REPO=${REPO} \
    DATA=/data \
    SITE=/app/site \
    PORT=8088 \
    PYTHONUNBUFFERED=1

# tzdata: local times in logs and the CSV export (TZ=America/New_York etc.)
RUN apk add --no-cache tzdata

WORKDIR /app
COPY monitor.py /app/monitor.py
COPY site/ /app/site/

# Your setup (config.json) and the latest results (status.json) live here.
VOLUME /data
EXPOSE 8088

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD wget -q -O /dev/null "http://127.0.0.1:${PORT}/api/version" || exit 1

CMD ["python", "/app/monitor.py"]
