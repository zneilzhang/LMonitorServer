# LMonitorServer —— 多服务器监控系统

版本：**0.0.9**　冻结版本日期：**2026-12-17 22:36:16 +0800**

LMonitorServer 是一个轻量级多服务器监控系统：服务端基于 **FastAPI + SQLite + 原生前端**，探针覆盖 Linux / macOS / Windows，支持实时看板、一屏大屏式「服务器状态总览」、历史趋势查询与离线部署。提供两种交付形态：

- **Docker 单容器交付（推荐，当前生产形态）**：`lmonitorserver:0.0.9`（arm64 / amd64 双架构离线镜像），单容器直连 TLS 443、80 自动 301，数据挂载宿主机目录，一键安装/升级/迁移。
- **裸机离线包交付**：支持全新 **OpenEuler 24.03 LTS**（默认 Python 3.11）与 **Ubuntu 24.04 LTS 及以上**（默认 Python 3.12/3.13/3.14），内置双架构多版本 wheels，systemd 托管，无需 nginx/pip/venv/sudo，可选 nginx 反代（自动适配 OpenEuler/Ubuntu 用户与 firewalld/ufw 防火墙）。

---

## 功能概览

- **实时看板** `/`：服务器纵向卡片（状态、心跳灯、CPU/内存/网络/负载/运行时长），选中详情含 Top5 进程与扩展信息（主机名、OS、内核、CPU 架构/型号/厂家），2 秒实时刷新。
- **服务器状态总览** `/overview`（v1.5 改版 + v1.6 链图）：一屏大屏式布局——顶部 8 项 KPI（含平均上下行速率与所有在线服务器最高占用进程）、左侧状态分布环形图 / 数据库与 Nginx 角色服务器清单 / 离线异常清单（含已离线时长）、中间上部服务器清单表格（一行一服务器：名称、IP/类型、CPU、内存、上传、下载、运行时长、负载）、**中间下部服务器 IP 正/反链图**、右侧选中服务器详情（标题显示「已选中 名称 IP」，心跳折线与近 10 分钟网络折线）、右下在线服务器 Top3 CPU 进程柱状图（一柱一服务器、三段比例）。
- **服务器 IP 正/反链图**（v1.6，总览中间下部 + 实时看板底部全宽）：三平台探针采集 ESTABLISHED TCP 连接（正向=服务器主动出站，反向=对端入站到服务器），后端按在线服务器最新快照生成有向图；节点含全部服务器（按状态着色、显示名称/IP）与外部对端 IP（Top16）；支持 全部/正向/反向 筛选、悬停查看连接条数与端口、点击服务器节点切换选中详情，每 2 秒实时刷新。
- **全局错误日志采集框**（v1.7，所有登录页面顶部）：默认折叠为窄条（显示已保存条数），点击展开可填写操作系统类型下拉（Windows/OpenEuler/Ubuntu/CentOS/macOS/其他）、执行阶段描述与错误信息；错误时间只读显示、保存时自动记录服务器时间；错误信息输入框高度 320px、支持 20000 字；「保存」写入服务器数据库并在展开面板展示历史记录；「复制全部信息」复制错误时间、操作系统类型、执行阶段描述、错误信息四个字段，历史记录支持逐条复制全部信息与删除。
- **历史查询** `/history`：原始/聚合降采样趋势、进程回溯。
- **服务器管理** `/servers`：新增/编辑/删除、密钥生成与轮换、探针安装命令、角色标签（数据库 / Nginx / Web / 其他，用于总览页角色清单）。
- **探针**：Linux / macOS / Windows 一键安装；按平台采集 CPU、内存、网络、负载、进程等。
- **运维能力**：SQLite 在线每日备份、7 天原始数据 / 90 天聚合数据保留、后台任务、重启自恢复、应用层限流、自签证书自动生成。

---

## 目录结构

```
lmonitorserver/
├── app/                服务端代码（FastAPI）与 static 前端
├── probes/             三平台探针与安装脚本（linux / macos / windows）
├── packaging/          裸机离线安装包材料（install.sh / README / wheels / tools）
├── deploy/             systemd / nginx 参考配置
├── docker/             Docker 部署脚本与文档（entrypoint.sh / install.sh / build-offline.sh / README.md）
├── Dockerfile          Docker 镜像构建文件
├── docker-compose.yml  单容器编排（443/80 + 数据卷 + 健康检查）
├── wheels/             Docker 离线构建依赖（x86_64 / aarch64）
├── docs/               需求、架构、验收、里程碑、待办与记忆文档
└── dist/               构建产物（离线包 / Docker 离线包 / 镜像 tar，不纳入源码）
```

---

## 安装指导手册（Ubuntu / OpenEuler 离线安装包）

GitHub Release（v0.0.9）：<https://github.com/zneilzhang/LMonitorServer/releases/tag/v0.0.9>

### 1. 适用范围与前置条件

| 项目 | 要求 |
|---|---|
| 操作系统 | **OpenEuler 24.03 LTS**（系统 Python 3.11）或 **Ubuntu 24.04 LTS 及以上**（系统 Python 3.12 / 3.13 / 3.14） |
| CPU 架构 | x86_64 或 aarch64（包内已同时内置两架构 wheels） |
| Python | 3.11–3.14，且包含 `sqlite3` 与 `ssl` 模块（自检：`python3 -c "import sqlite3, ssl; print('ok')"`） |
| 初始化系统 | systemd（服务由 `systemctl` 托管） |
| 权限 | root（`sudo`），需要创建系统用户并监听 443/80 端口 |
| 端口 | 443（HTTPS，必需）、80（HTTP 跳转，建议开放） |
| 磁盘 | 约 300 MB（代码 + vendor），数据另计 |
| 网络 | 完全离线安装；仅浏览器/探针访问服务端时需要网络 |

> 说明：项目依赖 `fastapi==0.167.0` / `uvicorn==0.56.0` 要求 Python ≥ 3.11。**Ubuntu 22.04** 默认 Python 3.10，请先安装 python3.11+ 或改用 Docker 交付方式；OpenEuler 22.03 同理。OpenEuler 24.03 LTS 与 Ubuntu 24.04 LTS 默认自带版本可直接开箱使用。

安装前确认端口空闲：

```bash
ss -lntp | grep -E ':(80|443)\b' || echo "443/80 空闲"
```

### 2. 下载并校验安装包

在 GitHub Releases 页面下载以下两个文件到目标机同一目录（例如 `/root`）：

- `lmonitorserver-0.0.9-offline.tar.gz`
- `lmonitorserver-0.0.9-offline.tar.gz.sha256`

也可在已登录 `gh` 的机器上执行：

```bash
gh release download v0.0.9 --repo zneilzhang/LMonitorServer \
  --pattern 'lmonitorserver-0.0.9-offline.tar.gz*' -D /root
```

校验（必须通过后再解压）：

```bash
cd /root
sha256sum -c lmonitorserver-0.0.9-offline.tar.gz.sha256
```

### 3. 解压与一键安装

```bash
tar xzf lmonitorserver-0.0.9-offline.tar.gz -C /root
cd /root/lmonitorserver-0.0.9-offline

# 将 <服务器IP> 替换为探针可达的本机 IP 或域名
sudo bash install.sh --ip <服务器IP>
```

安装脚本会自动完成：

1. 输出操作系统与 Python 信息，按当前 Python ABI 从 `wheels/<架构>` 中选择 23 个匹配 wheel 解包到 `/opt/lmonitorserver/vendor`（不调用 pip、不联网）
2. 创建系统用户 `lmonitorserver` 与 `/opt/lmonitorserver/{app,probes,vendor,tools,data,logs,backup,bin}`
3. 初始化 SQLite 数据库并创建管理员账号（未指定密码时随机生成并仅打印一次）
4. 使用内置 `cryptography` 生成自签证书到 `/etc/lmonitorserver/ssl/`（SAN 含 IP 与主机名）
5. 选择部署模式并写入 systemd 服务单元：
   - 系统已安装 nginx → **nginx 反代模式**：应用监听 `127.0.0.1:8080`，nginx 监听 443/80（OpenEuler 使用 `nginx` 用户，Ubuntu 使用 `www-data` 用户）
   - 未安装 nginx → **直接 TLS 模式**：应用监听 `0.0.0.0:443` 并自动将 80 跳转至 443
6. 自动放行防火墙：OpenEuler `firewalld`（运行时）、Ubuntu `ufw`（启用时）放行 443/80
7. 启动服务并调用 `https://127.0.0.1/api/health` 做健康检查

可选安装参数：

| 参数 | 说明 |
|---|---|
| `--ip <IP或域名>` | 对外访问地址，写入证书 SAN、探针安装命令与 `LMONITORSERVER_PUBLIC_BASE`；不填时自动探测本机出口 IPv4 |
| `--admin-user <用户名>` | 初始管理员用户名，默认 `admin` |
| `--admin-password <密码>` | 指定初始管理员密码；不填则随机生成并打印一次 |
| `--mode auto\|nginx\|direct` | 部署模式，默认 `auto`（有 nginx 用 nginx，否则直连 TLS） |
| `--https-port <端口>` | HTTPS 端口，默认 443（非 443 时探针安装命令自动带端口） |
| `--upgrade` | 升级模式：保留数据库、账号与证书，仅更新代码与依赖 |

> 注意：nginx 模式会重写 `/etc/nginx/nginx.conf`（首次安装会把原文件备份到 `/opt/lmonitorserver/backup/nginx.conf.orig.<时间戳>`）。若目标机已有其它 nginx 业务配置，请先确认可覆盖，或使用 `--mode direct` 避免修改 nginx。

安装完成后终端会打印访问地址、管理员账号与一次性密码，请立即记录并妥善保存。

### 4. 安装后验证

```bash
# 服务状态（应为 active）
sudo systemctl status lmonitorserver --no-pager

# 健康检查（应为 {"ok":true,...}）
curl -sk https://127.0.0.1/api/health

# 查看启动日志（排查问题用）
sudo journalctl -u lmonitorserver -n 100 --no-pager
```

浏览器访问：

- 实时看板：`https://<服务器IP>/`
- 服务器状态总览：`https://<服务器IP>/overview`

自签证书首次访问会告警，选择「高级 → 继续访问」即可；也可将 `/etc/lmonitorserver/ssl/lmonitorserver.crt` 导入客户端受信任根证书。

登录后在「服务器管理」新增服务器，复制页面生成的一次性安装命令到被监控主机以 root 执行即可接入探针（OpenEuler / Ubuntu / CentOS 使用 `/install/linux.sh`，macOS 使用 `/install/macos.sh`，Windows 使用 `/install/windows.ps1`）；看板显示该服务器在线即部署成功。

### 5. Ubuntu 与 OpenEuler 差异说明

| 项目 | OpenEuler | Ubuntu |
|---|---|---|
| 推荐版本 | 24.03 LTS | 24.04 LTS 及以上 |
| 系统 Python | 3.11（自带） | 3.12（24.04 自带），同时支持 3.13 / 3.14 |
| nginx 运行用户 | `nginx` | `www-data`（脚本自动识别） |
| 防火墙 | `firewalld`（自动放行） | `ufw`（仅 active 时自动放行） |
| 服务管理 | `systemctl` / `journalctl` | `systemctl` / `journalctl` |
| 离线依赖 | 安装包内置多版本 wheels，按 Python ABI 自动筛选 | 同左 |

### 6. 日常运维命令

```bash
# 服务控制
sudo systemctl start lmonitorserver
sudo systemctl stop lmonitorserver
sudo systemctl restart lmonitorserver
sudo systemctl status lmonitorserver
sudo journalctl -u lmonitorserver -n 100 -f

# 管理员密码重置 / 数据库确认
sudo /opt/lmonitorserver/bin/lmonitorserver-cli set-password --username admin --password '新密码'
sudo /opt/lmonitorserver/bin/lmonitorserver-cli init-db

# 手动触发在线备份（产物在 /opt/lmonitorserver/backup/）
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && PYTHONPATH=/opt/lmonitorserver/vendor python3 -c "from app.jobs import run_job; print(run_job(\"backup\"))"'

# 升级（使用新版离线包目录执行；保留数据、账号与证书）
sudo bash install.sh --ip <原地址> --upgrade

# 卸载（先备份 /opt/lmonitorserver/data 与 /etc/lmonitorserver/ssl）
sudo systemctl disable --now lmonitorserver
sudo rm -f /etc/systemd/system/lmonitorserver.service && sudo systemctl daemon-reload
sudo rm -rf /opt/lmonitorserver /etc/lmonitorserver
sudo userdel lmonitorserver
```

关键持久化路径：数据库 `/opt/lmonitorserver/data/lmonitorserver.db`、证书 `/etc/lmonitorserver/ssl/`、备份 `/opt/lmonitorserver/backup/`；升级或迁移前必须先备份数据库。

### 7. 常见问题

| 现象 | 处理 |
|---|---|
| 提示「需要 Python 3.11-3.14」 | 确认目标系统版本满足要求；Ubuntu 22.04 需先安装 python3.11+，或改用 Docker 交付 |
| 提示缺 `sqlite3`/`ssl` 模块 | 安装系统完整的 python3 标准库包后重试 |
| 证书告警 | 自签证书正常现象；点「高级 → 继续访问」或导入 `.crt` 信任 |
| 443 启动失败 | 检查端口占用：`ss -lntp \| grep 443`；或改用 `--mode nginx` / `--https-port` |
| nginx 模式返回 502 | 检查 `systemctl status lmonitorserver` 与 `journalctl -u lmonitorserver -n 50` |
| 探针上报 401 | 密钥错误或被轮换，在「服务器管理」轮换后重新执行安装命令 |
| 看板一直离线 | 确认目标机可访问 `https://<服务器IP>` 的 443 端口，检查探针服务状态与防火墙 |
| 安装后页面仍是旧版 | 强制刷新（Ctrl/Cmd+Shift+R），服务端已对 HTML 设置 no-cache |
| 升级后数据丢失 | 升级必须使用 `--upgrade`，且不要删除 `/opt/lmonitorserver/data`；升级前先备份数据库 |

更完整的部署模式、IP/域名变更、备份恢复与探针接入细节见 [`packaging/README.md`](packaging/README.md)（即离线包内 `README.md`）。

---

## 运行命令（快速开始）

### 方式一：Docker 部署（推荐）

```bash
# 1) 校验并解压交付包
sha256sum -c lmonitorserver-0.0.9-docker-offline.tar.gz.sha256
tar xzf lmonitorserver-0.0.9-docker-offline.tar.gz -C /root
cd /root/lmonitorserver-0.0.9-docker-offline

# 2) 一键安装（自动 load 对应架构离线镜像、生成 .env、启动容器并等待健康检查）
#    --ip 必须是各探针可访问的本机地址或域名；默认映射 443/80
sudo bash install.sh --ip <目标机对外IP>

# 3) 访问（自签证书首次需「高级 → 继续访问」）
#    https://<目标机对外IP>/            实时看板
#    https://<目标机对外IP>/overview    服务器状态总览

# 日常运行命令（在交付目录内执行，docker compose 自动读取 .env）
docker compose up -d                    # 启动
docker compose ps                       # 查看状态
docker compose restart                  # 重启
docker compose down                     # 停止
docker logs -f lmonitorserver                    # 查看日志
docker inspect --format '{{.State.Health.Status}}' lmonitorserver   # 健康状态（应为 healthy）
curl -sk https://127.0.0.1/api/health   # 健康检查接口

# 重置管理员密码 / 初始化数据库 / 手动触发在线备份
docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'
docker exec lmonitorserver python3 -m app.cli init-db
docker exec lmonitorserver python3 -c "from app.jobs import run_job; print(run_job('backup'))"

# 升级（保留数据、账号与证书） / 更换映射端口
sudo bash install.sh --upgrade
sudo bash install.sh --https-port 8443 --http-port 8080 --upgrade
```

完整参数、数据备份恢复、裸机迁移与故障排查见 [`docker/README.md`](docker/README.md)。

### 方式二：裸机离线包（systemd）

```bash
# 1) 校验并解压交付包
sha256sum -c lmonitorserver-0.0.9-offline.tar.gz.sha256
tar xzf lmonitorserver-0.0.9-offline.tar.gz -C /root
cd /root/lmonitorserver-0.0.9-offline

# 2) 一键安装（自动选择 nginx 反代或直连 TLS 443）
sudo bash install.sh --ip <目标机对外IP>

# 日常运行命令
sudo systemctl status lmonitorserver            # 状态
sudo systemctl restart lmonitorserver           # 重启
sudo systemctl stop lmonitorserver              # 停止
sudo journalctl -u lmonitorserver -n 100 -f     # 日志
curl -sk https://127.0.0.1/api/health  # 健康检查

# 重置管理员密码 / 确认数据库可打开
sudo /opt/lmonitorserver/bin/lmonitorserver-cli set-password --username admin --password '新密码'
sudo /opt/lmonitorserver/bin/lmonitorserver-cli init-db

# 升级（先备份 /opt/lmonitorserver/data）
sudo bash install.sh --ip <原地址> --upgrade
```

完整参数、目录与备份恢复见 [`packaging/README.md`](packaging/README.md)（即裸机离线包内 `README.md`）。

### 构建与出包（开发者）

```bash
# 构建本机架构镜像 + 离线镜像 tar + 组装 Docker 离线交付包（在仓库根目录）
bash docker/build-offline.sh

# 指定单架构 / 多架构（arm64 在 x86 上或反向构建需 QEMU binfmt，见 docker/README.md §11.2）
bash docker/build-offline.sh --platform linux/amd64
bash docker/build-offline.sh --platform linux/amd64,linux/arm64

# 复用已有镜像 tar 重新组装交付包（不发版仅改文档/脚本时）
bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build
```

**amd64 镜像构建**：`docker/README.md` §11.2 给出完整步骤——方式 A（x86_64 构建机原生构建，推荐）与方式 B（arm64 构建机经 `tonistiigi/binfmt` + QEMU 交叉构建）；§11.2.1 为本次 v0.0.9 在 euler-pc（aarch64）上的实际构建记录（先 `--platform linux/arm64` 原生构建、再 `--platform linux/amd64` 交叉构建、最后 `--platform linux/amd64,linux/arm64 --skip-build` 合并双架构交付包），§11.2.2 为常见问题。构建产物核对：

```bash
docker load -i dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz
docker image inspect --format '{{.Architecture}} / {{.Os}}' lmonitorserver:0.0.9    # 期望 amd64 / linux
cd dist && shasum -a 256 -c lmonitorserver-0.0.9-docker-offline.tar.gz.sha256
```

---

## 必须操作说明（部署与运维必读）

1. **校验交付包**：解压前先核对 `.sha256`（`sha256sum -c <包>.sha256`），避免传输损坏。
2. **安装前检查环境**：Docker 方式需 Docker 20.10+ 与 compose v2；裸机方式需 OpenEuler 24.03 LTS（自带 `python3` 3.11）或 Ubuntu 24.04 LTS 及以上（自带 `python3` 3.12+，均含 sqlite3/ssl）；两种方式都需要 root 权限与 **443 端口**（80 用于 HTTP 跳转）。确认端口空闲：`ss -lntp | grep -E ':(80|443)\b'`；若启用 firewalld/ufw 需放行 443/80（安装脚本会自动放行）。
3. **`--ip` 必须填写探针可达的地址**（本机内网/公网 IP 或域名）。它决定自签证书 SAN、探针安装命令和 `LMONITORSERVER_PUBLIC_BASE`；更换地址需重跑安装并重签证书，旧探针需按新地址更新。
4. **安装后必须验证**：容器/服务状态健康（`healthy` / `active`）、`/api/health` 返回 200、浏览器能打开 `/` 与 `/overview`、新增一台服务器并按其安装命令部署探针后看板显示在线。
5. **管理员密码**：首次安装随机密码只打印一次并写入 `.env`（裸机写入输出/元数据），请立即记录并妥善保管；忘记或需修改时执行 `set-password` 命令（见上）。请勿把 `.env` 或密码写入交付文档/代码仓库。
6. **探针密钥与轮换**：探针安装命令必须从「服务器管理」页面复制并在目标机以 root 执行；**轮换密钥后必须重新下发/重跑安装命令**，否则旧探针上报会返回 401；服务器离线还可能是目标机无法访问 `LMONITORSERVER_PUBLIC_BASE` 的 443 端口。
7. **数据目录必须持久化且严禁随意删除**：Docker 数据位于 `./lmonitorserver/{data,logs,backup,ssl}`（或 `--state-dir` 指定目录）；裸机数据位于 `/opt/lmonitorserver/data` 与 `/etc/lmonitorserver/ssl`。重装、升级、迁移前先备份 `data/lmonitorserver.db`；恢复时先停服务/容器，替换 `lmonitorserver.db` 并清理 `-wal`/`-shm` 残留。
8. **升级必须走 `install.sh --upgrade`**：保留数据、账号与证书，不要直接删除重建；升级前做一次备份。修改 `.env` 后需重新执行 `docker compose up -d`（Docker）或 `systemctl restart lmonitorserver`（裸机）使配置生效。
9. **证书与安全**：默认自签证书浏览器首次会告警（「高级 → 继续访问」），可导入 `lmonitorserver.crt` 信任；生产环境请限制 443/80 的访问来源、为 `.env` 设置最小权限（建议 600），并按需定期修改管理员密码。
10. **勿修改交付包文件后再手工启动**：调整端口、数据目录等请通过 `install.sh` 参数或 `.env` 进行；卸载时 Docker 方式需显式决定是否删除数据目录，裸机方式卸载前先备份数据与配置。

---

## 文档索引

| 文档 | 内容 |
|---|---|
| [`docker/README.md`](docker/README.md) | Docker 交付指南（交付物、快速安装、参数、备份恢复、升级、旧库迁移、运维命令、常见问题、amd64/多架构构建） |
| [`packaging/README.md`](packaging/README.md) | 裸机完全离线安装包指南（部署模式、IP/域名、账号、接入主机、备份升级、常见问题） |
| [`docs/prd.md`](docs/prd.md) | 需求规格（功能需求、页面清单、非功能需求、验收标准） |
| [`docs/architecture.md`](docs/architecture.md) | 系统架构、模块与接口约定、表结构、前端约定、探针矩阵、Docker 化设计 |
| [`docs/acceptance.md`](docs/acceptance.md) | 各版本验收记录（含 v0.0.9 服务器 IP 正/反链图、v1.5 总览改版与角色标签、amd64 镜像、生产 Docker 切换） |
| [`docs/milestones.md`](docs/milestones.md) | 里程碑总览（M0–M9） |
| [`docs/backlog.md`](docs/backlog.md) | 待办事项与完成记录（供后续迭代跟踪） |
| [`docs/memory.md`](docs/memory.md) | 项目决策与变更记录（架构/需求/部署/修复留痕） |
