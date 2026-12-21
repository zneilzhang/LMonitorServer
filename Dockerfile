# syntax=docker/dockerfile:1
#
# LMonitorServer 单容器镜像：FastAPI 应用直接监听 HTTPS 443（复用 direct 模式：
# 自签证书、gzip、80→443 跳转、应用层限流全部由容器内应用承担，无 nginx 依赖）。
#
# 构建（默认本机架构）：
#   docker build -t lmonitorserver:2.0.0 .
# 指定架构（需 buildx / QEMU 或原生架构构建机）：
#   docker buildx build --platform linux/amd64 -t lmonitorserver:2.0.0 --load .
#
# 依赖不调用 pip、不联网：直接把 wheels/<arch> 解包到 /opt/lmonitorserver/vendor，
# 与离线安装包 packaging/install.sh 的做法保持一致。

FROM python:3.11-slim-bookworm

ARG TARGETARCH

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/opt/lmonitorserver/vendor \
    LMONITORSERVER_DB=/opt/lmonitorserver/data/lmonitorserver.db \
    LMONITORSERVER_PROBES=/opt/lmonitorserver/probes \
    LMONITORSERVER_BACKUP_DIR=/opt/lmonitorserver/backup \
    LMONITORSERVER_JOBS_LOG=/opt/lmonitorserver/logs/jobs.log \
    LMONITORSERVER_HTTP_REDIRECT_PORT=80

WORKDIR /opt/lmonitorserver

# 1) 离线依赖：解包内置 wheel 到 vendor（不调用 pip、不访问网络）
COPY wheels /tmp/wheels
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
      amd64|x86_64)  A=x86_64 ;; \
      arm64|aarch64) A=aarch64 ;; \
      *) echo "不支持的 CPU 架构: ${TARGETARCH:-unknown}（仅提供 amd64/arm64）" >&2; exit 1 ;; \
    esac; \
    mkdir -p /opt/lmonitorserver/vendor; \
    for w in /tmp/wheels/$A/*.whl; do python3 -m zipfile -e "$w" /opt/lmonitorserver/vendor; done; \
    PYTHONPATH=/opt/lmonitorserver/vendor python3 -c "import fastapi, uvicorn, cryptography"; \
    chmod -R a+rX /opt/lmonitorserver/vendor; \
    rm -rf /tmp/wheels

# 2) 应用代码、探针、证书生成工具、容器入口
COPY app /opt/lmonitorserver/app
COPY probes /opt/lmonitorserver/probes
COPY packaging/tools /opt/lmonitorserver/tools
COPY docker/entrypoint.sh /opt/lmonitorserver/entrypoint.sh

# 3) 运行用户与可写目录（入口脚本以 root 修正挂载目录属主后降权到 lmonitorserver）
RUN set -eux; \
    chmod 755 /opt/lmonitorserver/entrypoint.sh; \
    command -v useradd >/dev/null 2>&1; \
    command -v setpriv >/dev/null 2>&1; \
    if ! id -u lmonitorserver >/dev/null 2>&1; then \
      useradd -r -u 10001 -U -s /usr/sbin/nologin -d /opt/lmonitorserver lmonitorserver; \
    fi; \
    mkdir -p /opt/lmonitorserver/data /opt/lmonitorserver/logs /opt/lmonitorserver/backup /etc/lmonitorserver/ssl; \
    chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/data /opt/lmonitorserver/logs /opt/lmonitorserver/backup /etc/lmonitorserver/ssl; \
    find /opt/lmonitorserver/app /opt/lmonitorserver/probes -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

EXPOSE 443 80

VOLUME ["/opt/lmonitorserver/data", "/opt/lmonitorserver/logs", "/opt/lmonitorserver/backup", "/etc/lmonitorserver/ssl"]

STOPSIGNAL SIGTERM

ENTRYPOINT ["/opt/lmonitorserver/entrypoint.sh"]
