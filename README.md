# LMonitorServer —— 多服务器监控系统

版本：**2.1.0**　冻结版本日期：**2026-12-22 00:42:01 +0800**　上一版本：v2.0.0

服务端 **FastAPI + SQLite + 原生前端**，探针覆盖 Linux / macOS / Windows，提供实时看板、一屏式「服务器状态总览」（正/反链图 + Top5）、历史趋势与离线部署。两种交付形态：

- **Docker 单容器（推荐，当前生产形态）**：`lmonitorserver:2.1.0`（amd64 / arm64 离线镜像），单容器直连 TLS 443、80 自动 301，数据挂载宿主机目录。
- **裸机离线包**：**OpenEuler 24.03 LTS**（Python 3.11）或 **Ubuntu 24.04 LTS+**（Python 3.12/3.13/3.14），内置双架构 wheels，systemd 托管，无需 nginx（可选反代）/pip/venv/sudo。

### 发布产物清单（v2.1.0）

GitHub Release：<https://github.com/zneilzhang/LMonitorServer/releases/tag/v2.1.0>

| 产物 | 路径（仓库根 `dist/`） | 大小 | sha256 |
|---|---|---|---|
| 裸机离线包 | `lmonitorserver-2.1.0-offline.tar.gz` + `.sha256` | 77 MB | `6a9d703d399d7424ecf12a28a3a2269dcbc04b5c1df0364e50fdd9315eabf43a` |
| Docker 交付包 | `lmonitorserver-2.1.0-docker-offline.tar.gz` + `.sha256` | 77 MB | `5bbea0ec447739d1550f8c8b8ef70e92ab257800de50252b1563aa90a8bf7cc0` |
| Docker 离线镜像 | `dist/docker/images/lmonitorserver-2.1.0-linux-amd64.tar.gz` / `linux-arm64.tar.gz` | 各 ~83 MB | 由 `bash docker/build-offline.sh` 在 Linux + Docker 构建机生成（本机无 Docker 时 images/ 为空） |

> macOS 开发机构建时 Docker 包的 `images/` 目录为空（含源码、Dockerfile、docker-compose.yml、wheels），目标机可用两种方式启动：
> 1. `sudo bash install.sh --ip <IP> --build` 从源码构建镜像（需能拉取 `python:3.11-slim-bookworm` 基础镜像）
> 2. 在 Linux + Docker 构建机（arm64 构建机或 x86_64 原生机 / QEMU 交叉）重跑 `bash docker/build-offline.sh --platform linux/amd64,linux/arm64`，把生成的 `images/*.tar.gz` 拷到目标机交付目录
>
> 裸机包在 macOS 上可完整构建，不受 Docker 影响。

---

## 功能概览

- **实时看板** `/`：纵向服务器卡片（状态、心跳灯、CPU/内存/网络/负载/运行时长），选中详情含 Top5 进程与扩展信息，2 秒刷新。
- **服务器状态总览** `/overview`：一屏布局——顶部 8 项 KPI、左侧状态分布环形图 / 数据库与 Nginx 角色清单 / 离线异常清单、中部服务器表格、下部 **IP 正/反链图**、右侧选中详情（心跳与近 10 分钟网络折线）、右下在线 Top3 CPU 进程柱状图。
- **IP 正/反链图**：三平台探针采集 ESTABLISHED TCP 连接（正向=出站，反向=入站），后端按在线服务器最新快照生成有向图；节点含全部服务器与外部对端 IP（Top16）；支持全部/正向/反向筛选、悬停看连接数与端口、点击切换详情，2 秒刷新。
- **全局错误日志采集**（所有登录页面顶部）：默认折叠窄条，展开可选操作系统（Windows/OpenEuler/Ubuntu/CentOS/macOS/其他）、执行阶段、错误信息（320px、20000 字）；错误时间只读、保存时记录服务器时间；支持逐条复制/删除与「复制全部信息」。
- **历史查询** `/history`：原始/聚合降采样趋势、进程回溯。
- **服务器管理** `/servers`：增改删、密钥生成与轮换、探针安装命令、角色标签（数据库/Nginx/Web/其他）。
- **运维与摆渡**：`/ferry/pack`、`/ferry/import`（跨隔离签名包摆渡）、`/ops/probe`（探针远程安装/预检/WinRM 引导）、`/ops/audit`（操作审计）、Web SSH、RDP 一次性文件。
- **运维能力**：SQLite 在线每日备份、raw 7 天 / agg 90 天保留、后台任务、重启自恢复、应用层限流、自签证书自动生成。

---

## v2.1.0 性能与稳定性

本版本对读路径与上报链路做了优化，接口契约、字段、错误码与数据保留策略全部不变（详见 [`docs/perf-backend.md`](docs/perf-backend.md)、[`docs/perf-loading.md`](docs/perf-loading.md)）。

| 项目 | 结果 |
|---|---|
| 页面/接口 P50 | 24 项**平均改善 56.2%**（两轮 A/B：-58.4% / -56.2%） |
| 页面 TTFB | `/` 1.42→0.47ms、`/overview` 1.33→0.41ms、`/history` 1.29→0.42ms |
| 历史聚合 | `/api/history/1?metric=cpu` 24h 5.68→0.75ms（-86.8%）、mem 6.90→0.75ms（-89.2%）、30d 4.00→0.48ms（-88.0%） |
| 实时与总览 | `/api/live` 2.01→0.91ms、`/api/overview/links` 6.69→2.54ms（-62%）、`top-procs` 2.30→1.01ms |
| 上报 | `POST /api/ingest` P50 14.07→3.74ms（-73.4%）、P95 62.21→36.52ms；吞吐 29.1→29.5 req/s（受 30 台×1 次/秒与限流约束） |
| 摆渡打包 | `POST /api/ferry/pack` 1038→383ms（-63.1%） |
| 回归 | 110 条验收用例 **110 通过 / 0 失败**（[`docs/perf-regress-110.md`](docs/perf-regress-110.md)） |
| 未达标项 | `ferry/import` 16.98→20.28ms，瓶颈为 SQLite 提交 I/O（tmpfs 上同代码 8.8ms），非应用逻辑 |

关键改动：新增索引 `idx_servers_key_hash`、`idx_ferry_pkg_seq`（`init_db()` 自动补齐，无需迁移）；会话鉴权两次查询合并为一次 JOIN；历史聚合缓存带数据版本（`MAX(ts)`）不返回旧数据；热路径 JSON 直出跳过 `jsonable_encoder`；页面内存化 + 预压缩 + ETag/304；中间件合并为纯 ASGI；上报写入移至 `asyncio.to_thread`；打包按服务器逐台聚合；总览正反链改单条 `IN` 查询。未新增依赖，仍是 SQLite 单文件 + 单 worker。

---

## 安装指导（Ubuntu / OpenEuler 离线包）

GitHub Release（v2.1.0）：<https://github.com/zneilzhang/LMonitorServer/releases/tag/v2.1.0>

### 1. 前置条件

| 项目 | 要求 |
|---|---|
| 操作系统 | OpenEuler 24.03 LTS（Python 3.11）或 Ubuntu 24.04 LTS 及以上（Python 3.12/3.13/3.14） |
| CPU 架构 | x86_64 或 aarch64（包内双架构 wheels） |
| Python | 3.11–3.14，含 `sqlite3`/`ssl`：`python3 -c "import sqlite3, ssl; print('ok')"` |
| 其它 | systemd；root；443（HTTPS，必需）+ 80（跳转）；磁盘约 300MB；可完全离线 |

`fastapi==0.167.0` / `uvicorn==0.56.0` 要求 Python ≥3.11。Ubuntu 22.04、OpenEuler 22.03 默认 Python 3.10，需先装 python3.11+ 或改用 Docker。端口检查：

```bash
ss -lntp | grep -E ':(80|443)\b' || echo "443/80 空闲"
```

### 2. 下载与校验

下载 `lmonitorserver-2.1.0-offline.tar.gz` 与同名 `.sha256` 到目标机同一目录，或：

```bash
gh release download v2.1.0 --repo zneilzhang/LMonitorServer \
  --pattern 'lmonitorserver-2.1.0-offline.tar.gz*' -D /root
cd /root && sha256sum -c lmonitorserver-2.1.0-offline.tar.gz.sha256   # 必须先通过
```

### 3. 解压安装

```bash
tar xzf lmonitorserver-2.1.0-offline.tar.gz -C /root
cd /root/lmonitorserver-2.1.0-offline
sudo bash install.sh --ip <服务器IP>      # 探针可达的本机 IP 或域名
```

脚本自动完成：按当前 ABI 从 `wheels/<架构>` 解包到 `/opt/lmonitorserver/vendor`（不调用 pip、不联网；基础依赖每架构 41 文件/23 发行包，含 WinRM/Web SSH 可选依赖 56 文件/38 包）；创建 `lmonitorserver` 用户与 `/opt/lmonitorserver/{app,probes,vendor,tools,data,logs,backup,bin}`；初始化数据库并建管理员（未指定密码则随机生成、仅打印一次）；用内置 `cryptography` 生成自签证书到 `/etc/lmonitorserver/ssl/`（SAN 含 IP 与主机名）；选择部署模式写 systemd 单元（有 nginx → 反代，应用听 `127.0.0.1:8080`、nginx 听 443/80，OpenEuler 用 `nginx`、Ubuntu 用 `www-data`；无 nginx → 应用直连 `0.0.0.0:443` 并 80→443）；放行 firewalld/ufw 的 443/80；启动并请求 `https://127.0.0.1/api/health`。

| 参数 | 说明 |
|---|---|
| `--ip <IP或域名>` | 对外地址，写入证书 SAN、探针安装命令与 `LMONITORSERVER_PUBLIC_BASE`；缺省自动探测出口 IPv4 |
| `--admin-user <用户名>` | 初始管理员，默认 `admin` |
| `--admin-password <密码>` | 初始密码；缺省随机并打印一次 |
| `--mode auto\|nginx\|direct` | 部署模式，默认 `auto` |
| `--https-port <端口>` | HTTPS 端口，默认 443（非 443 时探针命令自动带端口） |
| `--upgrade` | 升级：保留数据库、账号与证书，仅更新代码与依赖 |

> nginx 模式会重写 `/etc/nginx/nginx.conf`（首次把原文件备份到 `/opt/lmonitorserver/backup/nginx.conf.orig.<时间戳>`）；已有 nginx 业务配置时先确认或改用 `--mode direct`。安装末屏打印访问地址与一次性密码，请立即记录。

### 4. 安装后验证

```bash
sudo systemctl status lmonitorserver --no-pager    # 应为 active
curl -sk https://127.0.0.1/api/health              # 应为 {"ok":true,...}
sudo journalctl -u lmonitorserver -n 100 --no-pager
```

浏览器打开 `https://<服务器IP>/`（看板）与 `https://<服务器IP>/overview`（总览）；自签证书首次告警选「高级 → 继续访问」，或导入 `/etc/lmonitorserver/ssl/lmonitorserver.crt`。登录后在「服务器管理」新增服务器，把页面生成的一次性安装命令在目标机以 root 执行（OpenEuler/Ubuntu/CentOS 用 `/install/linux.sh`，macOS 用 `/install/macos.sh`，Windows 用 `/install/windows.ps1`），看板显示在线即成功。

### 5. 日常运维

```bash
sudo systemctl {start|stop|restart|status} lmonitorserver
sudo journalctl -u lmonitorserver -n 100 -f
sudo /opt/lmonitorserver/bin/lmonitorserver-cli set-password --username admin --password '新密码'
sudo /opt/lmonitorserver/bin/lmonitorserver-cli init-db
# 手动在线备份（产物在 /opt/lmonitorserver/backup/）
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && PYTHONPATH=/opt/lmonitorserver/vendor python3 -c "from app.jobs import run_job; print(run_job(\"backup\"))"'
sudo bash install.sh --ip <原地址> --upgrade     # 升级
sudo systemctl disable --now lmonitorserver     # 卸载（先备份 data 与 ssl）
sudo rm -f /etc/systemd/system/lmonitorserver.service && sudo systemctl daemon-reload
sudo rm -rf /opt/lmonitorserver /etc/lmonitorserver && sudo userdel lmonitorserver
```

持久化路径：数据库 `/opt/lmonitorserver/data/lmonitorserver.db`、证书 `/etc/lmonitorserver/ssl/`、备份 `/opt/lmonitorserver/backup/`。升级或迁移前必须先备份数据库。

### 6. 常见问题

| 现象 | 处理 |
|---|---|
| 提示「需要 Python 3.11-3.14」 | 升级系统 Python，或改用 Docker 交付 |
| 缺 `sqlite3`/`ssl` 模块 | 安装完整 python3 标准库包后重试 |
| 证书告警 | 自签正常；「高级 → 继续访问」或导入 `.crt` |
| 443 启动失败 | `ss -lntp \| grep 443` 查占用；改 `--mode nginx` 或 `--https-port` |
| nginx 模式 502 | 查 `systemctl status lmonitorserver` 与 `journalctl -u lmonitorserver -n 50` |
| 探针上报 401 | 密钥错误或已轮换：在「服务器管理」轮换后重跑安装命令 |
| 看板一直离线 | 确认目标机可达 `https://<服务器IP>` 443，查探针服务与防火墙 |
| 安装后仍是旧页面 | 强制刷新（Ctrl/Cmd+Shift+R），服务端已设 no-cache |
| 升级后数据丢失 | 必须用 `--upgrade`，勿删 `/opt/lmonitorserver/data`，升级前先备份 |

更多部署模式、IP/域名变更、备份恢复与探针接入见 [`packaging/README.md`](packaging/README.md)（即离线包内 `README.md`）。

---

## 运行命令速查

### Docker

```bash
sha256sum -c lmonitorserver-2.1.0-docker-offline.tar.gz.sha256
tar xzf lmonitorserver-2.1.0-docker-offline.tar.gz -C /root
cd /root/lmonitorserver-2.1.0-docker-offline
sudo bash install.sh --ip <目标机对外IP>    # 自动 load 镜像、生成 .env、启动并等健康检查

docker compose up -d|ps|restart|down        # 在交付目录执行，自动读取 .env
docker logs -f lmonitorserver
docker inspect --format '{{.State.Health.Status}}' lmonitorserver   # 应为 healthy
curl -sk https://127.0.0.1/api/health

docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'
docker exec lmonitorserver python3 -m app.cli init-db
docker exec lmonitorserver python3 -c "from app.jobs import run_job; print(run_job('backup'))"

sudo bash install.sh --upgrade                                        # 升级
sudo bash install.sh --https-port 8443 --http-port 8080 --upgrade     # 改端口
```

完整参数、备份恢复、裸机迁移与故障排查见 [`docker/README.md`](docker/README.md)。

### 裸机离线包

```bash
sha256sum -c lmonitorserver-2.1.0-offline.tar.gz.sha256
tar xzf lmonitorserver-2.1.0-offline.tar.gz -C /root
cd /root/lmonitorserver-2.1.0-offline
sudo bash install.sh --ip <目标机对外IP>
sudo systemctl status|restart|stop lmonitorserver
curl -sk https://127.0.0.1/api/health
sudo bash install.sh --ip <原地址> --upgrade     # 升级（先备份 data）
```

### 构建与出包（开发者）

```bash
bash docker/build-offline.sh                      # 本机架构镜像 + 离线 tar + Docker 交付包
bash docker/build-offline.sh --platform linux/amd64
bash docker/build-offline.sh --platform linux/amd64,linux/arm64
bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build   # 复用镜像 tar 重组包
```

交叉架构需 QEMU binfmt；完整步骤（方式 A 原生构建 / 方式 B `tonistiigi/binfmt` 交叉构建）与常见问题见 `docker/README.md` §11.2。产物核对：

```bash
docker load -i dist/docker/images/lmonitorserver-2.1.0-linux-amd64.tar.gz
docker image inspect --format '{{.Architecture}} / {{.Os}}' lmonitorserver:2.1.0   # amd64 / linux
cd dist && shasum -a 256 -c lmonitorserver-2.1.0-docker-offline.tar.gz.sha256
```

---

## 必须操作（部署与运维必读）

1. **校验交付包**：解压前 `sha256sum -c <包>.sha256`。
2. **环境**：Docker 20.10+ / compose v2，或 OpenEuler 24.03 / Ubuntu 24.04+（Python 3.11–3.14，含 sqlite3/ssl）；需 root 与 443（80 用于跳转）；`ss -lntp | grep -E ':(80|443)\b'` 确认空闲，firewalld/ufw 由脚本自动放行。
3. **`--ip` 必须是探针可达地址**：决定证书 SAN、探针安装命令与 `LMONITORSERVER_PUBLIC_BASE`；更换需重跑安装并重签证书，旧探针按新地址更新。
4. **安装后必须验证**：`healthy` / `active`、`/api/health` 200、`/` 与 `/overview` 可打开、新增一台服务器并部署探针后显示在线。
5. **管理员密码**：首次随机密码只打印一次并写入 `.env`，立即记录；修改用 `set-password`。勿把 `.env`/密码写入文档或仓库。
6. **探针密钥轮换后必须重下发**：否则旧探针上报 401；离线也可能是目标机无法访问 `LMONITORSERVER_PUBLIC_BASE` 的 443。
7. **数据目录必须持久化且勿删**：Docker 为 `./lmonitorserver/{data,logs,backup,ssl}`（或 `--state-dir`），裸机为 `/opt/lmonitorserver/data` 与 `/etc/lmonitorserver/ssl`；重装/升级/迁移前备份 `data/lmonitorserver.db`；恢复时先停服务，替换 `lmonitorserver.db` 并清理 `-wal`/`-shm`。
8. **升级只走 `install.sh --upgrade`**：保留数据、账号与证书；改 `.env` 后 Docker 需 `docker compose up -d`、裸机需 `systemctl restart lmonitorserver`。
9. **证书与安全**：自签证书首次告警属正常；生产建议限制 443/80 来源、`.env` 权限 600、定期改密码。
10. **勿改交付包文件后手工启动**：端口/数据目录用 `install.sh` 参数或 `.env`；卸载时 Docker 需显式决定是否删数据目录，裸机卸载前先备份。

---

## 文档索引

| 文档 | 内容 |
|---|---|
| [`docker/README.md`](docker/README.md) | Docker 交付指南（交付物、安装、参数、备份恢复、升级、旧库迁移、运维、FAQ、amd64/多架构构建） |
| [`packaging/README.md`](packaging/README.md) | 裸机离线包指南（部署模式、IP/域名、账号、接入主机、备份升级、FAQ） |
| [`docs/prd.md`](docs/prd.md) | 需求规格（功能需求、页面清单、非功能需求、验收标准） |
| [`docs/architecture.md`](docs/architecture.md) | 架构、模块与接口约定（§4.4 为探针 payload 唯一标准）、表结构、前端约定、探针矩阵 |
| [`docs/acceptance.md`](docs/acceptance.md) | 各版本验收记录与 curl 用例（含 v2.0.0 摆渡/便捷管理、蓝队红队整改） |
| [`docs/perf-backend.md`](docs/perf-backend.md) / [`docs/perf-loading.md`](docs/perf-loading.md) / [`docs/perf-regress-110.md`](docs/perf-regress-110.md) | v2.1.0 性能报告、加载优化与 110 条回归 |
| [`docs/deploy.md`](docs/deploy.md) | 部署实施细节（systemd/nginx、备份恢复、WinRM 证书链路） |
| [`docs/usage.md`](docs/usage.md) | 使用手册（页面操作、探针接入、常见操作） |
| [`docs/milestones.md`](docs/milestones.md) / [`docs/backlog.md`](docs/backlog.md) / [`docs/memory.md`](docs/memory.md) | 里程碑、待办、决策与变更记录 |
| [`docs/agents.md`](docs/agents.md) | 协作与交付规范 |
