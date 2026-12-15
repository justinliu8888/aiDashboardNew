# Node 与 Python 使用相同 Debian 版本；Chrome 是服务端试做渲染的运行依赖。
FROM node:22-bookworm-slim AS render-runtime
RUN npm install --prefix /opt/report-render --omit=dev --no-audit --no-fund playwright@1.66.0

FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENT_IMPL=real \
    AI_REQUIRE_ACCESS_TOKEN=1 \
    NODE_PATH=/opt/report-render/node_modules \
    REPORT_RENDER_BASE_URL=http://127.0.0.1:8000 \
    REPORT_RENDER_MAX_CONCURRENCY=1 \
    REPORT_SESSION_DB_PATH=/data/report_agent.db \
    REPORT_RENDER_ARTIFACT_DIR=/data/render \
    REPORT_LOG_DIR=/data/logs

WORKDIR /app/backend

COPY --from=render-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=render-runtime /opt/report-render /opt/report-render
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 libatomic1 \
    && node /opt/report-render/node_modules/playwright/cli.js install --with-deps chrome \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# main.py 以 main.py→app→backend→/app 三级向上定位 frontend，保持同构布局。
COPY backend/app ./app
COPY backend/tests/test_deployment.py ./tests/test_deployment.py
COPY frontend /app/frontend

RUN mkdir -p /data

EXPOSE 8000

CMD ["uvicorn", "app.deployment:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
