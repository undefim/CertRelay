# Includes the 2026-10-21 Node.js security fixes (Brotli, TLS, DNS).
FROM node:22.23.4-alpine AS frontend
WORKDIR /src/web/frontend
COPY web/frontend/package*.json ./
COPY web/frontend/.npmrc ./
COPY web/frontend/scripts ./scripts
RUN npm ci
COPY web/frontend ./
RUN npm run build

FROM python:3.12-slim AS backend
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SSL_SYNC_DATA_DIR=/var/lib/ssl-cert-sync \
    SSL_SYNC_LOG_DIR=/var/log/ssl-cert-sync \
    SSL_SYNC_RUNTIME_CONFIG_DIR=/etc/ssl-cert-sync \
    SSL_SYNC_RUNTIME_TMP_DIR=/tmp/ssl-sync-runtime \
    SSL_SYNC_DEFAULT_ACME_HOME=/var/lib/ssl-sync-acme \
    HOME=/var/lib/ssl-cert-sync \
    SSL_SYNC_FRONTEND_DIST=/app/frontend-dist

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends bash curl git openssl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 ssl-sync \
    && useradd --uid 10001 --gid 10001 --home-dir /var/lib/ssl-cert-sync --no-create-home --shell /usr/sbin/nologin ssl-sync \
    && install -d -o ssl-sync -g ssl-sync -m 750 /var/lib/ssl-cert-sync /var/log/ssl-cert-sync /etc/ssl-cert-sync /var/lib/ssl-sync-acme
COPY web/backend/requirements.txt web/backend/constraints.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt
RUN git clone --depth=1 --branch 3.1.7 https://github.com/acmesh-official/acme.sh.git /opt/acme.sh \
    && test "$(git -C /opt/acme.sh rev-parse HEAD)" = 5567d7fe7298fd37aca53194885ba444c6678669 \
    && rm -rf /opt/acme.sh/.git \
    && chmod 755 /opt/acme.sh/acme.sh

COPY web/backend/app /app/app
COPY cert-master-sync.sh /usr/local/bin/cert-master-sync.sh
RUN chmod 755 /usr/local/bin/cert-master-sync.sh
COPY cert-node-agent.sh cert-node-pull.sh cert-puller.service cert-puller.timer /opt/ssl-sync-node/
RUN chmod 644 /opt/ssl-sync-node/cert-node-agent.sh /opt/ssl-sync-node/cert-node-pull.sh
COPY --from=frontend /src/web/frontend/dist /app/frontend-dist

USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--log-level", "info", "--access-log"]
