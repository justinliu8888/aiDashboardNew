# 新版后台镜像：python:3.11-slim + uvicorn 单进程，前端由 FastAPI 同源静态挂载。
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENT_IMPL=real \
    REPORT_SESSION_DB_PATH=/data/report_agent.db \
    REPORT_RENDER_ARTIFACT_DIR=/data/render \
    REPORT_LOG_DIR=/data/logs

WORKDIR /app/backend

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# main.py 以 main.py→app→backend→/app 三级向上定位 frontend，保持同构布局。
COPY backend/app ./app
COPY frontend /app/frontend

RUN mkdir -p /data

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
