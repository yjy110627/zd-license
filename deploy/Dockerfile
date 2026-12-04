FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN pip install cryptography

COPY server-py/zd_server.py server-py/run.py ./

# 数据与静态兜底文件放 /data，必须挂持久化存储
ENV ZD_DB=/data/zd.db \
    ZD_PUBLIC=/data/public \
    ZD_PORT=8787 \
    ZD_HOST=0.0.0.0

RUN mkdir -p /data/public
VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8787/v1/ping',timeout=3)"

CMD ["python", "zd_server.py", "8787"]
