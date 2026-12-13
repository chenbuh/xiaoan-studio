# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM node:22-alpine AS builder
WORKDIR /build
COPY skills/xiaoan-image skills/xiaoan-image
RUN cd skills/xiaoan-image/web && npm ci && npm run build

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends nginx ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir argon2-cffi cryptography pillow boto3
WORKDIR /app
COPY --from=builder /build/skills/xiaoan-image /app/skills/xiaoan-image
COPY deploy/docker-start.sh /app/deploy/docker-start.sh
COPY deploy/docker-entrypoint-presets.sh /app/deploy/docker-entrypoint-nginx.sh
RUN chmod +x /app/deploy/docker-start.sh /app/deploy/docker-entrypoint-nginx.sh \
    && mkdir -p /app/data
VOLUME ["/app/data"]
EXPOSE 80
CMD ["/app/deploy/docker-start.sh"]
