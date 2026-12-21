# LMonitorServer Docker 部署指南

版本：2.1.0　冻结版本日期：2026-12-22 00:42:01 +0800

单容器直连 TLS（无 nginx、不调用 pip、不联网）：FastAPI 监听 443，内置自签证书生成、gzip、80→301、上报限流（单 IP 60 次/秒）。

## 0. 部署前必读

命令均在交付目录执行（`docker compose` 读同级 `.env`）。

1. 校验 `sha256sum -c lmonitorserver-2.1.0-docker-offline.tar.gz.sha256`
2. 443/80 空闲（`ss -lntp | grep -E ':(80|443)\b'`）并放行防火墙；`install.sh` 用 `sudo`
3. `--ip` 须探针可达（证书 SAN、探针命令与 `LMONITORSERVER_PUBLIC_BASE`）；换地址按 §6
4. 装后验证：`healthy`、`curl -sk https://<IP>/api/health` 200、`/` 与 `/overview` 可开、探针上报后在线
5. 随机密码只打印一次并写入 `.env` 的 `LMONITORSERVER_ADMIN_PASSWORD`；改密/忘记用 `docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'`6. 密钥轮换后须重跑安装命令，否则 401（离线另查 443 可达）
7. `./lmonitorserver/{data,logs,backup,ssl}`（或 `--state-dir`）勿删；升级前备份 `data/lmonitorserver.db`
8. 升级用 `install.sh --upgrade`；改 `.env` 后须 `docker compose up -d` 重建（`restart` 不刷新）
9. 自签告警正常，可导入 `ssl/lmonitorserver.crt`；`chmod 600 .env`、限制管理端口来源、定期改密；勿提交 `.env`

## 1. 交付物清单（`lmonitorserver-2.1.0-docker-offline/`）

```
install.sh  docker-compose.yml  .env.example  Dockerfile  .dockerignore  VERSION
docker/entrypoint.sh     # 建库、建管理员、证书 → 降权启动 Uvicorn
app/  probes/  packaging/  # 服务端+前端 / 探针 / requirements.txt、tools/gen_cert.py
wheels/                  # 各架构 41 文件/23 发行包（含一期可选依赖 56/38）
images/lmonitorserver-2.1.0-linux-{arm64,amd64}.tar.gz  # 各 83MB
images/sha256sums.txt
```

两份 tar 标签均 `lmonitorserver:2.1.0`；`install.sh` 按 `uname -m`（`x86_64→amd64`、`aarch64→arm64`）只加载匹配的一份，或 `install.sh --build` 源码构建。补 amd64 见 §11.2。

## 2. 环境要求

Linux amd64/arm64（OpenEuler 22.03/24.03 等）、Docker 20.10+ 含 compose v2、镜像约 250 MB、无需外网。

## 3. 安装（三步）

```bash
tar xzf lmonitorserver-2.1.0-docker-offline.tar.gz -C /root
cd /root/lmonitorserver-2.1.0-docker-offline
sudo bash install.sh --ip 192.168.10.20    # 自动 load 镜像并启动；随后访问 https://192.168.10.20
```

脚本自动：load 镜像 → 生成 `.env` → 建目录启动 → 等健康 → 首启建库、建管理员（密码打印一次）、生成证书；补看 `docker logs lmonitorserver | grep -A2 '已创建管理员'`。

## 4. 参数与配置

### 4.1 `install.sh` 参数

- `--ip <IP或域名>` 对外地址（证书 SAN + 探针命令），不填则探测出口 IPv4
- `--https-port <端口>` 默认 443；`--http-port <端口>` 默认 80（仅跳转）
- `--admin-user <用户名>` 默认 `admin`；`--admin-password <密码>` 不填随机生成并打印
- `--state-dir <目录>` 数据根目录，默认 `./lmonitorserver`
- `--migrate-db <lmonitorserver.db>` 迁入旧裸机库（存在则跳过，§7）
- `--image-tar <tar|tar.gz>` 指定离线镜像包，默认匹配本机架构
- `--build` 强制源码构建；`--upgrade` 沿用 `.env` 与数据重建；`-h`/`--help` 帮助

### 4.2 `docker-compose.yml`（服务名 / 容器名 `lmonitorserver`）

| 项 | 值 |
|---|---|
| 服务名 / 容器名 | `lmonitorserver`；`restart: unless-stopped`、`stop_grace_period: 20s` |
| 镜像 | `${LMONITORSERVER_IMAGE:-lmonitorserver:2.1.0}` |
| 端口 | `${LMONITORSERVER_HTTPS_PORT:-443}:443`、`${LMONITORSERVER_HTTP_PORT:-80}:80` |
| 卷 | `${LMONITORSERVER_STATE_DIR:-./lmonitorserver}/{data,logs,backup}`→`/opt/lmonitorserver/`；`ssl`→`/etc/lmonitorserver/ssl` |
| 健康检查 | 请求 `https://127.0.0.1/api/health`；`interval 30s`、`timeout 12s`、`retries 4`、`start_period 15s` |

### 4.3 `.env` 环境变量（`install.sh` 生成）

- `LMONITORSERVER_IMAGE=lmonitorserver:2.1.0`（镜像标签）
- `LMONITORSERVER_HTTPS_PORT=443`、`LMONITORSERVER_HTTP_PORT=80`（映射容器 443/80，后者仅 301）
- `LMONITORSERVER_PUBLIC_BASE=https://localhost`（探针命令服务端地址）
- `LMONITORSERVER_CERT_IP=`（证书 SAN，空则取 `PUBLIC_BASE`）
- `LMONITORSERVER_ADMIN_USER=admin`、`LMONITORSERVER_ADMIN_PASSWORD=`（空则随机生成并打印）
- `LMONITORSERVER_WINRM_TLS=validate`（自签须把 CA 配到服务端 `vendor/certifi/cacert.pem` 或 `REQUESTS_CA_BUNDLE`）
- `LMONITORSERVER_WINRM_HTTPS_ONLY=1`（禁 5985 明文回退）
- `LMONITORSERVER_TRUST_PROXY=1`、`LMONITORSERVER_TRUSTED_PROXIES=127.0.0.1/32,::1/128`（受信网段才采信 `X-Real-IP`）
- `LMONITORSERVER_STATE_DIR=./lmonitorserver`（宿主机数据根目录）

compose 另注入 `LMONITORSERVER_PUBLIC_HTTPS_PORT`、`LMONITORSERVER_SITE_MODE`。裸机包与本交付共用 `app/`、`probes/` 与数据库结构，数据可互迁。

## 5. 数据目录、备份与恢复

`./lmonitorserver/`：`data/`（`lmonitorserver.db` WAL、`secret.key`）、`logs/jobs.log`、`backup/`（`lmonitorserver-YYYYMMDD.db`，每日自动、留 7 份）、`ssl/`。
手工备份（`manual-*` 不被自动清理）；在线备份 `docker exec lmonitorserver python3 -c "from app.jobs import run_job; print(run_job('backup'))"`：

```bash
docker compose stop
cp lmonitorserver/data/lmonitorserver.db lmonitorserver/backup/manual-$(date +%Y%m%d%H%M).db
docker compose start
```

恢复：

```bash
docker compose stop
cp lmonitorserver/backup/lmonitorserver-20261212.db lmonitorserver/data/lmonitorserver.db
rm -f lmonitorserver/data/lmonitorserver.db-wal lmonitorserver/data/lmonitorserver.db-shm
docker compose start
```

## 6. 升级与更换地址

```bash
tar xzf lmonitorserver-新版本-docker-offline.tar.gz -C /root
cd /root/lmonitorserver-新版本-docker-offline
sudo bash install.sh --upgrade            # 沿用旧 .env；换地址加 --ip 新地址
```

升级自动 load 新镜像（同标签也强制重建），数据不动；已导入镜像可 `docker compose up -d --force-recreate`。回滚：数据按 §5，镜像用旧交付包重跑 `install.sh --upgrade`。换地址时旧证书不重签，先删再装：

```bash
rm -f lmonitorserver/ssl/lmonitorserver.crt lmonitorserver/ssl/lmonitorserver.key
sudo bash install.sh --ip 新地址 --upgrade
```

## 7. 从旧裸机迁移数据（旧库 `/opt/lmonitorserver`）

```bash
sudo systemctl stop lmonitorserver lmonitorserver-probe nginx   # 先停旧服务
sudo bash install.sh --ip 原地址 --migrate-db /opt/lmonitorserver/data/lmonitorserver.db
cp /opt/lmonitorserver/data/lmonitorserver.db ./lmonitorserver/data/lmonitorserver.db   # 已装容器时
cp /opt/lmonitorserver/data/secret.key ./lmonitorserver/data/secret.key 2>/dev/null || true
docker compose up -d --force-recreate
```

旧库结构兼容（启动幂等迁移），账号/服务器/密钥/历史数据全保留；带 WAL 先 `sqlite3 .../lmonitorserver.db ".backup /tmp/lmonitorserver-migrate.db"`。旧探针无需重装。

## 8. 卸载

```bash
docker compose down    # 数据保留；删数据：rm -rf ./lmonitorserver（不可恢复）
```

## 9. 常用运维命令

`docker compose ps`、`docker logs -f lmonitorserver`；改密见 §0 第 5 条。

## 10. 常见问题

| 现象 | 处理 |
|---|---|
| 未找到 docker / 守护进程未运行 | 装 Docker 20.10+ 与 compose v2，确认 `docker info` 或用 `sudo` |
| 443/80 被占用 | 停占用进程，或 `install.sh --https-port 8443 --http-port 8080 --upgrade` |
| 容器反复重启 / 健康检查失败 | `docker logs --tail 100 lmonitorserver`；常见为数据目录权限（root 启动、入口脚本 chown） |

多探针集中在 Docker 网桥后时，容器看到的来源为网桥网关，共用 60 次/秒限额，可改 `network_mode: host`（去掉 `ports`）。无外网时用 `images/` 离线 tar 或 `--image-tar`（§11.2）。容器固定监听 443/80；关 80 则 `.env` 注释 `LMONITORSERVER_HTTP_PORT` 后重建容器。

证书告警与 401 见 §0 第 6、9 条；CPU 型号/厂家为「—」多为旧探针。

## 11. 构建机出包（开发者）

本机出包 `bash docker/build-offline.sh`（构建 + 导出 tar + 组装 `dist/lmonitorserver-2.1.0-docker-offline/`）。

### 11.2 构建 amd64 镜像
上下文需含 `Dockerfile`、`app/`、`probes/`、`packaging/`、`docker/entrypoint.sh`、`wheels/x86_64/*.whl`；基础镜像 `python:3.11-slim-bookworm`（离线先 `docker save` 再 `docker load`）；Dockerfile 按 `ARG TARGETARCH` 选 wheels。

**方式 A（推荐）：x86_64 原生构建**

```bash
cd /path/to/lmonitorserver      # 仓库根或 lmonitorserver-2.1.0-docker-offline/
docker pull python:3.11-slim-bookworm
bash docker/build-offline.sh --platform linux/amd64      # 只补镜像加 --skip-package
```

**方式 B：arm64 构建机交叉构建（需 QEMU binfmt）**

```bash
docker run --privileged --rm tonistiigi/binfmt --install amd64   # 注册 amd64 模拟
ls /proc/sys/fs/binfmt_misc | grep -i qemu                       # 应出现 qemu-x86_64
docker pull --platform linux/amd64 python:3.11-slim-bookworm     # 必须带 --platform
bash docker/build-offline.sh --platform linux/amd64
```

产物：`dist/docker/images/lmonitorserver-2.1.0-linux-amd64.tar.gz`。目标机：`sha256sum -c images/sha256sums.txt`、`install.sh --ip <IP>`、`docker inspect --format '{{.Architecture}}' lmonitorserver:2.1.0` 应为 `amd64`。

#### 11.2.1 双架构构建记录与结论（aarch64 euler-pc 实测）

openEuler 24.03 aarch64、Docker 28.5.2、buildx 0.39.1、`storage-driver=vfs`，加速 `docker.m.daocloud.io` / `docker.1ms.run`。

```bash
docker run --privileged --rm docker.m.daocloud.io/tonistiigi/binfmt --install amd64
docker pull --platform linux/amd64 python:3.11-slim-bookworm
bash docker/build-offline.sh --platform linux/arm64     # 先 arm64 原生
bash docker/build-offline.sh --platform linux/amd64     # 再 amd64 交叉
bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build   # 复用两份 tar 组装交付包
```

- 两架构共用 tag：须串行构建并分别导出 tar；构建后本机 tag 指向最后架构，验证完用对应 tar 重新 `docker load`。
- 校验须加 `--entrypoint python3`（否则 ENTRYPOINT 启动服务阻塞终端）：`docker image inspect --format '{{.Architecture}} / {{.Os}}' lmonitorserver:2.1.0` 期望 `amd64 / linux`；`docker run --rm --platform linux/amd64 --entrypoint python3 lmonitorserver:2.1.0 -c "import platform, fastapi; print(platform.machine(), fastapi.__version__)"` 实测 `x86_64 0.167.0`；冒烟用 18443/18080 起服务（QEMU 下 30–90 秒就绪），`/api/health` 返回 `{"ok":true,...}`，校验 `shasum -a 256 -c` 同名 `.sha256`。

#### 11.2.2 常见问题（amd64 构建/运行）

| 现象 | 处理 |
|---|---|
| `exec format error`（arm64 构建机未注册 binfmt 或重启失效） | 重跑 `docker run --privileged --rm docker.m.daocloud.io/tonistiigi/binfmt --install amd64`，确认 `/proc/sys/fs/binfmt_misc/qemu-x86_64` |
| 镜像 `Architecture` 为 `arm64`（未指定 `--platform`） | `docker pull --platform linux/amd64 python:3.11-slim-bookworm` + `build-offline.sh --platform linux/amd64` |
| `docker buildx` 不存在 / 拉基础镜像超时 | 回退 `DOCKER_BUILDKIT=1 docker build` 或装 `docker-buildx-plugin`；Hub 不可达时在 `/etc/docker/daemon.json` 配 `registry-mirrors`（如 `https://docker.m.daocloud.io`）或导入离线 tar |
| 新目录跑全新 `install.sh` 后原安装被重建 | 升级用同目录 `install.sh --upgrade`；同机验证先 `docker compose -f <生产目录>/docker-compose.yml down` 并备份 `.env` |