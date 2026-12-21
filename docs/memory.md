# LMonitorServer 项目记忆

> 架构、需求、部署决策追加于此，不覆盖历史结论。

## 1. 项目概览

| 项 | 内容 |
|---|---|
| 项目名 | LMonitorServer（Multi-Server Monitor，多服务器监控系统） |
| 代码根目录 | `/opt/lmonitorserver`；文档在 `docs/` |
| 服务端主机 | euler-pc，openEuler 24.03 (LTS-SP3)，IP `192.0.2.10`，8 核 Cortex-A53 / 16GB |
| 访问方式 | nginx HTTPS 反代 FastAPI（Uvicorn 仅监听 127.0.0.1:8080） |
| 当前状态 | M0～M5 交付，PRD 验收 8/8，结论「可交付」（`docs/acceptance.md`） |
| 当前版本 | 2.1.0（v2.0.0 为上一版本），冻结 2026-12-22 00:42:01 +0800 |

## 2. 部署实况

| 项 | 实际值 |
|---|---|
| 应用目录 | `/opt/lmonitorserver/app`（代码）、`/opt/lmonitorserver/venv`（FastAPI 0.167.0 + Uvicorn 0.56.0） |
| 运行身份 | 系统用户 `lmonitorserver`，`lmonitorserver.service` 已 enable + active |
| 数据库 | `/opt/lmonitorserver/data/lmonitorserver.db`；表 users/servers/metrics_raw/metrics_agg/procs_raw/heartbeats/settings |
| 管理员 | 用户名 `admin`，密码由 CLI 随机生成（不落文档） |

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli create-admin --username admin'
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli set-password --username admin --password <新密码>'
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli init-db'
```

## 3. 需求澄清结论

| 编号 | 结论 | 影响面 |
|---|---|---|
| D-01 | 账号密码登录：用户表 + 密码哈希 + Session Cookie，所有页面与 API 均需登录 | 用户表、登录页、会话中间件 |
| D-02 | 实时 + 历史双模式：主页只看实时；历史按时间段查询；覆盖 CPU/内存/网速上下行/心跳/进程 | 指标表、聚合表、历史页 |
| D-03 | SQLite（WAL 模式），零运维；后续可迁移 PostgreSQL | 数据访问层 |
| D-04 | 系统自动生成随机密钥，页面一键复制安装命令；密钥入库；前端不明文回显（仅创建/轮换时展示一次） | 密钥表、安装命令 |
| D-05 | 探针主动 Push（请求头 `X-Probe-Key` 鉴权），服务端不轮询 | ingest、探针、心跳判定 |
| D-06 | FastAPI + SQLite + 原生 HTML/CSS/JS（无构建步骤） | 全部实现 |
| D-07 | 5s 采样；raw 保留 7 天；分钟聚合保留 90 天 | 清理/聚合任务、历史查询 |
| D-08 | 清理 euler-pc 旧项目与旧部署目录，新系统同机重建 | M0 清单、nginx 站点 |
| D-09 | 本期不接入鸿蒙探针，仅登记服务器信息，页面标注「未接入探针」 | 探针矩阵、状态展示 |

## 4. 关键约束

1. 服务端固定 openEuler；探针覆盖 openEuler、Ubuntu、macOS，鸿蒙仅登记。
2. Python 3.11–3.14（需 sqlite3、ssl）；数据库仅 SQLite 单文件（WAL、`synchronous=NORMAL`、`busy_timeout=5000`），无 Redis/MQ。
3. 探针一律密钥鉴权，无密钥 401；密钥走请求头 `X-Probe-Key`，不得出现在 URL。
4. 保留期 raw 7 天 / agg 90 天，>7 天查询自动读聚合表。
5. `POST /api/ingest` 单事务写入 `metrics_raw` + `procs_raw`（Top5）+ `heartbeats` + `server_meta` UPSERT + `servers.last_seen`；上报限流每密钥 60 req/s（1s 内重复 429）。
6. 离线判定 15s（3 个采样周期），状态不落库，由读接口实时计算。
7. 单机 SQLite 支撑 ≤200 台 × 5s 采样（约 40 行/秒）；服务端不主动连探针，出站上报适配 NAT/跨网。
8. 前端零构建：`/assets` 映射 static 根并由 FastAPI 托管，nginx 负责 TLS 与反代。

## 5. 变更记录

| 日期 | 变更 | 结论 / 影响 |
|---|---|---|
| 2026-12-11 | M0 | 备份 `/opt/lmonitorserver/backup/legacy-20261211-1953.tar.gz` 后清理旧系统，旧服务 inactive/disabled |
| 2026-12-11 | M1 | 骨架 + 7 表 + 登录/会话/锁定 + nginx 443；未登录拦截、错误密码 5 次锁定 10 分钟、Cookie `HttpOnly/Secure/SameSite=Lax`；`python -m app.cli` 须在 `/opt/lmonitorserver` 执行；`/assets` 映射 static 根（CSS 不得放入 `static/assets/`） |
| 2026-12-11 | M2 | 服务器 CRUD + 密钥生成/轮换/哈希存储 + 安装命令，22/22 PASS；重复 IP 409、密钥仅展示一次；修复管理页底部白条（`html{background:#070b12}`）；遗留：类型改 harmonyos 不清旧 key_hash、`q` 未转义 LIKE、删除为同事务清理 |
| 2026-12-11 | M3 + 契约增补 | ingest + 实时三接口 + Linux/macOS 探针 + 实时看板，26/26 PASS；契约增补 `server_meta` 表、`/api/live/{id}/pulse`、`/install/*` 公开下载（未登录可下）、上报 1s 去重 429、服务端时间落库；安装命令改 `curl -fsSk`（自签证书必须跳过校验）；修复 `PROC_NET` 未定义（改 `PROC_FILE_NET`）、删除服务器漏清 `server_meta`、安装命令缺 `-k` |
| 2026-12-11 | M4 | 历史 raw/agg 双源 + 降采样 + 进程回溯 + 后台任务（分钟聚合、7/90 天清理、每日备份、任务状态），20/20 PASS；PID 列 46→58px 防截断；`DELETE ... LIMIT` 不支持时回退主键元组子查询（分批 5000） |
| 2026-12-12 | M5 | nginx 定稿（限流/gzip/缓存/安全头）、备份还原演练、重启自恢复、usage / deploy / acceptance 三文档，18/18 核查、PRD 8/8；限流 200 并发 131×503、gzip 35KB→9KB；管理员初始密码已重置（不落文档），macOS 探针（26.7.3）真机上报成功 |
| 2026-12-12 | M5.1 / v1.1 | 类型扩为 7 类（新增 centos/windows/android，旧库 CHECK 幂等迁移）；看板改单列卡片 + 心跳指示灯 + 可拖拽分栏；新增 `/help`（按类型下载）；Windows 探针（PowerShell 5.1 + 计划任务），密钥由 `C:\ProgramData\LMonitorServer\probe.conf` 读取（icacls 限 SYSTEM+Administrators），计划任务命令行不含密钥 |
| 2026-12-12 | M5.2 / v1.2 | `server_meta` 增 `cpu_model/cpu_vendor/cpu_arch`（幂等 ALTER，上报 COALESCE 保留旧值）；详情区网络双折线 + 扩展信息六项；心跳灯跟随实测间隔；缓存改 HTML `no-cache` + assets 300s + `?v=`；修复探针同名覆盖 `/tmp`、ARM CPU 型号退化为 `0xd03`、详情超一屏 138px |
| 2026-12-12 | v1.2 → v1.3.0 离线交付 | v1.2 包 `dist/lmonitorserver-1.2.0-offline.tar.gz`（80 文件，双架构 wheels 各 20 个）+ `install.sh`（安装/升级），新增 `LMONITORSERVER_PUBLIC_BASE`；v1.3.0 改为只依赖系统 python3：wheel 解包 `vendor/`（不调 pip）、内置 `cryptography` 生成证书（不依赖 openssl）、无 nginx 时应用自带 TLS 直连 443 + 应用层限流/gzip/80→301，新增 `bin/lmonitorserver-cli`，双架构 wheel 各 23 个（限流 60 通过 / 140 拒绝） |
| 2026-12-12 | 离线实测 | 干净 euler-pc（无 nginx/pip/venv，nft 拦截出站 80/443/53）单包 8 秒装完，直连 TLS 全流程通过；修复 init-db 以 root 执行致库只读（改 lmonitorserver 用户 + chown）、gen_cert 打印 SAN 抛 TypeError、重复安装中断；报告 `docs/install-test-report.md` |
| 2026-12-17 | Docker 交付 | 新增 `Dockerfile`、`docker-compose.yml`、`.dockerignore`、`.env.example`、`docker/{entrypoint,install,build-offline}.sh`、`docker/README.md`、根级 `wheels/`；单容器直连 TLS 443（80 自动 301），基础镜像 `python:3.11-slim-bookworm`，依赖解包 vendor（不调 pip、构建期不联网），入口以 root 修属主后降权 uid 10001，数据持久化 `./lmonitorserver/{data,logs,backup,ssl}`，支持 `--migrate-db`；记为里程碑 M5.4（v1.3.0-docker） |
| 2026-12-17 | C15 Docker 实测 | euler-pc 装 Docker 28.5.2 + compose v5.8.1 + buildx 0.39.1；`docker/build-offline.sh --platform linux/arm64` 出包，8443/8080 独立目录实测安装/登录/401/上报/历史/任务/备份/降权/升级/自恢复/迁移全过；修复非 443 端口 80→301 Location 误用 HTTP 端口 → 新增 `LMONITORSERVER_PUBLIC_HTTPS_PORT`（compose 与 `packaging/install.sh` direct 模式同步） |
| 2026-12-17 | 交付文档 | 新增根 `README.md`；`docker/README.md`、`packaging/README.md` 加 §0「运行命令与必须操作说明」、§11.2 amd64 构建（QEMU binfmt 交叉、`--entrypoint python3` 校验）；`install.sh` 按 `uname -m` 匹配镜像 |
| 2026-12-17 | M6 / v1.4.0 总览 | 新增 `app/static/overview.html` + `overview.js`（KPI、状态与类型分布、异常清单、卡片网格、选中详情含近 60s 心跳与近 10min 网络双线、Top5）；`main.py` 注册 `/overview` 与 PAGES、version=1.4.0；仅复用既有 API，无新后端契约；版本统一 1.4.0（`packaging/VERSION`、默认镜像 `lmonitorserver:1.4.0`），回归 35/35 PASS；compose healthcheck timeout 5s→12s、retries 3→4，install.sh 健康等待 40s→90s |
| 2026-12-17 | M7 / C17 生产切 Docker | 生产 443/80 由裸机 v1.3.0 切 Docker v1.4.0；切换前 DB 快照与裸机 tar 存 `/root/lmonitorserver-prod-backup`；`install.sh --ip 192.0.2.10 --state-dir /opt/lmonitorserver-docker/state --migrate-db <snapshot>`（沿用原 admin）；旧 `lmonitorserver.service` 停用禁用，旧探针无需重装即续报 |
| 2026-12-17 | M8 / v1.5.0 | 总览改行式清单（名称/IP·类型/CPU/内存/上传/下载/运行时长/负载）、详情标题带选中服务器、心跳 Canvas 折线、右下在线 Top3 CPU 分段柱、离线时长递增、KPI 改平均上下行 + 最高占用进程；新增 `app/overview.py` `GET /api/overview/top-procs`（需登录、在线判定同 live、Top3、按 id 升序）；`servers.roles` 幂等迁移（`_migrate_server_roles` 先于类型重建），`/api/servers` 校验并返回 roles；修复 `docker/install.sh --upgrade` 跨目录升级容器名冲突；升级前快照 `lmonitorserver-20261217-before-1.5.db` |
| 2026-12-17 | M9 / v1.6.0 正反链图 | 三平台探针新增 `connections`（Linux `ss -Htn` 回退 netstat、macOS `netstat -an -p tcp`、Windows `Get-NetTCPConnection`；按端口是否 LISTEN 判 in/out，过滤环回/自身/链路本地/组播，聚合前 100 对端）；新增 `conns` 快照表 + ingest 事务替换（缺省保留、空数组清空、非法 direction 400、删除清理）+ `GET /api/overview/links`（正向 source=服务器→peer、反向 source=peer→服务器、按对合并 forward/reverse、外部对端 Top16）；共享 `linkgraph.js`（筛选、悬停、选中），2s 轮询静默降级 |
| 2026-12-17 | M10–M12 / M15 Windows 修复链 | v1.6.1：PS5.1 默认 TLS1.0 → 命令加 `$ErrorActionPreference='Stop'` + `SecurityProtocol=Tls12` + `-ExecutionPolicy Bypass -File`；v1.6.2：去外层 `powershell -Command "..."`（会提前展开变量），改可直接粘贴语句链；v1.6.3：`{$true}` 回调在 TLS 线程无 Runspace → 改 Add-Type .NET `ICertificatePolicy`（`LMonitorServerTrustAllCerts` + `ServicePointManager.CertificatePolicy`），命令用 `& { }` 包裹；v0.0.9：残留 `ServerCertificateValidationCallback` 优先级更高 → 设 `CertificatePolicy` 前置 `$null`；`help.js` 20261217a→b→c |
| 2026-12-17 | M13 / M14 错误日志框 | 登录页顶部可折叠浮层（`app/static/errorlog.js`），OS 下拉（Windows/OpenEuler/Ubuntu/CentOS/macOS/其他）+ 阶段（≤300）+ 错误信息（≤20000）；新增 `error_logs` 表（id/os_type/stage/message/created_by/created_at）；`/api/error-logs` GET（最新 200 条 + total）/ POST / DELETE（404）；v1.7.1 增只读「错误时间」（服务端写 `created_at`）、文本域 rows=12 / min-height 320px、复制为错误时间 + OS + 阶段 + 错误信息 |
| 2026-12-17 | M16 / v0.0.9 更名冻结 | 全量改名 LMonitorServer / lmonitorserver（根目录最后改），环境变量统一 `LMONITORSERVER_*`，路径/服务/容器/镜像/Cookie/localStorage/证书/包名同步；版本 0.0.9，冻结 2026-12-17 22:36:16 +0800（`packaging/VERSION_DATE`、`app/main.py VERSION_DATE`、`/api/health version_date`）；裸机 install.sh 增 runuser 回退与 `useradd -U`（适配全新 openEuler 24.03 / Python 3.11） |
| 2026-12-17 | M17 / M18 打包与生产升级 | 双架构镜像 + Docker 离线包；裸机包在 `/opt/lmonitorserver` + `--https-port 9443 --mode direct` 全新安装，23 项冒烟 PASS；根目录 `msmon` → `LMonitorServer`；生产由 `msmon:1.7.2` 升 0.0.9：备份 → 迁状态至 `/opt/lmonitorserver-docker/state`（db、`secret.key`、证书沿用）→ `install.sh --ip 192.0.2.10 --state-dir ...` 上线 healthy，旧探针 `msmon-probe.service` 零改动续报 200；遗留：验收时生产容器版本与 §23.3 记录不一致 |
| 2026-12-17 | M19–M21 总览优化 | 详情紧凑化，`.hbbox` 8 / `.netbox` 16；进程 Top3 改「各服务器 Top 5」CPU 饼图轮播（`TOP_N=5`，1600 5 个/页、1366 4 个/页，10s/20s 记忆 localStorage）；`liveTick` 三请求解耦、`pulseTick` 联动、`body.stale` 断联处理、登出改 POST；链路图 `.lg-scroll` 横向滚动；`#lgModal` 放大弹窗（网格一屏 28 节点、`#lgModalResize` 拖拽缩放、仅 ✕ 关闭）；离线异常改 `.alerttable` 四列紧凑表；`?v=20261217f` |
| 2026-12-17 | M22 验收收尾 | 停 `feeder.py`、删 `/root/lmonitor-testdata`；删 19 台压测服务器（id 15–33）及关联 6282/6282/387/22815/33/15 行；VACUUM 后 DB 15,507,456 B、integrity ok，保留 2 台真实服务器与 admin；重打双架构与裸机离线包 |
