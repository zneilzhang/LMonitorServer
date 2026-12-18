# LMonitorServer Docker 部署指南

版本：0.0.9　冻结版本日期：2026-12-17 22:36:16 +0800　适用对象：目标机（OpenEuler / 其他 Linux，amd64 / arm64）与构建机

> 交付形态：**单容器直连 TLS**。容器内运行 FastAPI，直接监听 HTTPS 443，并内置：
> 自签证书自动生成、gzip、HTTP 80 → 301 跳转、应用层上报限流（单 IP 60 次/秒）。
> 不依赖 nginx，不调用 pip，不访问外网（依赖已随镜像内置）。

---

## 0. 运行命令与必须操作说明（部署前必读）

### 0.1 必须操作说明

1. **校验交付包**：解压前核对校验和：`sha256sum -c lmonitorserver-0.0.9-docker-offline.tar.gz.sha256`。
2. **确认环境与端口**：Docker 20.10+ 且 `docker compose version` 可用；宿主机 443/80 空闲（`ss -lntp | grep -E ':(80|443)\b'`）；若启用防火墙需放行 443（及 80）；执行 `install.sh` 需 `sudo`。
3. **`--ip` 必须是探针可达地址**（对外 IP 或域名）：它决定证书 SAN、探针安装命令与 `LMONITORSERVER_PUBLIC_BASE`。更换地址/端口需按 §6 重新安装并重签证书。
4. **安装后必须验证**：`docker inspect --format '{{.State.Health.Status}}' lmonitorserver` 返回 `healthy`；`curl -sk https://<IP>/api/health` 返回 200；浏览器可打开 `https://<IP>/` 与 `https://<IP>/overview`；登录后新增一台服务器、按安装命令部署探针并确认看板在线。
5. **管理员密码**：首次安装随机密码只打印一次并写入 `.env` 的 `LMONITORSERVER_ADMIN_PASSWORD`，请立即记录并妥善保管；请勿提交 `.env` 到仓库。忘记/需修改时用 CLI：`docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'`；确认可用后可删除 `.env` 中该行。
6. **探针命令与密钥轮换**：新增服务器后从「服务器管理」复制安装命令到目标机以 root 执行；**轮换密钥后必须在目标机重新执行新命令**，否则旧探针上报 401。离线还可能是目标机无法访问 `LMONITORSERVER_PUBLIC_BASE` 的 443 端口。
7. **数据目录持久化与备份**：容器数据位于 `./lmonitorserver/{data,logs,backup,ssl}`（或 `--state-dir` 指定目录），**不要删除**；升级、迁移、重装前先备份 `lmonitorserver/data/lmonitorserver.db`（或触发在线备份）；恢复时先 `down`，替换 `data/lmonitorserver.db` 并清理 `-wal`/`-shm` 再 `up -d`（见 §5）。
8. **升级用 `--upgrade`**：用新交付包执行 `sudo bash install.sh --upgrade`（保留数据、账号与证书）；修改 `.env` 后必须执行 `docker compose up -d` 重新创建容器使环境变量生效（仅 `restart` 不会刷新 `.env`）。
9. **安全与证书**：默认自签证书浏览器首次告警属正常（「高级 → 继续访问」），可将 `lmonitorserver/ssl/lmonitorserver.crt` 导入信任；限制管理端口访问范围，`.env` 建议 `chmod 600`，定期更换管理员密码。

### 0.2 运行命令速查

```bash
# 首次安装（加载对应架构离线镜像 → 建容器 → 等待健康检查）
cd /root/lmonitorserver-0.0.9-docker-offline
sudo bash install.sh --ip <目标机对外IP>

# 启动 / 停止 / 重启 / 状态（在交付目录内执行，docker compose 自动读取 .env）
docker compose up -d
docker compose down
docker compose restart
docker compose ps

# 升级（保留数据）/ 更换映射端口
sudo bash install.sh --upgrade
sudo bash install.sh --https-port 8443 --http-port 8080 --upgrade

# 健康检查与日志
docker inspect --format '{{.State.Health.Status}}' lmonitorserver
curl -sk https://127.0.0.1/api/health
docker logs -f lmonitorserver
docker logs lmonitorserver --tail 100

# 进入容器 / 重置管理员密码 / 重建数据库
docker exec -it lmonitorserver sh
docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'
docker exec lmonitorserver python3 -m app.cli init-db

# 手动触发在线备份（产物在数据目录 backup/ 下）
docker exec lmonitorserver python3 -c "from app.jobs import run_job; print(run_job('backup'))"

# 卸载容器（数据目录 ./lmonitorserver 保留，按需自行处理）
docker compose down
```

---

## 1. 交付物清单

离线交付目录（如 `lmonitorserver-0.0.9-docker-offline/`）：

```
lmonitorserver-0.0.9-docker-offline/
├── install.sh              # 宿主机一键安装 / 升级脚本
├── README.md               # 本文件
├── docker-compose.yml      # 单容器编排（443/80 映射 + 数据目录挂载 + 健康检查）
├── Dockerfile              # 镜像构建文件（源码构建时使用）
├── .dockerignore
├── .env.example            # 配置示例（install.sh 会自动生成 .env）
├── VERSION
├── docker/entrypoint.sh    # 容器入口：初始化库/管理员/证书 → 降权启动 Uvicorn
├── app/                    # 服务端代码与前端静态资源
├── probes/                 # Linux / macOS / Windows 探针与安装脚本
├── packaging/
│   ├── requirements.txt
│   └── tools/gen_cert.py
├── wheels/                 # 离线依赖 wheel（x86_64 / aarch64 各 23 个）
└── images/
    ├── lmonitorserver-0.0.9-linux-arm64.tar.gz   # arm64 离线镜像（aarch64 构建机原生构建）
    ├── lmonitorserver-0.0.9-linux-amd64.tar.gz   # amd64 离线镜像（经 QEMU binfmt 交叉构建）
    └── sha256sums.txt
```

> **架构说明**：当前交付的 `lmonitorserver-0.0.9-docker-offline.tar.gz` 内置 **arm64 与 amd64 双架构**离线镜像（arm64 在 euler-pc 原生构建；amd64 在 euler-pc 经 QEMU binfmt 交叉构建，见 [第 11.2 节](#112-构建-amd64-镜像) 与 `docs/acceptance.md` §15.5）。`install.sh` 会按 `uname -m`（`x86_64→amd64`、`aarch64→arm64`）自动选择对应镜像，两种架构的 tar 共存于同一 `images/` 目录，无需修改其他文件。**本交付包含的镜像**：`images/lmonitorserver-0.0.9-linux-arm64.tar.gz`（83MB）、`images/lmonitorserver-0.0.9-linux-amd64.tar.gz`（83MB）；两个 tar 镜像标签均为 `lmonitorserver:0.0.9`，目标机只加载与自身架构匹配的那一份。如需重新构建或单独补出 amd64 镜像，按 [第 11.2 节](#112-构建-amd64-镜像) 操作。

获取镜像的两种方式：

| 方式 | 适用场景 | 做法 |
|---|---|---|
| 离线镜像 tar（推荐） | 目标机无外网 / 无基础镜像 | `install.sh` 自动 `docker load -i images/lmonitorserver-0.0.9-linux-<arch>.tar.gz` |
| 源码构建 | 有 Docker 且能拉基础镜像或已缓存 | `build-offline.sh` 预构建，或 `install.sh --build` / `docker compose up -d --build` |

---

## 2. 环境要求

| 项 | 要求 |
|---|---|
| 操作系统 | Linux（OpenEuler 22.03/24.03 等），amd64 或 arm64 |
| Docker | Docker 20.10+，含 `docker compose` v2 插件 |
| 端口 | 宿主机 443（必需）、80（跳转，可改成其他端口） |
| 磁盘 | 镜像约 250 MB；数据目录按采样量另计（200 台 × 5s 约 40 行/秒） |
| 权限 | 执行 `install.sh` 建议 `sudo`（需 docker 权限；创建数据目录与读取镜像文件） |
| 外网 | **不需要**（使用随包镜像时） |

> 目标机尚未安装 Docker 时，请先用系统 ISO / 本地源安装 docker 与 docker compose 插件。

---

## 3. 快速安装（三步）

```bash
# 1) 解压交付包
tar xzf lmonitorserver-0.0.9-docker-offline.tar.gz -C /root
cd /root/lmonitorserver-0.0.9-docker-offline

# 2) 一键安装（把 IP 换成目标机对外地址；会自动 docker load 离线镜像并启动）
sudo bash install.sh --ip 192.168.10.20

# 3) 浏览器访问 https://192.168.10.20（自签证书 → 高级 → 继续访问）
```

安装脚本自动完成：

1. 检查 Docker / compose v2，识别本机架构（amd64 / arm64）
2. 自动查找并 `docker load` 对应架构的离线镜像（`images/` 下）
3. 生成 `.env`（对外地址、端口映射、管理员、数据目录）
4. 创建数据目录 `./lmonitorserver/{data,logs,backup,ssl}` 并启动容器
5. 等待健康检查 `/api/health` 通过
6. 首次启动自动建库、创建管理员（随机密码打印在容器日志与安装输出末尾）、生成自签证书

安装完成后管理员密码在输出末段可见；如未记录，可查看日志：

```bash
docker logs lmonitorserver | grep -A2 '已创建管理员'
```

---

## 4. 参数说明

### 4.1 `install.sh` 参数

| 参数 | 说明 |
|---|---|
| `--ip <IP或域名>` | 对外访问地址；写入自签证书 SAN 与探针安装命令（`LMONITORSERVER_PUBLIC_BASE`）。不填则自动探测本机出口 IPv4 |
| `--https-port <端口>` | 宿主机 HTTPS 映射端口，默认 443（如 8443，探针命令会自动带端口） |
| `--http-port <端口>` | 宿主机 HTTP 跳转端口，默认 80（80 被占用时可改为 8080） |
| `--admin-user <用户名>` | 初始管理员用户名，默认 `admin` |
| `--admin-password <密码>` | 初始管理员密码；不填则随机生成并打印一次 |
| `--state-dir <目录>` | 数据根目录（含 data/logs/backup/ssl），默认 `./lmonitorserver`（相对 compose 文件） |
| `--migrate-db <lmonitorserver.db>` | 把旧裸机数据库复制到数据目录（目标库已存在则跳过，见第 7 节） |
| `--image-tar <tar\|tar.gz>` | 指定离线镜像包路径；不填则自动匹配 `images/` 下本机架构包 |
| `--build` | 强制从源码构建镜像 |
| `--upgrade` | 升级模式：沿用现有 `.env` 与数据，替换镜像并重建容器 |
| `-h`, `--help` | 帮助 |

### 4.2 `.env` 环境变量（由 `install.sh` 生成，可手工修改）

| 变量 | 默认 | 说明 |
|---|---|---|
| `LMONITORSERVER_IMAGE` | `lmonitorserver:0.0.9` | 使用的镜像名:标签 |
| `LMONITORSERVER_HTTPS_PORT` | `443` | 宿主机映射到容器 443 的端口 |
| `LMONITORSERVER_HTTP_PORT` | `80` | 宿主机映射到容器 80 的端口（仅 301 跳转） |
| `LMONITORSERVER_PUBLIC_BASE` | `https://localhost` | 探针安装命令中的服务端地址 |
| `LMONITORSERVER_CERT_IP` | 空 | 自签证书 SAN（IP 或域名）；空则从 `LMONITORSERVER_PUBLIC_BASE` 解析 |
| `LMONITORSERVER_ADMIN_USER` | `admin` | 首次启动创建的管理员用户名 |
| `LMONITORSERVER_ADMIN_PASSWORD` | 空 | 首次启动管理员密码；空则随机生成并打印一次 |
| `LMONITORSERVER_STATE_DIR` | `./lmonitorserver` | 宿主机数据根目录（相对 compose 目录或绝对路径） |

---

## 5. 数据目录、备份与恢复

数据全部落在宿主机目录（默认 `./lmonitorserver/`）：

```
lmonitorserver/
├── data/     lmonitorserver.db（SQLite WAL）、secret.key（会话签名密钥）
├── logs/     jobs.log（后台任务日志）
├── backup/   每日自动备份 lmonitorserver-YYYYMMDD.db（保留最近 7 份）
└── ssl/      lmonitorserver.crt / lmonitorserver.key（自签证书，首次启动自动生成）
```

- 自动备份：每日一次，保留 7 份；手工留档请用 `manual-*` 前缀，避免被自动清理。
- 手工备份：直接复制 `./lmonitorserver/data/lmonitorserver.db`（建议先停容器保证一致性）：

```bash
docker compose -f docker-compose.yml stop
cp lmonitorserver/data/lmonitorserver.db lmonitorserver/backup/manual-$(date +%Y%m%d%H%M).db
docker compose -f docker-compose.yml start
```

- 恢复：

```bash
docker compose -f docker-compose.yml stop
cp lmonitorserver/data/lmonitorserver.db lmonitorserver/backup/manual-before-restore.db
cp lmonitorserver/backup/lmonitorserver-20261212.db lmonitorserver/data/lmonitorserver.db
# 如存在 WAL/SHM 残留一并清理
rm -f lmonitorserver/data/lmonitorserver.db-wal lmonitorserver/data/lmonitorserver.db-shm
docker compose -f docker-compose.yml start
```

---

## 6. 升级与更换地址

升级（保留数据与账号）：

```bash
tar xzf lmonitorserver-新版本-docker-offline.tar.gz -C /root
cd /root/lmonitorserver-新版本-docker-offline
sudo bash install.sh --upgrade           # 沿用旧 .env；如需换地址加 --ip 新地址
```

- 升级会自动加载新版本离线镜像（同标签也会强制重建容器），数据目录不动。
- 更换 IP / 改用域名：重跑 `--ip 新地址 --upgrade`，但**旧证书已存在不会重签**，需要删除旧证书后再启动：

```bash
rm -f lmonitorserver/ssl/lmonitorserver.crt lmonitorserver/ssl/lmonitorserver.key
sudo bash install.sh --ip 新地址 --upgrade
```

- 手工升级（已自行导入新镜像时）：

```bash
docker compose -f docker-compose.yml up -d --force-recreate
```

---

## 7. 从旧裸机安装迁移数据

旧裸机（`packaging/install.sh` 部署在 `/opt/lmonitorserver`）的数据可直接迁入容器：

```bash
# 1) 先在宿主机停掉旧服务，避免写入不一致
sudo systemctl stop lmonitorserver lmonitorserver-probe nginx

# 2) 方式一：一键迁移（新环境首次安装时执行）
sudo bash install.sh --ip 原地址 --migrate-db /opt/lmonitorserver/data/lmonitorserver.db

# 方式二：手工拷贝（若已装过容器）
cp /opt/lmonitorserver/data/lmonitorserver.db ./lmonitorserver/data/lmonitorserver.db
cp /opt/lmonitorserver/data/secret.key ./lmonitorserver/data/secret.key 2>/dev/null || true
docker compose -f docker-compose.yml up -d --force-recreate
```

说明：

- 旧库结构兼容（应用启动时自动做幂等迁移），账号、服务器、密钥、历史数据全部保留。
- 带 WAL 的数据库建议用 `sqlite3 /opt/lmonitorserver/data/lmonitorserver.db ".backup /tmp/lmonitorserver-migrate.db"` 导出后再迁移。
- 旧探针无需重装：探针仍向同一地址上报，容器监听 443/80 接管后即可继续。
- 确认容器运行正常后再卸载旧 systemd 服务；旧 `/opt/lmonitorserver` 建议留档一段时间。

---

## 8. 卸载

```bash
docker compose -f docker-compose.yml down
# 如需同时删除数据（不可恢复，先自行备份）
# rm -rf ./lmonitorserver
```

---

## 9. 常用运维命令

```bash
# 查看容器状态 / 健康
docker ps --filter name=lmonitorserver
docker inspect --format '{{.State.Health.Status}}' lmonitorserver

# 查看日志
docker logs -f lmonitorserver
docker compose -f docker-compose.yml logs --tail 100

# 重启
docker compose -f docker-compose.yml restart

# 进入容器执行 CLI（重置密码 / 初始化库）
docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'
docker exec lmonitorserver python3 -m app.cli init-db

# 健康检查（宿主机）
curl -sk https://127.0.0.1/api/health
```

---

## 10. 常见问题

| 现象 | 处理 |
|---|---|
| 提示未找到 docker / 守护进程未运行 | 先安装 Docker 20.10+ 与 compose v2，并确认 `docker info` 可用或用 `sudo` 执行 |
| 443 或 80 端口被占用 | 停掉占用进程（如旧 nginx/旧 lmonitorserver），或 `install.sh --https-port 8443 --http-port 8080 --upgrade` |
| 镜像构建失败（无外网） | 使用交付包 `images/` 下的离线镜像 tar；或用 `--image-tar` 指定已有 tar 后重跑 |
| 浏览器证书告警 | 自签证书属正常现象；点「高级 → 继续访问」，或把 `lmonitorserver/ssl/lmonitorserver.crt` 导入受信任根证书 |
| 看板显示离线 / 探针上报 401 | 轮换密钥后需在目标机重跑安装命令；确认目标机能访问 `LMONITORSERVER_PUBLIC_BASE` 的 443 端口 |
| 扩展信息 CPU 型号/厂家为「—」 | 目标机是旧探针，重跑一次安装命令即可上报新字段 |
| 容器一直重启 / 健康检查不通过 | `docker logs --tail 100 lmonitorserver` 查原因；常见为数据目录权限（确保以 root 启动容器，由入口脚本 chown 为 lmonitorserver 用户） |
| 忘记管理员密码 | `docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'` |
| 80 端口想彻底关闭 | `.env` 中删掉或注释 `LMONITORSERVER_HTTP_PORT` 对应映射并执行 `docker compose up -d`（此时仅 HTTPS 443 可用） |
| 多探针集中在 Docker 网桥后导致限流 | 桥接模式下容器看到的来源 IP 为网桥网关，所有探针共用 60 次/秒限额；探针规模较大时可改用 host 网络模式（compose 加 `network_mode: host` 并去掉 `ports`，配合 `--http-port` 无需映射），此时应用按真实来源 IP 限流 |

> 说明：容器内应用固定监听 443/80，宿主机端口由 compose 映射控制；更换映射端口后 `LMONITORSERVER_PUBLIC_BASE` 需包含新端口（`install.sh --https-port` 会自动处理）。

---

## 11. 构建机出包（开发者）

### 11.1 通用构建（本机架构）

在一台装有 Docker 的机器上（仓库根目录）：

```bash
# 本机架构：构建镜像 + 导出离线 tar + 组装并打包离线交付目录
bash docker/build-offline.sh

# 指定架构（arm64 在 x86 上需 QEMU binfmt，或在 arm64 机器上构建）
bash docker/build-offline.sh --platform linux/amd64
bash docker/build-offline.sh --platform linux/amd64,linux/arm64

# 只导出镜像 / 只组装交付包
bash docker/build-offline.sh --skip-package
bash docker/build-offline.sh --skip-build --platform linux/amd64
```

产物：

```
dist/docker/images/lmonitorserver-0.0.9-linux-<arch>.tar.gz
dist/lmonitorserver-0.0.9-docker-offline/                 # 可直接拷贝使用的目录
dist/lmonitorserver-0.0.9-docker-offline.tar.gz           # 交付压缩包
```

直接源码运行（开发调试，需可拉基础镜像）：

```bash
docker build -t lmonitorserver:0.0.9 .
sudo bash docker/install.sh --ip <本机IP> --build      # 或先在仓库根目录手工 docker compose up -d --build
```

镜像构建要点：

- 基础镜像：`python:3.11-slim-bookworm`（amd64/arm64 多架构），仅需 Docker 构建时拉取一次
- 依赖安装：不调用 pip，直接把 `wheels/<arch>/*.whl` 解包到 `/opt/lmonitorserver/vendor`（与离线包逻辑一致，全程离线）
- 入口：容器以 root 启动，入口脚本修正挂载目录属主 → 建库/建管理员/生成证书 → `setpriv` 降权为 `lmonitorserver`（uid 10001）运行 Uvicorn
- Dockerfile 通过 `ARG TARGETARCH` 自动映射依赖目录：`amd64 → wheels/x86_64`、`arm64 → wheels/aarch64`，构建 amd64 镜像**无需修改 Dockerfile**（两套 wheel 已随包内置，各 23 个 cp311 包）

### 11.2 构建 amd64 镜像

前提：构建上下文完整（根目录下 `Dockerfile`、`app/`、`probes/`、`packaging/requirements.txt`、`packaging/tools/gen_cert.py`、`packaging/VERSION`、`docker/entrypoint.sh`、`.dockerignore` 与 `wheels/x86_64/*.whl`；离线交付包与仓库目录均满足）。amd64 基础镜像为 `python:3.11-slim-bookworm`（multi-arch 镜像中的 linux/amd64 manifest）。

**构建前检查（30 秒确认）**：

```bash
# 1) 两套 wheel 数量应一致（本交付为各 23 个 cp311/abi3 wheel）
ls wheels/x86_64/*.whl | wc -l; ls wheels/aarch64/*.whl | wc -l

# 2) Dockerfile 会按 TARGETARCH 自动选用 wheels/x86_64 或 wheels/aarch64，无需改动
grep -n "TARGETARCH\|wheels/" Dockerfile

# 3) 构建机架构与工具
uname -m; docker version --format '{{.Server.Version}}'; docker buildx version 2>/dev/null || echo "无 buildx（脚本会回退 BuildKit build）"

# 4) 确认磁盘余量（vfs 驱动下建议 ≥ 3 GB）与目标基础镜像
df -h /var/lib/docker 2>/dev/null || df -h /
docker image inspect python:3.11-slim-bookworm --format '{{.Architecture}}/{{.Os}}' 2>/dev/null || echo "尚未拉取 amd64 基础镜像"
```

**完全离线构建机准备**（构建机不能访问任何镜像源时）：

```bash
# 在能联网的同架构（x86_64）机器导出基础镜像
docker pull --platform linux/amd64 python:3.11-slim-bookworm
docker save python:3.11-slim-bookworm | gzip > python-311-slim-bookworm-amd64.tar.gz
# 拷贝到构建机后导入
docker load -i python-311-slim-bookworm-amd64.tar.gz

# 若采用方式 B（arm64 构建机），另需把 binfmt 镜像也离线带入（在联网机拉 arm64 版本）
docker pull --platform linux/arm64 tonistiigi/binfmt:latest
docker save tonistiigi/binfmt:latest | gzip > binfmt-arm64.tar.gz
# arm64 构建机上：docker load -i binfmt-arm64.tar.gz
# docker run --privileged --rm tonistiigi/binfmt --install amd64
# 或使用发行版自带 qemu-user-static 并已注册 /proc/sys/fs/binfmt_misc/qemu-x86_64（存在则可跳过 binfmt 步骤）
```

#### 方式 A：在 x86_64 构建机上原生构建（推荐）

适用于任意 x86_64 Linux 主机（Docker 20.10+，含 buildx 与 compose v2 插件）。

```bash
# 1) 进入构建目录（仓库根目录，或离线交付包解压目录）
cd /path/to/lmonitorserver            # 或 lmonitorserver-0.0.9-docker-offline/

# 2) 准备 amd64 基础镜像（二选一）
#    2a) 构建机能访问镜像源（Docker Hub 或已配置 registry-mirrors）
docker pull python:3.11-slim-bookworm
#    2b) 完全离线：在联网机器导出基础镜像，再拷到构建机导入
#        联网机：docker pull --platform linux/amd64 python:3.11-slim-bookworm
#                docker save python:3.11-slim-bookworm | gzip > python-311-amd64.tar.gz
#        构建机：docker load -i python-311-amd64.tar.gz

# 3) 构建镜像并导出离线 tar，同时组装离线交付目录/压缩包
bash docker/build-offline.sh --platform linux/amd64

# 若已有 arm64 交付包、只想补出 amd64 镜像 tar（不重新组装交付目录）
bash docker/build-offline.sh --platform linux/amd64 --skip-package
```

产物：`dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz` 及同名 `.sha256`；完整执行时另生成 `dist/lmonitorserver-0.0.9-docker-offline/` 与 `dist/lmonitorserver-0.0.9-docker-offline.tar.gz`。

#### 方式 B：在 arm64 构建机上交叉构建（需 QEMU binfmt）

适用于只有 aarch64 构建机（如 euler-pc）的场景：

```bash
# 1) 注册 amd64 模拟（需 privileged；依赖 tonistiigi/binfmt 镜像可拉取）
docker run --privileged --rm tonistiigi/binfmt --install amd64
ls /proc/sys/fs/binfmt_misc | grep -i qemu       # 应出现 qemu-x86_64

# 2) 准备 amd64 基础镜像（注意显式指定 --platform，避免落到本机 arm64）
docker pull --platform linux/amd64 python:3.11-slim-bookworm

# 3) 构建并导出 amd64 镜像（按 TARGETARCH 自动使用 wheels/x86_64）
bash docker/build-offline.sh --platform linux/amd64
```

注意：交叉构建依赖 QEMU 用户态模拟，速度慢于原生；若构建机无法拉取 `tonistiigi/binfmt` 或内核未启用 `binfmt_misc`，请改用方式 A。

#### 手动等价命令（不经过 build-offline.sh）

```bash
DOCKER_BUILDKIT=1 docker build --platform linux/amd64 -t lmonitorserver:0.0.9 -f Dockerfile .
docker save lmonitorserver:0.0.9 | gzip -9 > dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz
( cd dist/docker/images && sha256sum lmonitorserver-0.0.9-linux-amd64.tar.gz > lmonitorserver-0.0.9-linux-amd64.tar.gz.sha256 )
```

#### 合入现有交付包

若已持有 arm64 交付目录/压缩包，只需补入 amd64 镜像：

```bash
cp dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz <交付目录>/images/
cp dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz.sha256 <交付目录>/images/
( cd <交付目录>/images && sha256sum *.tar.gz > sha256sums.txt )
# 重新打包交付目录（以 lmonitorserver-0.0.9-docker-offline/ 为例；macOS 加 COPYFILE_DISABLE=1 去 AppleDouble）
tar -C <交付目录的父目录> -czf lmonitorserver-0.0.9-docker-offline.tar.gz lmonitorserver-0.0.9-docker-offline
sha256sum lmonitorserver-0.0.9-docker-offline.tar.gz > lmonitorserver-0.0.9-docker-offline.tar.gz.sha256
```

目标机验证：

```bash
sha256sum -c images/sha256sums.txt
sudo bash install.sh --ip <目标机IP>          # 自动按 uname -m 匹配 amd64 tar；也可 --image-tar 指定
docker inspect --format '{{.Architecture}}' lmonitorserver:0.0.9   # 应为 amd64
```

> 说明：`install.sh` 按 `uname -m` 自动选镜像（x86_64→amd64，aarch64→arm64）；交付包内 `images/` 可同时存放两个架构的 tar（镜像 tag 均为 `lmonitorserver:0.0.9`，目标机只加载自身架构的那个）。v0.0.9 交付包已内置 amd64 镜像（在 aarch64 的 euler-pc 上按本节方式 B 经 QEMU binfmt 交叉构建，并完成镜像架构检查与容器级运行验证，见 `docs/acceptance.md` §15.5）；后续版本可按方式 A（x86_64 原生，推荐）或方式 B 重新构建。容器健康检查超时已放宽至 12 秒以兼容低速/模拟环境。

#### 11.2.1 本次 v0.0.9 双架构构建记录（在 aarch64 euler-pc 上实测）

构建机环境：openEuler 24.03 aarch64、Docker 28.5.2、compose v5.8.1、buildx 0.39.1、`storage-driver=vfs`；daemon 配置镜像加速 `docker.m.daocloud.io`、`docker.1ms.run`。完整命令序列：

```bash
# 1) 同步仓库源码到构建目录（排除构建产物与缓存）
COPYFILE_DISABLE=1 tar czf - --exclude dist --exclude .git --exclude __pycache__ \
  --exclude '.DS_Store' --exclude '._*' . \
  | ssh euler-pc 'rm -rf /root/lmonitorserver-build-1.5/src && mkdir -p /root/lmonitorserver-build-1.5/src && tar xzf - -C /root/lmonitorserver-build-1.5/src'
cd /root/lmonitorserver-build-1.5/src

# 2) 注册 amd64 用户态模拟（Docker Hub 不可达时用镜像加速域名拉 tonistiigi/binfmt）
docker run --privileged --rm docker.m.daocloud.io/tonistiigi/binfmt --install amd64
ls /proc/sys/fs/binfmt_misc | grep qemu-x86_64      # 应出现 qemu-x86_64

# 3) 准备 amd64 基础镜像（必须带 --platform，否则会拉到本机 arm64 manifest）
docker pull --platform linux/amd64 python:3.11-slim-bookworm

# 4) 依次构建并导出离线镜像：先 arm64 原生，再 amd64 交叉（均使用 tag lmonitorserver:0.0.9）
bash docker/build-offline.sh --platform linux/arm64
bash docker/build-offline.sh --platform linux/amd64

# 5) 合并双架构交付目录与压缩包（复用上一步已导出的两份镜像 tar）
bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build
```

构建要点与注意：

- **不要并发执行两个架构的构建**：两者都使用 tag `lmonitorserver:0.0.9`，串行执行并分别导出 tar 后，交付以 `images/` 下两份 tar 为准；最后一步 `--skip-build` 只读取 tar 组装交付包。
- 构建后本机 `lmonitorserver:0.0.9` tag 会指向最后构建的架构；若构建机本身也在运行同 tag 服务，构建/验证完成后请用对应架构 tar 重新 `docker load` 以恢复 tag（本次在 euler-pc 验证完 amd64 后已重新加载 arm64 tar）。
- 校验 amd64 镜像架构与运行时（无需启动完整服务；**必须加 `--entrypoint python3`**，否则镜像默认 ENTRYPOINT 会直接启动服务并阻塞终端）：

```bash
docker load -i dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz
docker image inspect --format '{{.Architecture}} / {{.Os}}' lmonitorserver:0.0.9    # 期望 amd64 / linux
docker run --rm --platform linux/amd64 --entrypoint python3 lmonitorserver:0.0.9 \
  -c "import platform, fastapi, uvicorn; print(platform.machine(), fastapi.__version__)"
# 期望输出：x86_64 0.167.0
```

- 不加载镜像、直接检查镜像 tar 内架构（适合离线交付物交叉核对）：

```bash
cfg=$(tar xzOf dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz manifest.json \
  | python3 -c "import sys,json; print(json.load(sys.stdin)[0]['Config'])")
tar xzOf dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz "$cfg" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['architecture'], d['os'])"
# 期望：amd64 linux（arm64 tar 则为 arm64 linux）
```

- 可选：用独立端口 + 临时数据目录启动一次 amd64 服务做冒烟（不覆盖生产数据与 tag）：

```bash
docker run -d --platform linux/amd64 --name lmonitorserver-amd64-test \
  -p 18443:443 -p 18080:80 \
  -e LMONITORSERVER_PUBLIC_BASE=https://<目标机IP>:18443 -e LMONITORSERVER_CERT_IP=<目标机IP> \
  -e LMONITORSERVER_PUBLIC_HTTPS_PORT=18443 -e LMONITORSERVER_ADMIN_USER=admin -e LMONITORSERVER_ADMIN_PASSWORD='REDACTED' \
  -v /tmp/lmonitorserver-amd64-test/data:/opt/lmonitorserver/data -v /tmp/lmonitorserver-amd64-test/logs:/opt/lmonitorserver/logs \
  -v /tmp/lmonitorserver-amd64-test/backup:/opt/lmonitorserver/backup -v /tmp/lmonitorserver-amd64-test/ssl:/etc/lmonitorserver/ssl \
  lmonitorserver:0.0.9
# QEMU 模拟下通常需 30–90 秒就绪
curl -sk https://127.0.0.1:18443/api/health      # {"ok":true,"version":"0.0.9",...}
docker rm -f lmonitorserver-amd64-test && rm -rf /tmp/lmonitorserver-amd64-test
```

- 校验最终交付压缩包及镜像 tar 的 sha256（与同目录 `.sha256` 文件一致）：

```bash
cd dist && shasum -a 256 -c lmonitorserver-0.0.9-docker-offline.tar.gz.sha256
cd docker/images && shasum -a 256 -c lmonitorserver-0.0.9-linux-amd64.tar.gz.sha256 lmonitorserver-0.0.9-linux-arm64.tar.gz.sha256
```

- 构建后收尾：清理临时测试容器/目录；若构建机同时运行生产容器，确认 `docker image inspect --format '{{.Architecture}}' lmonitorserver:0.0.9` 已恢复为本机架构 tag（本次验证后已重新 `docker load` arm64 tar），并确认生产容器 `docker inspect --format '{{.State.Health.Status}}' lmonitorserver` 仍为 `healthy`。

#### 11.2.2 常见问题（amd64 构建/运行）

| 现象 | 原因 | 处理 |
|---|---|---|
| `exec format error` / `exec user process caused: exec format error` | 构建机为 arm64，未注册 binfmt 或重启后失效 | 重新执行 `docker run --privileged --rm docker.m.daocloud.io/tonistiigi/binfmt --install amd64`，确认 `/proc/sys/fs/binfmt_misc/qemu-x86_64` 存在 |
| 构建出的镜像 `Architecture` 显示 `arm64` | `docker pull`/`build` 未指定 `--platform`，拉到宿主机架构 | 显式执行 `docker pull --platform linux/amd64 python:3.11-slim-bookworm`，并用 `docker/build-offline.sh --platform linux/amd64` |
| 拉取基础镜像超时 | Docker Hub 不可达 | 在 `/etc/docker/daemon.json` 配置 `registry-mirrors`（如 `https://docker.m.daocloud.io`、`https://docker.1ms.run`）后重载 Docker；或按方式 A 的 2b 步骤用离线基础镜像 tar 导入 |
| `docker buildx` 不存在 | Docker 未装 buildx 插件 | 脚本会自动回退 `DOCKER_BUILDKIT=1 docker build`；也可安装 `docker-buildx-plugin` |
| `--skip-build` 报缺少镜像包 | 目标架构 tar 尚未生成或版本号不一致 | 先执行对应 `--platform linux/amd64` / `linux/arm64` 构建，或检查 `packaging/VERSION` 与 `images/` 文件名 |
| 构建慢、磁盘占用大 | QEMU 用户态模拟 + `vfs` 存储驱动 | 属正常现象；优先在原生 x86_64 机器按方式 A 构建；构建后可用 `docker image prune` 清理中间层 |
| 在另一目录执行全新 `install.sh` 后原安装被切换/重建 | 两个安装目录 basename 相同（如都叫 `lmonitorserver-0.0.9-docker-offline`）时 compose 项目名相同，会复用同项目容器 | 升级请在同一生产目录使用 `install.sh --upgrade`（跨版本目录升级已内置旧容器移除）；在同机做独立验证请确保无同名容器或先 `docker compose -f <生产目录>/docker-compose.yml down` 并备份 `.env`，验证后按生产目录 `--upgrade` 恢复 |

---

## 12. 与裸机离线包的关系

| 项 | 裸机离线包（`packaging/`） | Docker 交付（本目录） |
|---|---|---|
| 交付介质 | `lmonitorserver-0.0.9-offline.tar.gz` + 系统 python3 | 镜像 tar.gz + docker-compose + install.sh |
| 运行依赖 | 系统 python3（3.9–3.13）、systemd | Docker 20.10+ / compose v2 |
| TLS | 应用直连或 nginx 反代 | 单容器应用直连 443（无 nginx） |
| 数据位置 | `/opt/lmonitorserver/data` | `./lmonitorserver/{data,logs,backup,ssl}`（可配置） |
| 自启 | systemd `lmonitorserver.service` | Docker `restart: unless-stopped` |
| 探针安装 | 相同（`/install/*` 下载） | 相同（`/install/*` 下载） |

两种交付方式共用同一套 `app/`、`probes/` 与数据库结构，可相互迁移数据。
