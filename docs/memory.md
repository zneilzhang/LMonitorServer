# LMonitorServer 项目记忆

> 本文件是项目的长期记忆与决策档案，供后续开发、评审、验收时查询。
> 维护规则：任何架构决策、需求变更、部署变更都必须追加到本文件，不得覆盖历史结论。

## 1. 项目概览

| 项 | 内容 |
|---|---|
| 项目名 | LMonitorServer（Multi-Server Monitor，多服务器监控系统） |
| 定位 | 全新项目，替换 euler-pc 上旧的单页监控 demo |
| 代码根目录（规划） | `/opt/lmonitorserver` |
| 文档目录 | 本地仓库 `lmonitorserver/docs/` |
| 服务端主机 | euler-pc，openEuler 24.03 (LTS-SP3)，IP `192.0.2.10`，8 核 Cortex-A53 / 16GB |
| 访问方式 | nginx HTTPS 反代 FastAPI（Uvicorn 仅监听 127.0.0.1） |
| 当前状态 | 项目完成：M0～M5 全部交付并通过门禁，PRD 验收 8/8，结论「可交付」（见 acceptance.md） |

## 1.1 当前部署实况（截至 M2）

| 项 | 实际值 |
|---|---|
| 旧系统 | 已备份到 `/opt/lmonitorserver/backup/legacy-20261211-1953.tar.gz`（19K，14 个条目），服务与目录已删除 |
| 应用目录 | `/opt/lmonitorserver/app`（代码）、`/opt/lmonitorserver/venv`（FastAPI 0.167.0 + Uvicorn 0.56.0） |
| 运行身份 | 系统用户 `lmonitorserver`，`lmonitorserver.service` 已 enable + active |
| 监听 | 127.0.0.1:8080（Uvicorn），nginx 443 全量反代 |
| 数据库 | `/opt/lmonitorserver/data/lmonitorserver.db`，表：users/servers/metrics_raw/metrics_agg/procs_raw/heartbeats/settings |
| 初始化管理员 | 用户名 `admin`，密码由 CLI 随机生成（不在文档留存），重置命令见下 |
| 依赖安装 | 直连 PyPI 超时，改用清华镜像 `-i https://pypi.tuna.tsinghua.edu.cn/simple` |

管理员运维命令：
```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli create-admin --username admin'
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli set-password --username admin --password <新密码>'
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli init-db'
```

## 2. 需求澄清结论（决策记录）

| 编号 | 问题 | 结论 | 影响面 |
|---|---|---|---|
| D-01 | 页面访问鉴权 | 账号密码登录：用户表 + 密码哈希 + Session Cookie，所有页面与 API 均需登录 | 用户表、登录页、会话中间件 |
| D-02 | 监控数据范围 | 实时 + 历史双模式：主页面只看实时；历史为扩展能力，点按钮按时间段查询；覆盖 CPU/内存/网速上下行/心跳/进程 | 指标表、聚合表、历史查询页 |
| D-03 | 数据库 | SQLite（WAL 模式），零运维；后续可迁移 PostgreSQL | 数据访问层 |
| D-04 | 探针密钥 | 系统自动生成随机密钥，页面一键复制安装命令；密钥入库；前端不明文回显（仅创建/轮换时展示一次） | 密钥表字段、安装命令生成 |
| D-05 | 数据方向 | 探针主动上报 Push（X-Probe-Key 鉴权），服务端不做轮询 | ingest 接口、探针实现、心跳判定 |
| D-06 | 技术栈 | FastAPI + SQLite + 原生 HTML/CSS/JS（无构建步骤） | 全部实现 |
| D-07 | 采样与保留 | 5s 采样；原始数据保留 7 天；分钟聚合保留 90 天 | 清理任务、聚合任务、历史查询 |
| D-08 | 部署位置 | 清理 euler-pc 上旧项目与旧部署目录，新系统同机重建 | M0 清理清单、nginx 站点 |
| D-09 | 鸿蒙探针 | 本期不接入鸿蒙探针，仅允许登记服务器信息，页面标注"未接入探针" | 探针矩阵、状态展示 |

## 3. 关键约束

1. 服务端固定为 OpenEuler；探针需覆盖 OpenEuler、Ubuntu、macOS。鸿蒙仅登记不采集。
2. 所有探针必须密钥鉴权，无密钥一律 401；密钥不得出现在 URL 中（使用请求头 `X-Probe-Key`）。
3. 单页实时看板 + 独立服务器管理页（新窗口打开）+ 历史查询入口，三者共用一套登录会话。
4. 服务端不主动连接探针，全部为探针出站上报，适配 NAT/跨网环境。
5. 单机 SQLite 需支撑 ≤200 台服务器 × 5s 采样（约 40 行/秒写入），必须开启 WAL。
6. 前端零构建：静态文件由 FastAPI 托管，nginx 负责 TLS 与反代。
7. 旧系统（现有单页 demo、采集端、探针目录）在 M0 统一下线删除，不做共存。

## 4. 术语表

| 术语 | 含义 |
|---|---|
| 探针（Probe） | 部署在被监控服务器上的采集程序，定时 Push 指标 |
| 上报（Ingest） | 探针向服务端提交指标的行为，接口 `POST /api/ingest` |
| 实时视图 | 页面每 2 秒刷新展示的最新快照，不查历史表 |
| 历史视图 | 按时间段从原始/聚合表查询曲线，含进程历史 |
| 离线判定 | 超过 3 个采样周期（15s）未收到上报即标记离线 |
| 聚合表 | 分钟级均值/极值表，用于 90 天长期查询 |

## 5. 规划中的目录结构

```
/opt/lmonitorserver/
├── app/                 # FastAPI 应用
│   ├── main.py
│   ├── models.py        # SQLAlchemy / 原生 SQL 模型
│   ├── auth.py          # 登录、会话、密码哈希
│   ├── ingest.py        # 上报接口与密钥校验
│   ├── servers.py       # 服务器 CRUD、密钥轮换
│   ├── history.py       # 历史查询
│   ├── jobs.py          # 离线检测、聚合、清理
│   └── static/          # 原生前端（login / dashboard / servers / history）
├── probes/
│   ├── linux/           # OpenEuler + Ubuntu 通用探针与安装脚本
│   └── macos/           # macOS 探针与 launchd 安装脚本
├── data/lmonitorserver.db        # SQLite（WAL）
├── venv/
└── logs/
```

## 6. 旧系统清理清单（M0 执行，需用户确认后操作）

| 目标 | 说明 |
|---|---|
| `/opt/euler-probe/` | 旧探针目录（linux、macos、harmony 子目录） |
| `/usr/local/bin/euler-probe.py` | 旧 Linux 探针 |
| `/etc/systemd/system/euler-probe.service` | 旧 Linux 探针服务 |
| `/usr/local/bin/euler-stats-api.py` | 旧采集端 |
| `/etc/systemd/system/euler-stats-api.service` | 旧采集端服务 |
| `/etc/systemd/system/euler-status-page.*` | 旧静态页定时任务（如仍存在） |
| `/usr/share/nginx/html/index.html` | 旧单页看板 |
| `/var/lib/euler-stats/targets.json` | 旧目标列表（先导出备份） |
| `/etc/nginx/nginx.conf` | 旧站点配置（先备份，再换新站点） |

## 7. 风险与待办

| 风险 | 说明 | 应对 |
|---|---|---|
| SQLite 写放大 | 200 台 × 5s 采样，历史表增长快 | WAL + 批量写入 + 分钟聚合 + 保留策略 |
| 旧系统清理不可逆 | 删除目录与服务后无法回滚 | 清理前打包备份到 `/opt/lmonitorserver/backup/` |
| 鸿蒙指标缺口 | 本期不接入 | 页面展示"未接入探针"，预留 `type=harmonyos` |
| 自签证书告警 | 无公网域名 | 沿用自签证书，提供导入信任说明 |
| 密钥泄露 | 明文只展示一次 | 库中存 SHA-256 哈希，支持轮换并记录审计 |

## 8. 变更记录

| 日期 | 变更 | 记录人 |
|---|---|---|
| 2026-12-11 | 完成 9 项需求澄清，产出 memory / prd / architecture / milestones / agents 文档 | 架构负责人 |
| 2026-12-11 | M0 完成：旧系统备份并清理（legacy-20261211-1953.tar.gz），旧服务全部 inactive/disabled | 架构负责人 |
| 2026-12-11 | M1 完成：FastAPI 骨架 + SQLite 建表 + 登录/会话/锁定 + nginx 443 反代，8 项验收检查全部通过 | 架构负责人 |
| 2026-12-11 | M2 完成：服务器 CRUD + 密钥生成/轮换 + 安装命令 + 管理页，22 项接口用例全部 PASS；修复管理页底部白条（`html{background:#070b12}`） | 架构负责人 |
| 2026-12-11 | 契约增补（M3）：新增 `server_meta` 表、`/api/live/{id}/pulse`、`/install/*` 公开下载路由、上报 1s 去重 429、服务端时间落库；安装命令改为 `curl -fsSk`（自签证书必须跳过校验） | 架构负责人 |
| 2026-12-11 | M3 完成：ingest 上报 + 实时三接口 + Linux/macOS 探针 + 实时看板，26 项验收全通过；euler-pc 已实装 Linux 探针（5s 上报，systemd 守护）。修复 3 处：探针 `PROC_NET` 未定义崩溃、删除服务器漏清 `server_meta`、安装命令缺 `-k` | 架构负责人 |
| 2026-12-11 | M4 完成：历史查询（raw/agg 双源、降采样、进程回溯）+ 后台任务（分钟聚合、7/90 天清理、每日备份、任务状态）+ 历史页，20 项验收全通过；修复进程表 PID 列截断 | 架构负责人 |
| 2026-12-12 | M5 完成：nginx 定稿（限流/gzip/缓存/安全头）、备份还原演练、主机重启自恢复验证、使用手册与部署手册、验收报告；18 项核查通过，PRD 8 条全通过。新增文档 usage.md / deploy.md / acceptance.md | 架构负责人 |
| 2026-12-12 | 交付前收尾：管理员初始密码已重置（不落文档）；macOS 探针在 MacBook Pro（macOS 26.7.3）真机安装并验证上报成功，看板出现第二台在线主机 | 架构负责人 |
| 2026-12-12 | v1.1 界面改版 + Windows 探针：服务器类型扩为 7 类（新增 centos/windows/android，旧库 CHECK 约束幂等迁移）；看板卡片改单列、移除 CPU/内存/网速、新增心跳指示灯、左右分栏可拖拽；新增 `/help` 帮助页（按类型独立下载）；Windows 探针（PowerShell 5.1 + 计划任务）上线，计划任务命令行不含密钥 | 架构负责人 |
| 2026-12-12 | v1.2 详情区增强：`server_meta` 增 `cpu_model/cpu_vendor/cpu_arch`（幂等 ALTER）；三平台探针上报 CPU 厂家与架构；详情区新增网络上下行双折线、扩展信息六项；心跳灯间隔改为跟随实测上报间隔；缓存策略改为 HTML `no-cache` + assets 300s + `?v=` 版本号（解决升级后仍显示旧页面）。里程碑 M5.2 记录在案 | 架构负责人 |
| 2026-12-12 | 交付打包：产出**完全离线**安装包 `dist/lmonitorserver-1.2.0-offline.tar.gz`（80 个文件，18 MB），内置 aarch64/x86_64 两套 wheel（各 20 个），配 `install.sh`（一键安装/升级）与 README（含 IP 配置详解）。服务端新增 `LMONITORSERVER_PUBLIC_BASE` 环境变量以支持新环境地址可配。已在 euler-pc 用 `--upgrade` 模式实跑安装脚本验证通过（数据/账号保留、健康检查 OK） | 架构负责人 |
| 2026-12-12 | 打包修正（v1.3.0）：原包仍假设系统有 nginx/pip/venv/openssl，不符合「完全离线」。改为**只依赖系统自带 python3（3.9+，含 sqlite3）**：wheel 直接解包到 `vendor/`（不调 pip）、证书用内置 `cryptography` 生成（不依赖 openssl 命令）、无 nginx 时应用自带 TLS 直连 443 并由应用层限流/gzip/80 跳转兜底；新增 `bin/lmonitorserver-cli` 运维包装。双架构 wheel 各 23 个。已在 euler-pc 验证：vendor 离线导入、Python 生成证书、直连 TLS（8443）健康检查/gzip/301 跳转均通过、应用层限流 60 通过 + 140 拒绝、`--upgrade` 全流程安装成功 | 架构负责人 |
| 2026-12-12 | 离线安装实测（重置后的干净 euler-pc，openEuler 24.03 aarch64，无 nginx/pip/venv）：用 nft 拦截出站 80/443/53 后，单包 **8 秒**安装成功，直连 TLS 模式下登录/新增服务器/探针安装上报/看板指标/限流/重启自恢复全部通过。修复 3 处：init-db 以 root 执行导致数据库只读（改为以 lmonitorserver 用户执行并 chown）、gen_cert 打印 SAN 抛 TypeError、重复安装管理员已存在导致中断。报告见 `docs/install-test-report.md` | 架构负责人 |
| 2026-12-17 | 新增 `docs/backlog.md`（待完成项与日程计划记录，14 项：验证缺口 A1–A4 / 功能运维遗留 B5–B11 / 打包与文档收尾 C12–C14），统一状态机供随时读取与标记 | 架构负责人 |
| 2026-12-17 | 交付方式扩展为 Docker：新增 `Dockerfile`、`docker-compose.yml`、`.dockerignore`、`.env.example`、`docker/entrypoint.sh`、`docker/install.sh`、`docker/build-offline.sh`、`docker/README.md` 与根级 `wheels/`。形态为单容器应用直连 TLS 443（80 自动 301），基础镜像 `python:3.11-slim-bookworm`，依赖仍用内置 wheel 解包到 vendor（不调 pip、构建期不联网），容器入口以 root 修正挂载目录属主后降权 `lmonitorserver`(uid 10001) 运行；数据以宿主机目录 `./lmonitorserver/{data,logs,backup,ssl}` 持久化并支持 `--migrate-db` 从旧裸机库迁移；交付同时支持源码构建与 `docker save` 离线镜像 tar。最初因本机无 Docker 且 euler-pc SSH 不可达未验证，登记 `docs/backlog.md` C15 | 架构负责人 |
| 2026-12-17 | Docker 环境就绪与离线交付实测（C15 完成）：euler-pc 安装静态 Docker 28.5.2 + compose v5.8.1 + buildx 0.39.1（daemon 保留 vfs，镜像拉取走国内 mirror）；执行 `docker/build-offline.sh --platform linux/arm64` 产出 `dist/lmonitorserver-1.3.0-docker-offline.tar.gz`（sha256 `2a393d17…72d726`，后因补充 amd64 构建文档重打为 `21b2c693…c8c325`，108MB，内含镜像 tar `e311411d…be6806`）。在 euler-pc 以 8443/8080 端口、独立数据目录实测：首次安装/健康检查、登录、未登录 401、建服务器与安装命令、无/错密钥 401、正确上报 200、实时详含 Top5 与 CPU 扩展信息、历史 CPU、三后台任务、自动备份落盘、页面与静态资源、降权 uid 10001、`--upgrade` 保留数据、`docker restart` 自恢复、`--migrate-db` 迁移生产库快照（1/1/18215/91075 行一致、integrity ok）全部通过。测试中发现并修复：非 443 端口时应用内 80→301 跳转 Location 误用 HTTP 端口 → `app/main.py` 增加 `LMONITORSERVER_PUBLIC_HTTPS_PORT`，`docker-compose.yml` 传入映射端口，`packaging/install.sh` direct 模式同步设置；同步更新 `dist/lmonitorserver-1.3.0-offline` 并去除 AppleDouble 重打（新 sha256 `2717e914…eea374`）。遗留：amd64 镜像待在 x86_64 构建机产出；生产仍运行裸机版未切换。详见 `docs/acceptance.md` §11 | 架构负责人 |
| 2026-12-17 | 交付文档补充 amd64 镜像构建说明：`docker/README.md` 新增 §11.2（方式 A x86_64 原生构建 / 方式 B arm64 主机 QEMU binfmt 交叉构建、基础镜像准备与离线导入、手动等价命令、合入现有交付包与目标机校验步骤），§1 明确当前交付包仅内置 arm64 镜像及 install.sh 按 `uname -m` 自动匹配机制；`docs/acceptance.md` §11、`docs/backlog.md` C16 同步引用 | 架构负责人 |
| 2026-12-17 | 里程碑归档：Docker 容器化交付记为 M5.4（v1.3.0-docker 已完成），详见 `docs/milestones.md` 总览与 `docs/agents.md` §10 核查记录；随后启动新版本特性「服务器状态总览」 | 架构负责人 |
| 2026-12-17 | 新版本 v1.4.0「服务器状态总览」（M6）：新增独立页面 `app/static/overview.html` + `overview.js`（一屏大屏式：8 项 KPI、状态分布环形图、类型分布、离线/异常清单、全部服务器卡片网格、选中详情含指标/扩展信息/近 60s 心跳/近 10min 网络双线/Top5 进程）；`app/main.py` 注册 `/overview` 路由与 PAGES、FastAPI version=1.4.0；看板/历史/帮助/服务器管理顶部菜单加入「状态总览」入口，帮助页补充说明；仅复用既有 API，无新增后端契约。实测（euler-pc Docker 1.4.0，8443/8080，9 台四类状态模拟数据）：KPI/分布/卡片网格/详情/心跳与网络趋势/Top5 全通过，1366×768 与 1600×900 无整页滚动与详情溢出；修复心跳图初载缺历史问题（预载 metric=hb 近 60s）。同步更新 `docs/prd.md`（FR-C1/C11、页面清单、验收项）、`docs/architecture.md`（§9.2、§11.8）、`docs/milestones.md`（M6）、`docs/acceptance.md` §12 | 架构负责人 |
| 2026-12-17 | v1.4.0 交付物重建：版本统一 1.4.0（`packaging/VERSION`、Docker 默认镜像 `lmonitorserver:1.4.0`、README 示例）；euler-pc 重建 Docker 离线包 `dist/lmonitorserver-1.4.0-docker-offline.tar.gz`（sha256 `39c0b0d4…f7baa2`，108MB，内含 arm64 镜像 `56b3a9ce…9acf536` 83MB）；本地重建裸机离线包 `dist/lmonitorserver-1.4.0-offline.tar.gz`（doc↔sha 见同目录 .sha256，双架构 wheels 与 1.3.0 相同）；euler-pc 测试容器与测试数据已清理，生产 443 裸机 1.3.0 保持运行未中断 | 架构负责人 |
| 2026-12-17 | v1.4.0 回归测试 35/35 PASS（arm64 Docker 干净部署，覆盖鉴权/总览页与菜单/五类状态/上传鉴权/实时与详情/历史与进程/pulse/任务/HTTP 301/密钥轮换/删除 404）；随后在 euler-pc 以 `tonistiigi/binfmt`（经 docker.m.daocloud.io 镜像）注册 qemu-x86_64，按 docker/README §11.2 方式 B 交叉构建 `lmonitorserver:1.4.0` amd64 镜像并导出 `lmonitorserver-1.4.0-linux-amd64.tar.gz`（sha256 `d309cdc4…afd9075d`，84MB）。在 QEMU 模拟下以 `install.sh --image-tar` 全新安装健康通过、模拟 amd64 容器跑完整冒烟 35/35 PASS；为兼容低速/模拟环境将 compose healthcheck timeout 5s→12s、retries 3→4，install.sh 健康等待 40s→90s。用 `--platform linux/amd64,linux/arm64 --skip-build` 合并双架构交付包 `dist/lmonitorserver-1.4.0-docker-offline.tar.gz`（sha256 `f0102ab7…59bf9add`，含 amd64+arm64 及 sha256sums）。遗留：原生 x86_64 实测与生产 443/80 上线验收（C17）。详见 `docs/acceptance.md` §13 | 架构负责人 |
| 2026-12-17 | 生产切换 Docker（C17 完成）：euler-pc 原 443/80 裸机 v1.3.0 → Docker v1.4.0（默认 443/80）。切换前在线快照 `/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-docker.db`（sha256 `62c69bf2…b0acc638`，users/servers/server_meta/settings=1、metrics_raw=18803、procs_raw=94015、heartbeats=18803，integrity ok）与裸机全量 tar（`opt-lmonitorserver-baremetal-20261217.tar.gz`，sha256 `d182a2e5…c2a7d`）留存，`/opt/lmonitorserver` 未删；停并禁用 `lmonitorserver.service`，解压双架构包至 `/opt/lmonitorserver-docker/lmonitorserver-1.4.0-docker-offline`，执行 `install.sh --ip 192.0.2.10 --state-dir /opt/lmonitorserver-docker/state --migrate-db <snapshot>`（沿用原 admin）。验证：容器 healthy、443/80 docker-proxy 监听、旧探针无需重装 0–4s 恢复上报、外网 HTTPS health 200/HTTP 301 正确、未登录 /overview 303、临时管理员登录后 /、/overview、/history、/servers、/help、/api/live(online)、详情 Top5、history cpu、pulse 均正常（验证后已删临时用户与清理）、自动备份生成 state/backup/lmonitorserver-20261217.db、`docker restart` 自恢复；旧 lmonitorserver.service inactive+disabled，监控探针与 docker active。备注：本机遗留 macOS 测试探针（198.51.100.77）以失效密钥上报 401，切换前既有、不影响生产。详见 `docs/acceptance.md` §14 | 架构负责人 |
| 2026-12-17 | 交付文档补强：新增仓库根 `README.md`（项目概览、双形态快速开始与运行命令、必须操作说明、文档索引）；`docker/README.md` 与 `packaging/README.md` 顶部新增 §0「运行命令与必须操作说明」（校验包/端口与权限/--ip 要求/安装后验证/管理员密码/探针与密钥轮换/数据持久化与备份/升级方式/安全证书 + 启动停止重启状态日志 CLI 备份升级卸载命令速查）；重新组装双架构 Docker 离线包（sha256 `f0102ab7…59bf9add`）并同步生产安装目录 README；裸机离线包同步新 README 与文档（sha256 见同名 .sha256） | 架构负责人 |
| 2026-12-17 | v1.5.0 总览页改版与服务器角色标签（M8 完成）：`overview.html/js` 重写——行式服务器清单（服务器名/IP·类型/CPU/内存/上传/下载/运行时长/负载）、详情标题「服务器详情（已选中 名称 IP）」、心跳改 Canvas 折线（近60s 每5s 次数）、右下在线服务器 Top3 CPU DOM 分段柱状图（一柱一机三段比例、点击切换）、异常清单显示离线时长（每秒递增）、顶部 KPI 改为平均下行+平均上行+最高占用进程（平局取 servers.id 首个）；新增 `app/overview.py` `GET /api/overview/top-procs`（需登录、在线判定同 live、最新快照 Top3、按 id 升序）；`servers.roles` 列幂等迁移（db.py `_migrate_server_roles` 先于类型重建）、`/api/servers` 增改校验 roles 并返回数组、`live` 卡片含 roles；servers.html 增加角色多选与列表徽标；版本统一 1.5.0；`docker/install.sh --upgrade` 修复跨目录升级容器名冲突（先移除同名旧容器）。测试：隔离容器 API/页面自动化全 PASS（8 台四类状态含角色，top-procs 仅在线 5、排序 Top3、最高进程 redis-server 55.0%）；无头 Chrome 1600×900/1366×768 实测布局无整页滚动、折线/柱状图/切换/离线时长递增正常，修复最高进程卡片与名称列截断；生产 euler-pc 升级前快照 `lmonitorserver-20261217-before-1.5.db`（sha256 `a35c56e3…927851bcc`），升级 1.5.0 成功（roles 列补齐、旧服务器与探针保留、临时校验账号已删）；双架构 Docker 与裸机 1.5.0 包重建（sha 见 dist/.sha256）；详见 `docs/acceptance.md` §15 | 架构负责人 |
| 2026-12-17 | 交付文档补强（amd64 构建说明）：`docker/README.md` §11.2 补充本次 v1.5.0 实际构建记录（§11.2.1：源码同步→binfmt 注册→`--platform linux/amd64` 基础镜像→先 arm64 原生后 amd64 QEMU 构建→`--skip-build` 合并→架构/sha/运行时校验命令，注意同 tag `lmonitorserver:1.5.0` 串行构建并恢复本机架构 tag）、§11.2.2 常见问题表；根 `README.md`「构建与出包」补充 amd64 构建入口与产物核对命令；`acceptance.md` 新增 §15.5 记录 amd64 1.5.0 验证（`docker image inspect=amd64/linux`、QEMU 下 `runtime: x86_64 fastapi 0.167.0`、服务 `/api/health` 200 version 1.5.0，临时容器/目录已清理，arm64 tag 已恢复、生产 healthy）；重打双架构 Docker 包与裸机 1.5.0 包（sha 见 dist/.sha256）并同步生产安装目录 README | 架构负责人 |
| 2026-12-17 | 最终交付包目标机安装验证（`acceptance.md` §16）：将最终 `lmonitorserver-1.5.0-docker-offline.tar.gz` 拷至 euler-pc 校验 sha/102 条目/无双份文件/双架构镜像与 wheel、全新 `install.sh` 默认 443/80 安装（自定义 state 与 admin 密码）成功；容器 healthy、uid 10001、HTTPS health 200/HTTP 301、状态文件属主 10001；功能自动化（4 台四类状态含 roles、top-procs 2 台 Top3、最高 mysqld 42.5%、详情/历史/角色更新）与 `docker restart` 持久化验证通过；验证后 compose down 清理，于生产目录 `install.sh --upgrade` 恢复生产（数据目录 `/opt/lmonitorserver-docker/state` 未改动），生产 `healthy`、原 `euler-pc-offline` 与探针 2s 续报、仅 admin、临时账号已删；发现同 basename 目录 compose 项目名复用行为并记录至 `docker/README.md` §11.2.2；重打 Docker 与裸机 1.5.0 包并同步生产 docs/README（sha 见 dist/.sha256） | 架构负责人 |
| 2026-12-17 | 交付文档再次补强 amd64 构建说明：`docker/README.md` §11.2 新增构建前检查（wheel 数量一致/Dockerfile TARGETARCH/构建机与磁盘/基础镜像）、完全离线构建机准备（基础镜像 tar 与 binfmt 镜像离线导入）、镜像 tar 不加载直接核对架构、独立端口 amd64 冒烟命令、构建后收尾，并修正验证命令必须加 `--entrypoint python3`（否则默认 ENTRYPOINT 会启动服务阻塞）；`packaging/README.md` 新增 §12 Docker 离线交付与 amd64 构建摘要（原项目文档顺延 §13）；`docs/deploy.md` 追加 §10 附录 Docker 交付与 amd64 构建命令摘要；重打 Docker 与裸机 1.5.0 包并同步生产 README/docs（sha 见 dist/.sha256） | 架构负责人 |
| 2026-12-17 | v1.6.0 服务器 IP 正/反链图（M9 完成）：策略选定「服务器间真实连接图」；探针新增 `connections` 采集（Linux `ss -Htn`/回退 netstat、macOS `netstat -an -p tcp`、Windows `Get-NetTCPConnection`，方向按本机端口是否 LISTEN 判定 in/out，环回/自身/链路本地/组播过滤，聚合前 100 对端）；后端 `conns` 快照表 + ingest 校验/事务替换（旧探针缺省保留、空数组清空、非法 direction 400、删除服务器清理）+ `GET /api/overview/links`（在线服务器贡献边、正向 source=服务器→peer、反向 source=peer→服务器、按对合并 forward/reverse、外部对端 Top16、节点含全部服务器）；前端共享 Canvas `linkgraph.js`（确定性力导布局缓存、状态色节点+名称/IP、外部节点、正向青/反向紫/双向绿、全部/正向/反向筛选、悬停 tooltip、点击节点选中、ResizeObserver），总览中间下部 `.p-links`(214px)+看板底部 `.linkpanel`(186px)，2s 轮询静默降级；版本统一 1.6.0；帮助页更新。测试：后端隔离容器全过（双向合并、旧探针兼容、环回过滤、Top16、删除清理、非法 400）；Linux/macOS 探针 dry-run；真实 Linux 探针上报生成链路；Edge 无头浏览器 1600/1366 总览与看板（筛选 4/3/2、tooltip、节点点击切换详情、无溢出）。生产升级：备份 `lmonitorserver-20261217-before-1.6.db`（sha256 `c822a9fc…b6b8d54c2`）；`/opt/lmonitorserver-docker/lmonitorserver-1.6.0-docker-offline` `install.sh --upgrade` 成功；生产探针替换为 v1.6 脚本并重启，实测 `conns` 入库 SSH 入站；容器 healthy 1.6.0、页面/接口校验后删临时账号；双架构 Docker 与裸机 1.6.0 包重建并同步生产 docs（sha 见 dist/.sha256） | 架构负责人 |
| 2026-12-17 | v1.6.1 Windows 安装命令 TLS1.2 修复（M10）：用户 Windows PowerShell 执行 iwr 下载 `/install/windows.ps1` 报「基础连接已经关闭: 发送时发生错误」，根因为 PS5.1 默认 TLS1.0 而 Nginx 仅 TLS1.2/1.3（openssl 实测 TLS1.2/1.3 正常）；`servers.py` 生成命令与 `help.js` 帮助页命令加 `$ErrorActionPreference='Stop'` + `try { SecurityProtocol=Tls12 } catch {}`，帮助页保持 `-ExecutionPolicy Bypass -File`；`install.ps1` 示例同步；`help.html` 缓存版本 `20261217a`；版本/镜像/包升至 1.6.1。测试：生产 `/assets/help.js` 与 `/install/windows.ps1` 均含 Tls12；新建临时 Windows 服务器的 `install_cmd` 校验含 Tls12/ErrorStop/Bypass 后删除；生产升级前备份 `lmonitorserver-20261217-before-1.6.1.db`（sha256 `a5082f49…8ea345a2`，servers=2 保留用户新增 os-windows）；`install.sh --upgrade` 成功，容器 1.6.1 healthy，最终 servers=2/users=admin/integrity ok；双架构 Docker 与裸机 1.6.1 包重建并同步生产 docs | 架构负责人 |
| 2026-12-17 | v1.6.2 「增加服务器」Windows 命令直接粘贴修正（M11）：v1.6.1 的 `_install_cmd("windows")` 外层包了 `powershell -Command "..."`，粘贴到 PowerShell 时外层会先展开双引号内 `$ErrorActionPreference`/`$env:TEMP` 导致 `Continue='Stop'` 语法错误；改为直接可粘贴的语句链（`ErrorActionPreference='Stop'; Tls12; 证书回调; iwr 下载; powershell -NoProfile -ExecutionPolicy Bypass -File 执行安装脚本`），与 help.js 模板一致；help.html FAQ 补 TLS1.2；版本 1.6.2。生产备份 `lmonitorserver-20261217-before-1.6.2.db` 后升级 1.6.2；临时 Windows 服务器 API 实测 `install_cmd` 以 `$ErrorActionPreference` 开头、无外层包装、含 Tls12/Bypass，删除临时服务器与临时管理员，最终保留 servers=2/users=admin/integrity ok；双架构 Docker 与裸机 1.6.2 包重建 | 架构负责人 |
| 2026-12-17 | v1.6.3 Windows 证书回调无 Runspace 修复（M12）：用户诊断 OS Win10 Enterprise 26200 / PS 5.1，TLS12 设置成功且 TCP443 OK，但 iwr 报基础连接关闭，内层异常「此线程中没有可用于运行脚本的运行空间…脚本块为: $true」；根因为 PowerShell 脚本块 `{$true}` 作为 ServicePointManager.ServerCertificateValidationCallback 由 .NET TLS 线程调用时无 Runspace；将服务器管理生成命令（servers.py）、help.js、help.html FAQ、install.ps1（下载探针与示例）、lmonitorserver-probe.ps1 `Initialize-Http` 全部改为 Add-Type 编译纯 .NET `ICertificatePolicy` 实现 `LMonitorServerTrustAllCerts` + `ServicePointManager.CertificatePolicy`，保留显式 TLS1.2；粘贴命令用 `& { ... }` 包裹避免 `$ErrorActionPreference='Stop'` 污染用户会话；help.js 缓存版本 `20261217b`，版本 1.6.3。生产备份 `lmonitorserver-20261217-before-1.6.3.db` 后升级 1.6.3，核验生成命令含 `LMonitorServerTrustAllCerts`/`CertificatePolicy`、无脚本块回调与外层包装，清理临时管理员/服务器，最终保留 2 台服务器与 admin、integrity ok；双架构 Docker 与裸机 1.6.3 包重建并同步生产 docs | 架构负责人 |
| 2026-12-17 | v1.7.0 全局顶部错误日志采集框（M13）：经问答确认放在所有登录页面顶部默认折叠浮层、保存到服务器数据库并展示历史列表、OS 下拉常用子集（Windows/OpenEuler/Ubuntu/CentOS/macOS/其他）、复制错误信息仅复制错误信息文本。实现：db.py 新增 `error_logs` 表（id/os_type/stage/message/created_by/created_at + 索引）；新增 `app/error_logs.py` `/api/error-logs` GET（最新 200 条+total）/POST（白名单、阶段≤300、错误信息≤20000、登录鉴权）/DELETE（404），main.py 注册；新增共享 `app/static/errorlog.js` 自动注入 `.bar` 后，折叠条计数、展开表单（OS下拉/阶段/错误信息/保存/复制错误信息）、历史列表（时间/徽标/阶段/正文，逐条复制错误信息与删除）、clipboard+execCommand 降级、textContent 防 XSS、Esc 关闭；五个页面引入 `errorlog.js?v=1.7.0`，版本升至 1.7.0。测试：隔离容器接口全部通过；Edge 无头浏览器五页注入/折叠/展开/校验/保存/清空/历史/复制精确一致/刷新持久化/删除/Esc/1366×768 无溢出均通过并截图复核。生产备份 `lmonitorserver-20261217-before-1.7.0.db` 后升级 1.7.0，核验接口与五页静态资源、清理临时账号与测试日志、清理测试容器；双架构 Docker 与裸机 1.7.0 包重建并同步生产 docs | 架构负责人 |
| 2026-12-17 | v1.7.1 错误日志采集框增强（M14）：按问答确认错误时间采用「自动记录保存时间」——表单新增只读字段「错误时间（保存时自动记录）」每秒显示当前时间，保存时服务端写 `created_at`，历史记录显示「错误时间：…」；错误信息文本域加大为 rows=12/min-height:320px/可拖拽/maxLength=20000（满足 4000 字以上），面板 max-height 升至 min(86vh,720px)；复制更正为「复制全部信息」（错误时间+操作系统类型+执行阶段描述+错误信息），表单与历史记录按钮均生效；版本 1.7.1。隔离容器接口回归通过；Edge 无头浏览器验证只读错误时间、320px 文本框、表单/历史复制四字段文本与剪贴板精确一致、刷新/删除/1366 无溢出；生产备份 `lmonitorserver-20261217-before-1.7.1.db` 后升级 1.7.1 并核验、清理临时账号与测试日志；双架构 Docker 与裸机 1.7.1 包重建 | 架构负责人 |
| 2026-12-17 | v0.0.9 Windows 旧会话证书回调残留修复（M15）：用户在同一 PS 会话执行 v1.7.1 命令仍报 iwr 基础连接关闭（字符 519），根因为旧版命令写入的进程级静态属性 `ServicePointManager.ServerCertificateValidationCallback={$true}` 残留且优先级高于 `CertificatePolicy`，再次在 TLS 线程触发无 Runspace 错误；在 servers.py 生成命令、help.js、install.ps1（示例+下载块）、lmonitorserver-probe.ps1 Initialize-Http 设置 CertificatePolicy 前统一加 `[Net.ServicePointManager]::ServerCertificateValidationCallback = $null;`，help.html FAQ 提示新开窗口，help.js?v=20261217c，版本 0.0.9；生产备份 `lmonitorserver-20261217-before-0.0.9.db` 后升级 0.0.9 并核验命令/脚本含清空回调，清理临时数据；双架构 Docker 与裸机 0.0.9 包重建 | 架构负责人 |
| 2026-12-17 | v0.0.9 交付冻结（M16）：按用户要求全量改名为 LMonitorServer/lmonitorserver（目录最后改），版本号 0.0.9，冻结版本日期 2026-12-17 22:36:16 +0800（packaging/VERSION_DATE、app/main.py VERSION_DATE、/api/health version_date）；清理 dist 旧交付物、`.screenshots`、`__pycache__`、`.pyc`、`.DS_Store`；更新所有文件名（deploy/lmonitorserver.service、probes/*/lmonitorserver-probe.*）、环境变量 LMONITORSERVER_*、路径/服务/容器/镜像/Cookie/localStorage/证书/包名；裸机 install.sh 增加 runuser 回退与 useradd -U，适配全新 OpenEuler 24.03（Python 3.11），packaging/README 更新兼容性说明与冻结日期；重建离线交付包 | 架构负责人 |
| 2026-12-17 | v0.0.9 交付收尾（M17，详见 `docs/acceptance.md` §24）：euler-pc 恢复后注册 `qemu-x86_64` binfmt，arm64 原生 + amd64 QEMU 交叉构建 `lmonitorserver:0.0.9` 双架构镜像并合并 Docker 离线包（`dist/lmonitorserver-0.0.9-docker-offline.tar.gz`，199,717,892 B，sha256 `daa17994…a341e0`；内含 arm64 `39312ad5…5a82`、amd64 `cd769aed…9138`）；两架构 `docker run --entrypoint python3` 导入验证通过（x86_64 / aarch64 fastapi 0.167.0）并恢复本机 tag 为 arm64。裸机离线包 `lmonitorserver-0.0.9-offline.tar.gz`（sha256 `fd56176d…5b5c1f43`）在 euler-pc 以独立路径 `/opt/lmonitorserver` + `--https-port 9443 --mode direct` 全新安装成功，健康检查 0.0.9、23 项接口/页面/上报/链路/历史/错误日志冒烟 ALL PASS，随后停服务删单元/目录/用户完成清理，生产容器全程 healthy。清理远端旧构建目录（`/root/msmon-build-1.5`～`1.13`、`/root/msmon-docker-build`、`/root/lmonitorserver-build-0.0.9` 及 `/tmp` 临时文件，约 6.8GB），保留生产备份。本地项目根目录 `msmon` 更名为 `LMonitorServer`。待确认：验收时生产容器实际为 `msmon:1.7.2`（无 before-0.0.9 备份），与 §23.3 所述 0.0.9 升级状态不一致，疑为网络恢复时环境回退 | 架构负责人 |
| 2026-12-17 | 生产环境统一升级到 lmonitorserver:0.0.9（M18，详见 `docs/acceptance.md` §25）：升级前在线备份 `/opt/lmonitorserver-docker/pre-upgrade-backup/msmon-20261217-before-0.0.9.db`（16,531,456 B，sha256 `3d181744…4362979`，integrity ok，users=1/servers=2/metrics_raw=22632/procs_raw=113160/error_logs=1）；停旧容器 `msmon`（`msmon:1.7.2`）并保留旧目录镜像回退；新建 `/opt/lmonitorserver-docker/state` 迁入快照（`data/lmonitorserver.db`+沿用 `secret.key`+`ssl/msmon.*`→`lmonitorserver.*` 沿用原证书）；执行 0.0.9 包 `install.sh --ip 192.0.2.10 --state-dir /opt/lmonitorserver-docker/state` 启动 `lmonitorserver:0.0.9` healthy、`/api/health` version 0.0.9、HTTP 301 正常；数据完整（users=1 admin、servers=2 均 online、error_logs=1 保留、历史与 conns 持续增长、integrity ok），旧探针 `msmon-probe.service` 零改动续报 200；临时管理员 `verify-009` 回归全部接口/页面/链路/历史/任务/错误日志/Windows 命令与 help.js 清空回调通过后删除；删除旧容器与上传临时包；按用户要求此前已删除 `/root/msmon-prod-backup` 下 9 个 `.db` 旧快照（保留裸机 tar 与 snapshot-counts.txt） | 架构负责人 |
| 2026-12-17 | v0.0.9 总览页改版与实时刷新修复（M19，详见 `docs/acceptance.md` §26）：①右侧详情紧凑化（4 指标瓦片 + 单行扩展信息）并重设图表弹性比例（`.hbbox` 8 / `.netbox` 11，最小 56/76px），1600×900 下心跳 132px、网络 181px，1366×768 下 77px/105px（原均 53px）；②「进程线程 Top3」改为「各服务器 Top 5」进程 CPU 饼图轮播：后端 `TOP_N=3→5`，底部通栏 `p-tops`（176px，跨中右两栏），每服务器一饼图，按宽度自适应 3–5 个/屏（1600 显示 5 个/3 页，1366 显示 4 个/4 页，底部图例 5 项），轮播间隔 10s/20s 可切换并记忆 localStorage，页码/自动翻页，点击饼图可选中服务器；③总览实时刷新修复：`liveTick` 三请求解耦（live 失败不阻塞其它、links/top-procs 各自降级），`linkGraph.setData` 容错移至 `renderAll` 之后，`pulseTick` 心跳状态变化立即触发 `liveTick` 联动刷新表格/KPI/详情/链路/饼图，`selectedStatus/syncDetailStatus` 统一状态源，详情 `.hb-dot.offline/no_key/not_instrumented` 显式配色，连接中断时 `body.stale` 停止在线白绿动画并弱化数据区、提示重试，修正总览页登出请求未带 POST（原 405）；④多服务器滚动：服务器清单/角色清单/离线清单原有滚动补强验证，正反链图新增 `.lg-scroll` 与胶片式单行布局（>6 服务器或 >12 节点时画布横向扩展，如 21 台+7 外部的画布 4020px 可横向滚动查看全部节点）并同步 tooltip 坐标；生产备份 `pre-upgrade-backup/lmonitorserver-20261217-before-overview-fix.db`（sha256 `25f3fb01…9b69d52`，integrity ok）后重建 arm64 镜像（sha256:e6efaaab…24b2，保留旧镜像 `lmonitorserver:0.0.9-before-overview-fix`）并 `docker compose up -d --force-recreate` 上线 healthy；填充 19 台压测服务器（在线 12、离线 3、未配置密钥 2 实际创建为离线、未接入 2，共 21 台；`/root/lmonitor-testdata/feeder.py` 每 5s 持续上报并回填 10 分钟指标/心跳历史，供滚动与轮播验收）；Edge 无头浏览器生产 1600×900/1366×768 实测无溢出、无 JS 异常、离线联动 0.5s、轮播/间隔切换/登出均通过，临时管理员与 staging/构建临时文件已清理。遗留：`dist/` 离线交付包未重新打包（本次仅重建生产 Docker 镜像），压测数据与 feeder 待用户验收后清理 | 架构负责人 |
| 2026-12-17 | v0.0.9 总览页二次优化（M20，详见 `docs/acceptance.md` §27）：①正反链图放大弹窗：保留悬停信息，点击主链图任意位置或面板「放大 ⤢」按钮打开 `#lgModal` 弹窗（默认 90vw×86vh，1600 下 1440×774），内置独立 `linkGraph` 实例镜像全部链路数据（每 2s 随 `/api/overview/links` 同步、过滤条件镜像主图、悬停 tooltip/点击节点选中均可用）；新增网格布局模式（高面板 viewH≥210 时节点按 150×96 槽位多行网格排布，28 节点在弹窗内一屏 1412×683 全部可见，无需滚动；矮面板仍为单行胶片横向滚动）；右下角 `#lgModalResize` 鼠标拖拽改变大小（最小 620×420，最大 96vw×94vh，实测 1440×774→1140×594 后画布 1101×540 自适应重排），Esc/遮罩/✕ 关闭；修复 tooltip 按 stage 视口尺寸夹取位置及沉浸式滚动画布下的坐标问题；②「各服务器 Top 5」饼图轮播沿用 M19 实现（后端 Top5、1600 5 个/页 3 页、1366 4 个/页 4 页、10s/20s 切换）并复核无回归；③离线/异常表格化：`.alert-wrap + table.alerttable` 四列（服务器/IP/状态/离线时长，sticky 表头、20px 紧凑行高、状态左边框色条、徽标缩窄、时长省略“已离线”前缀仅保留时长+title 全文），生产 8 行在 1600 下 220px 全部容纳、1366 下 158px 可见 8 行（改前 222/395 仅约 5 行）；④右侧网络速率高度继续加大：`.hbbox` flex 8→7、`.netbox` flex 11→16（min-height 56/104），生产实测 1600×900 心跳 132→96px、网络 181→217px，1366×768 心跳 77→56px、网络 105→125px；静态资源缓存版本升级 `?v=20261217e`，`help.html` 同步说明；先备份 DB（`pre-upgrade-backup/lmonitorserver-20261217-before-modal.db`，18,612,224B，integrity ok）并保留旧镜像 `lmonitorserver:0.0.9-before-modal`（e6efaaab909f），重建 arm64 镜像（新 sha256:9b1c848d8be2…318ca7）`docker compose up -d --force-recreate` 上线 healthy；Edge 生产 1600/1366 实测无溢出、无 JS 异常，临时管理员 verify-v2 已删除（users=1 admin），feeder 仍运行供验收。遗留仍为：`dist/` 离线交付包未重打、压测数据待用户验收后清理 | 架构负责人 |
- M21：修复正/反链图放大弹窗拖拽缩放后误关闭（仅右上角 ✕ 关闭），生产已上线（image babcf593c21e，20261217f）。
| 2026-12-17 | 用户确认验收并完成收尾（M22，详见 `docs/acceptance.md` §29）：停止 `/root/lmonitor-testdata/feeder.py` 并删除测试数据目录；清理前备份 `pre-upgrade-backup/lmonitorserver-20261217-before-testdata-cleanup.db`（20,283,392 B）；删除 19 台压测服务器（id 15–33）及 heartbeats/metrics_raw/metrics_agg/procs_raw/conns/server_meta 对应记录（6282/6282/387/22815/33/15 行），保留 euler-pc-offline、os-windows、admin 与 1 条真实错误日志；checkpoint+VACUUM 后 DB 15,507,456 B、integrity ok；重打离线交付包：`dist/lmonitorserver-0.0.9-docker-offline.tar.gz`（199,741,467 B，sha256 `c49e4c5b8d8bb8633430d68d5d1d0a0dd61c3172bd3145637bff65acf1f982cd`，arm64+amd64，106 条，无 AppleDouble）与 `dist/lmonitorserver-0.0.9-offline.tar.gz`（27,007,656 B，sha256 `6b289838f2b5b95cb29d710b09762cc72c0572f64b66a676547e37dcb36ac3f5`，109 条），校验和通过；构建后已将生产 `lmonitorserver:0.0.9` 标签恢复指向运行中的 arm64 镜像 babcf593c21e，容器 healthy，远端构建目录清理 | 架构负责人 |
