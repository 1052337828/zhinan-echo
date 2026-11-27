# ===== 知南·Echo 多阶段构建（build context 必须是项目根目录）=====
# docker build -f backend/Dockerfile -t zhinan-echo .
# 镜像里的 Python 版本与开发、评测、持续集成用的是同一个（3.13）。

# ---- 阶段 1：前端构建（pdfjs-dist 要求 Node 22.13 以上）----
FROM node:22-alpine AS frontend
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install --registry=https://registry.npmmirror.com || npm install
COPY frontend/ .
RUN npm run build

# ---- 阶段 2：后端运行镜像 ----
FROM python:3.13-slim
WORKDIR /app

# 截止时间、提醒档位都按本地时间计算，所以时区必须是确定的
ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 tzdata libreoffice-impress fonts-noto-cjk fonts-crosextra-carlito fonts-crosextra-caladea \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY backend/run.py .
COPY --from=frontend /web/dist ./frontend/dist

# 不用 root 跑服务：解析用户上传的文档（PDF / Office）的进程权限越小越好
RUN useradd --create-home --uid 10001 echo \
    && mkdir -p /app/data && chown -R echo:echo /app
USER echo

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')" || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
