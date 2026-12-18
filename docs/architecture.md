# LMonitorServer 架构与开发文档

版本：v1.0　日期：2026-12-11　对应 PRD：v1.0

## 1. 架构总览

```
┌─────────────── 被监控服务器 ───────────────┐
│  Linux 探针（OpenEuler/Ubuntu, systemd）    │
│  macOS 探针（launchd）                      │──┐
│  [鸿蒙：本期仅登记，无探针]                  │  │  HTTPS POST /api/ingest
└────────────────────────────────────────────┘  │  Header: X-Probe-Key
                                                ▼
                         ┌────────────────────────────────────┐
                         │  euler-pc (OpenEuler 24.03)         │
                         │  nginx :443 (TLS, 反代, 静态兜底)    │
                         │        │                            │
                         │        ▼                            │
                         │  Uvicorn/FastAPI 127.0.0.1:8080     │
                         │   ├─ 会话鉴权（Cookie）              │
                         │   ├─ /api/ingest（密钥校验）         │
                         │   ├─ 服务器 CRUD / 实时 / 历史       │
                         │   ├─ 后台任务：离线检测/聚合/清理     │
                         │   └─ 静态页面（原生前端）            │
                         │        │                            │
                         │        ▼                            │
                         │  SQLite (WAL) /opt/lmonitorserver/data       │
                         └────────────────────────────────────┘
```

浏览器 → nginx → FastAPI；探针 → nginx → FastAPI。服务端不主动连接任何探针（Push 模型）。

## 2. 组件职责

| 组件 | 职责 | 关键约束 |
|---|---|---|
| nginx | TLS 终止、`/api/ingest` 限流与体积限制、静态缓存、反代 | 仅暴露 443；`client_max_body_size 1m` |
| FastAPI | 认证、CRUD、上报写入、实时聚合查询、历史查询、静态托管 | 单 worker，asyncio 后台任务 |
| SQLite | 配置与指标持久化 | WAL、`synchronous=NORMAL`、busy_timeout=5000 |
| 探针 | 采集并 Push，本地失败重试 | 5s 周期，不落盘敏感信息 |
| 后台任务 | 离线判定、分钟聚合、保留清理、备份 | 与请求处理解耦，独立异常捕获 |

## 3. 数据模型（DDL 草案）

```sql
-- 用户
CREATE TABLE users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  username      TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,            -- scrypt/bcrypt
  created_at    INTEGER NOT NULL,
  last_login_at INTEGER,
  failed_count  INTEGER NOT NULL DEFAULT 0,
  locked_until  INTEGER
);

-- 服务器
CREATE TABLE servers (
  -- v1.5 末尾新增 roles TEXT NOT NULL DEFAULT ''（逗号分隔角色：db/nginx/web/other）
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL,
  ip          TEXT NOT NULL UNIQUE,       -- IPv4
  type        TEXT NOT NULL CHECK(type IN ('openeuler','ubuntu','centos','macos','windows','android','harmonyos')),
  description TEXT NOT NULL DEFAULT '',
  key_hash    TEXT,                       -- SHA-256(密钥)，鸿蒙登记可为空
  key_prefix  TEXT,                       -- 密钥前 6 位，仅用于展示指纹
  probe_port  INTEGER NOT NULL DEFAULT 443,
  enabled     INTEGER NOT NULL DEFAULT 1,
  last_seen   INTEGER,                    -- 最近上报时间（秒）
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL
);

-- 探针自报的静态信息（M3 新增，M5.2 扩展 CPU 扩展信息）
CREATE TABLE server_meta (
  server_id  INTEGER PRIMARY KEY,
  hostname   TEXT,
  os         TEXT,
  kernel     TEXT,
  ips        TEXT,                        -- JSON 数组字符串
  cpu_model  TEXT,                        -- CPU 型号（如 Intel(R) Core(TM) i5-1038NG7）
  cpu_vendor TEXT,                        -- CPU 厂家（如 GenuineIntel / AMD / ARM）
  cpu_arch   TEXT,                        -- CPU 架构（如 x86_64 / aarch64）
  updated_at INTEGER NOT NULL
);

-- 原始指标（5s 粒度，保留 7 天）
CREATE TABLE metrics_raw (
  server_id     INTEGER NOT NULL,
  ts            INTEGER NOT NULL,
  uptime_s      INTEGER,
  cpu_pct       REAL,
  cpu_cores     INTEGER,
  load1         REAL, load5 REAL, load15 REAL,
  mem_total_kb  INTEGER,
  mem_used_kb   INTEGER,
  net_rx_kbps   REAL,
  net_tx_kbps   REAL,
  PRIMARY KEY (server_id, ts)
) WITHOUT ROWID;

-- 分钟聚合（保留 90 天）
CREATE TABLE metrics_agg (
  server_id   INTEGER NOT NULL,
  minute_ts   INTEGER NOT NULL,           -- floor(ts/60)*60
  cpu_avg REAL, cpu_max REAL,
  mem_avg REAL, mem_max REAL,
  rx_avg REAL, tx_avg REAL,
  uptime_max INTEGER,
  samples INTEGER NOT NULL,
  PRIMARY KEY (server_id, minute_ts)
) WITHOUT ROWID;

-- 进程 Top5 历史（5s 粒度，保留 7 天，随原始数据一起清理）
CREATE TABLE procs_raw (
  server_id INTEGER NOT NULL,
  ts        INTEGER NOT NULL,
  pid       INTEGER NOT NULL,
  name      TEXT,
  cmd       TEXT,
  user      TEXT,
  cpu       REAL,
  mem       REAL,
  state     TEXT,
  PRIMARY KEY (server_id, ts, pid)
) WITHOUT ROWID;

-- 心跳事件（每次成功上报插入一行，保留 7 天）
CREATE TABLE heartbeats (
  server_id INTEGER NOT NULL,
  ts        INTEGER NOT NULL,
  ok        INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (server_id, ts)
) WITHOUT ROWID;

CREATE INDEX idx_metrics_ts  ON metrics_raw(ts);
CREATE INDEX idx_procs_ts    ON procs_raw(ts);
CREATE INDEX idx_hb_ts       ON heartbeats(ts);

-- 设置（保留天数、采样间隔、版本等）
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
```

写入策略：单连接批量事务，每周期一次 commit；查询按 `(server_id, ts)` 区间扫描，历史 >7 天走 `metrics_agg`。

## 4. 接口契约

### 4.1 认证
| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | body `{username, password}`，成功 Set-Cookie `lmonitorserver_session` |
| POST | `/api/auth/logout` | 清除会话 |
| GET | `/api/auth/me` | 当前用户信息 |
| POST | `/api/auth/password` | 修改密码 `{old, new}` |

### 4.2 服务器管理（需登录）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/servers?q=&type=&status=&page=` | 列表（分页，含状态） |
| POST | `/api/servers` | 新增；响应含一次性 `key` 与 `install_cmd` |
| PUT | `/api/servers/{id}` | 修改名称/IP/类型/描述/角色标签（`roles`） |
| DELETE | `/api/servers/{id}` | 删除并异步清理历史 |
| POST | `/api/servers/{id}/rotate-key` | 轮换密钥，响应含新密钥（仅一次） |

### 4.3 实时与历史（需登录）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/live` | 全部服务器最新快照（卡片汇总） |
| GET | `/api/live/{id}` | 单机实时指标 + Top5 进程 |
| GET | `/api/live/{id}/pulse` | 轻量心跳探测 `{ts,last_seen,online}`，供 1s 心跳线使用 |
| GET | `/api/overview/top-procs` | 总览页专用（v1.5）：全部在线服务器最新快照的 Top3 CPU 进程（按 servers.id 升序，每台 cpu 降序、pid 升序） |
| GET | `/api/overview/links` | 正/反链图（v1.6）：基于在线服务器最新 `conns` 连接快照生成有向图 `{ts,nodes,edges,peer_limit,hidden_peers}`，节点含全部服务器与外部 Top16 对端 IP，边含 `forward/reverse/connections/ports` |
| GET | `/api/error-logs` | 错误日志列表（v1.7，需登录）：按 `created_at DESC, id DESC` 返回最多 200 条 `{items,total}` |
| POST | `/api/error-logs` | 保存错误日志（v1.7，需登录）：`{os_type,stage,message}`；操作系统只能是 `windows/openeuler/ubuntu/centos/macos/other`，阶段 1–300 字、错误信息 1–20000 字，非法 400；返回保存后的记录（含 `created_by/created_at`） |
| DELETE | `/api/error-logs/{id}` | 删除错误日志（v1.7，需登录）：不存在 404，返回 `{"ok":true}` |
| GET | `/api/history/{id}?metric=cpu|mem|rx|tx|hb&from=&to=` | 曲线数据点 |
| GET | `/api/history/{id}/procs?ts=` | 某时刻 Top5 进程 |
| GET | `/api/health` | 服务与任务健康状态 |

### 4.4 探针上报（密钥鉴权，返回 401 表示无权限）
```
POST /api/ingest
X-Probe-Key: <probe-key>
Content-Type: application/json

{
  "hostname": "euler-pc",
  "os": "openEuler 24.03 (LTS-SP3)",
  "kernel": "6.6.0",
  "ips": ["eth0 (192.0.2.10/24)"],
  "uptime_seconds": 12345,
  "ts": 1797000000,
  "cpu": {"model": "Cortex-A53", "vendor": "ARM", "arch": "aarch64", "cores": 8, "percent": 12.5, "load": [0.3,0.4,0.5]},
  "mem": {"total_kb": 16384000, "used_kb": 4000000, "avail_kb": 12000000, "percent": 24.4},
  "net": {"rx_kbps": 128.4, "tx_kbps": 64.2},
  "procs": [
    {"pid": 1, "name": "systemd", "cmd": "/usr/lib/systemd/systemd", "user": "root",
     "cpu": 0.3, "mem": 0.2, "state": "S"}
  ]
}
```
响应：`200 {"ok":true,"server_id":3,"ts":...}`；错误码见 6。

### 4.5 探针安装命令（页面生成，示例）
自签证书环境，下载脚本必须带 `-k`（或 `--insecure`），否则 curl 直接失败：
```bash
# Linux（OpenEuler/Ubuntu）
curl -fsSk https://192.0.2.10/install/linux.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://192.0.2.10 --key <KEY>
# macOS
curl -fsSk https://192.0.2.10/install/macos.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://192.0.2.10 --key <KEY>
```

### 4.6 探针文件下载（公开，无需登录）
| 路径 | 实际文件（服务端） |
|---|---|
| `GET /install/linux.sh` | `/opt/lmonitorserver/probes/linux/install.sh` |
| `GET /install/probe-linux.py` | `/opt/lmonitorserver/probes/linux/lmonitorserver-probe.py` |
| `GET /install/macos.sh` | `/opt/lmonitorserver/probes/macos/install.sh` |
| `GET /install/probe-macos.py` | `/opt/lmonitorserver/probes/macos/lmonitorserver-probe.py` |
| `GET /install/windows.ps1` | `/opt/lmonitorserver/probes/windows/install.ps1` |
| `GET /install/probe-windows.ps1` | `/opt/lmonitorserver/probes/windows/lmonitorserver-probe.ps1` |

仅上述六个白名单文件名可下载，不做目录遍历；`/install/` 前缀需在 `session_guard` 中放行（与 `/assets/` 同级处理）。Android 本期无探针文件（返回 404），帮助页标注"开发中"。

### 4.7 历史查询（需登录，M4 冻结）
```
GET /api/history/{id}?metric=cpu|mem|rx|tx|hb&from=<unix秒>&to=<unix秒>
→ {"server_id":4,"metric":"cpu","unit":"%","source":"raw"|"agg","from":...,"to":...,
   "bucket":5,"points":[[ts,value],...]}

GET /api/history/{id}/procs?ts=<unix秒>
→ {"ts":<实际取到的快照秒>,"procs":[{pid,name,cmd,user,cpu,mem,state}]}

GET /api/jobs/status
→ {"jobs":[{"name":"agg","last_run":..,"last_ok":..,"last_error":null,"runs":..}, ...]}
```
规则：
- `metric=cpu` 单位 `%`（raw 用 `cpu_pct`，agg 用 `cpu_avg`）；`mem` 单位 `%`（`mem_used_kb/mem_total_kb*100`，agg 用 `mem_avg`）；`rx`/`tx` 单位 `kb/s`；`hb` 单位 `次/桶`（按桶统计 `heartbeats` 行数，0 表示该时段无上报）。
- 数据源选择：`to` 落在最近 7 天内且有 raw 数据 → `source="raw"`；否则走 `metrics_agg`（`source="agg"`，仅支持 cpu/mem/rx/tx；`hb` 无聚合，超过 7 天返回空点）。
- 降采样：`bucket = max(5, ceil((to-from)/600))`，对 raw 按 `ts/bucket` 分组取均值；agg 直接按 `minute_ts` 返回。点数硬上限 1200，超出加倍 bucket 重算。
- `from`/`to` 缺省：默认最近 1 小时；`from >= to` → 400；跨度 > 90 天 → 400。
- 任何情况都不返回 `key_hash`/`key_prefix`。
- 进程快照：取 `procs_raw` 中 `ts <= 目标` 的最近一批（同 ts 全量 ≤5 条）；±60 秒内无数据返回空数组 + `ts:null`。

## 5. 后台任务

| 任务 | 周期 | 逻辑 |
|---|---|---|
| 离线检测 | 不需要独立任务 | 状态在读接口实时计算（11.3），避免任务与请求两套判定不一致 |
| 分钟聚合 | 60s | 将上一完整分钟 raw 数据写入/更新 `metrics_agg`（幂等 UPSERT，cpu_avg/max、mem_avg/max、rx_avg、tx_avg、uptime_max、samples） |
| 保留清理 | 1h | 删 raw/procs/heartbeats > 7d，agg > 90d（分批 LIMIT 5000） |
| 备份 | 每日 | `sqlite3` 在线备份到 `/opt/lmonitorserver/backup/lmonitorserver-YYYYMMDD.db`，保留最近 7 份 |

所有任务用 asyncio 循环 + 独立 try/except，异常写 `/opt/lmonitorserver/logs/jobs.log` 并更新内存中的任务状态（`GET /api/jobs/status` 可查 `last_run/last_ok/last_error/runs`）。SQLite 操作放线程（`asyncio.to_thread`），禁止在事件循环里做同步长事务。

## 6. 错误码

| HTTP | 场景 |
|---|---|
| 400 | 参数非法（IP 格式、类型非法） |
| 401 | 未登录 / 探针密钥缺失或错误 |
| 403 | 会话无权限（预留） |
| 404 | 服务器不存在 |
| 409 | IP 已存在 |
| 413 | 上报体过大（>1MB） |
| 429 | 上报/登录频率超限 |
| 500 | 服务端异常（日志含 request_id） |

## 7. 安全设计

1. 密码：scrypt（N=2^14）+ 随机盐，禁止 MD5/SHA1。
2. 会话：服务端签名令牌（itsdangerous）或会话表；Cookie `HttpOnly; Secure; SameSite=Lax`。
3. 探针密钥：24 字节随机（hex 48 位），库中仅存 SHA-256，比较用常量时间；创建/轮换后仅展示一次。
4. CSRF：写操作校验 `Origin/Referer` 同源，配合 SameSite。
5. 上传/上报限流：nginx `limit_req` + 应用层每密钥 1 次/3s 桶。
6. 部署：Uvicorn 仅 127.0.0.1；防火墙仅放行 443/22；`/docs` 在生产关闭或限内网。
7. 审计：服务器增删改、密钥轮换写入审计日志表（v1.1 可扩展，先落文件日志）。

## 8. 部署方案（euler-pc）

| 项 | 值 |
|---|---|
| 代码目录 | `/opt/lmonitorserver` |
| Python | 系统 python3 + venv |
| 服务 | `lmonitorserver.service`（uvicorn app.main:app --host 127.0.0.1 --port 8080） |
| 数据库 | `/opt/lmonitorserver/data/lmonitorserver.db` |
| 日志 | `/opt/lmonitorserver/logs/app.log` |
| nginx | 新增 443 站点，root 指向 `/opt/lmonitorserver/app/static`，`/api/` 反代 8080 |
| 证书 | 自签（复用旧证书方案：SAN 含 192.0.2.10、主机名） |
| 初始化 | `python -m app.cli init-db`、`create-admin` |

上线顺序：备份旧数据 → 删除旧服务/目录 → 部署新服务 → nginx 切换 → 冒烟验收。

## 9. 前端结构（零构建）

```
static/
├── login.html
├── index.html        # 实时看板（单页）
├── servers.html      # 服务器清单 CRUD（新窗口）
├── history.html      # 历史查询
├── help.html         # 帮助：探针安装说明、操作指引、按类型下载（新窗口）
├── overview.html     # 服务器状态总览（v1.4，一屏大屏式，内联 CSS）
├── app.css
└── js/
    ├── dashboard.js  # 2s 轮询、1s 心跳线
    ├── history.js    # Canvas 折线、时间范围、进程明细
    ├── overview.js   # 总览页：全量卡片网格、KPI/分布、详情、心跳与网络迷你图、Top5
    └── help.js       # 按类型分组渲染下载与安装命令
```

### 9.1 看板交互约定（v1.2）
- 左侧服务器列表为**单列纵向**排列（不再左右并排），卡片只显示：名称、IP、类型、状态、心跳指示灯；**不显示 CPU/内存/上下行速率**（指标仅在右侧详情区展示）。
- 心跳指示灯：绿色/白色交替的圆点，**交替间隔 = 该服务器实测上报间隔**（由连续两次 `last_seen` 差值估算，夹在 1–10 秒，未知时用 5 秒）；颜色随每次心跳到来翻转一次；`offline`/`no_key`/`not_instrumented` 为常亮灰。
- 右侧详情区包含：
  - 四项指标卡（CPU%、内存、↓、↑）
  - **实时心跳图**（1 秒采样、横向滚动）
  - **实时网络双折线图**：上行/下行两条曲线同图，样式与心跳图一致（Canvas，横向滚动，图例区分颜色）；初始取最近 10 分钟历史数据填充，之后按轮询增量追加
  - **扩展信息**：主机名、操作系统、内核、CPU 架构、CPU 型号、CPU 厂家；探针未采集到时对应项留空（显示“—”）
  - Top5 进程表
- 左右分栏支持拖拽调宽（分隔条，鼠标拖动，宽度记忆到 localStorage）。
- 右上角菜单：`状态总览`（/overview）、`帮助`（/help）、`历史查询`（/history）、`服务器管理`（/servers）、`退出登录`。
- **静态资源缓存**：`/assets/*` 允许短缓存（300 秒）并配合 HTML 中的 `?v=<版本>` 查询参数强制刷新；HTML 页面响应头 `Cache-Control: no-cache`，避免升级后浏览器继续使用旧脚本。

图表全部用 Canvas 手绘，避免引入构建链与 CDN 依赖。

### 9.2 服务器状态总览页约定（v1.5 改版，v1.6 增加链图）
- v1.6 增补：中间列（服务器清单列）由上下两个面板组成——上部服务器清单行式表格（`flex:1`），下部「服务器 IP 正/反链图」面板（`.p-links`，`flex:0 0 214px`，内嵌共享组件 `linkgraph.js`，数据来自 `/api/overview/links`，每 2s 刷新）；实时看板底部全宽新增 `.linkpanel`（高 186px）复用同一组件，均支持筛选/悬停/点击选中服务器。
- 页面：`GET /overview` → `overview.html`（需登录；注册在 `PAGES` 并受 `session_guard` 保护），静态脚本 `/assets/overview.js?v=<版本>`；`overview.html` 内联页面专用 CSS，不引入第三方库/CDN。
- 布局（一屏大屏式，暗色视觉与看板一致，1366×768 单屏可用）：
  - 顶栏：标题、数据更新时间（每 2s 刷新）、当前用户与导航（实时看板/历史查询/服务器管理/帮助/退出登录）；
  - KPI 条（8 卡）：纳管服务器、在线（含在线率）、离线、未配置密钥、未接入探针、平均下行速率、平均上行速率、最高占用进程（值=进程名+CPU%，副行=所在服务器名；按 `servers.id` 顺序比较各在线服务器 Top1，严格大于才替换 → 并列显示第一个）；
  - 左栏：状态分布环形图（Canvas）+ 图例；**角色服务器清单**（数据库 / Nginx，按 `servers.roles` 归类，行显示状态点/名称/IP，点击选中；空态提示）；离线/异常清单（离线→密钥未配置→未接入探针排序，行显示状态徽标、服务器名、IP、自上次离线至今时长，`last_seen` 为空显示「从未上报」，时长每秒递增，点击选中）；
  - 中栏：**服务器清单**行式表格（表头 sticky、内部滚动、键值 DOM 增量更新保持滚动位置）：列=服务器名（心跳灯+名称+状态徽标）/ IP（下方类型）/ CPU 占用 / 内存占用 / ↑ 上传速率 / ↓ 下载速率 / 运行时长 / 负载（1 分钟，title 含 1/5/15）；CPU/内存附迷你进度条；离线等非在线行降透明度；点击行选中；
  - 右栏上：服务器详情（标题在选中后为 `服务器详情（已选中 名称 IP）`；头部状态条/心跳灯/名称/IP/类型/徽标/最近上报、四项指标卡（CPU/内存/下行/上行 + 进度条）、核数/负载/运行时长、6 项扩展信息、**心跳折线**（近 60s 每 5s 心跳次数折线，Canvas）、网络双折线（近 10min））；无选中显示占位。
  - 右栏下：**进程线程 Top3 CPU 柱状图**——对 `/api/overview/top-procs` 返回的在线服务器每台渲染一柱（DOM 分段，非 Canvas）：柱高 = 该机 Top3 CPU 之和 / 在线服务器最大值（最小 4%），柱内按 Top1/Top2/Top3 CPU 占比分为三段（青/蓝/紫）；柱下服务器名（悬停+整体 tooltip 含进程明细），点击柱子选中对应服务器；无在线服务器数据时显示空态。
- 数据来源：
  - `/api/live` 每 2s：全量快照、KPI、分布、角色清单、异常清单、表格；
  - `/api/overview/top-procs` 每 2s（新增，v1.5）：最高占用进程 KPI 与柱状图；未登录 401；
  - `/api/live/{id}` 每 2s：选中详情指标与扩展信息；`/api/live/{id}/pulse` 每 1s：心跳状态与实时心跳采样；`/api/history/{id}?metric=hb` 选中时一次预载近 60s 心跳桶并叠加实时心跳；`metric=rx|tx` 预载近 10min 网络曲线，随后按详情轮询增量追加；
  - 全局 1s 定时器刷新离线时长与相对时间；折线重绘定时器每 1s 滑动时间窗。
- 状态表达：`online` 行高亮并展示实时指标；`offline`/`no_key`/`not_instrumented` 降透明度并在详情区给出原因文案与空数据占位（不编造数据）；首次进入自动选中首台在线服务器（无在线则选第一台）；选中服务器被删除时自动取消选择。
- 角色标签：`servers.roles TEXT NOT NULL DEFAULT ''`（逗号分隔规范串，合法值 `db,nginx,web,other`）；`POST/PUT /api/servers` 接收 `roles` 数组（非法值 400）；`/api/live` 卡片返回 `roles` 数组；`/api/servers` 列表/详情返回 `roles`；服务器管理页表单提供多选复选框并在名称列展示角色徽标。

## 10. 探针矩阵

| 系统 | 状态 | 采集方式 | 安装 |
|---|---|---|---|
| OpenEuler | 交付 | /proc、lscpu、/proc/net/dev、ps | systemd |
| Ubuntu | 交付 | 同上 | systemd |
| CentOS | 交付 | 同上（复用 Linux 探针） | systemd |
| macOS | 交付 | sysctl、vm_stat、netstat、ps | launchd |
| Windows（7/10/11、Server 2016+） | 交付 | CIM/WMI（Win32_Processor/OperatingSystem）、Get-Counter、Get-Process | 计划任务（开机自启） |
| Android | 仅登记 | 无（本期开发中） | 无 |
| HarmonyOS | 仅登记 | 无 | 无 |

## 11. 实施约定与记录（随开发追加）

### 11.1 静态资源路径
- `app.mount("/assets", StaticFiles(directory=app/static))`，即 URL `/assets/x.js` 对应文件 `app/static/x.js`。
- 禁止创建 `app/static/assets/` 子目录，否则会出现 `/assets/assets/` 双重前缀（M1 已踩坑，未再复现）。

### 11.2 会话与接口鉴权
- 会话 Cookie：`lmonitorserver_session`，HttpOnly + Secure + SameSite=Lax，12 小时。
- `app/main.py` 的 `session_guard` 中间件统一处理：未登录页面 303 跳 `/login`，未登录 API 返回 401 JSON。
- 新增业务路由只需 `include_router`，不要重复实现鉴权；需要当前用户时调用 `app.auth.require_user(request)`。
- 公开路径白名单：`/login`、`/assets/*`、`/install/*`（M3 起）、`/api/health`、`/api/auth/login`、`/api/ingest`。

### 11.3 服务器密钥与状态（M2 契约）
- 密钥格式：24 字节随机 → 48 位 hex；库中只存 `sha256(key)` 与 `key_prefix`（前 6 位）。
- 明文密钥只在「新增」与「轮换密钥」的响应中出现一次，列表/详情接口永不返回。
- 状态为计算值，不落库：
  - `type IN ('harmonyos','android')` → `not_instrumented`（本期未接入探针）
  - `key_hash IS NULL` → `no_key`
  - `now - last_seen <= 15s` → `online`
  - 其余（含 `last_seen` 为空）→ `offline`
- 删除服务器时在同一事务内清理 `metrics_raw / metrics_agg / procs_raw / heartbeats / server_meta`。
- 安装命令按类型区分：

| 类型 | 下载脚本 | 安装命令要点 |
|---|---|---|
| openeuler / ubuntu / centos | `/install/linux.sh` | `curl -fsSk ... | sudo bash ... --server ... --key ...` |
| macos | `/install/macos.sh` | 同上，launchd 守护 |
| windows | `/install/windows.ps1` | PowerShell 一行（v1.6.1）：显式启用 TLS1.2 → 关闭证书校验回调 → `iwr` 下载 → `powershell -ExecutionPolicy Bypass -File install.ps1 -Server ... -Key ...`，需管理员权限注册计划任务 |
| android / harmonyos | 无 | 仅登记，不生成命令 |

### 11.4 运行环境记录
| 项 | 值 |
|---|---|
| venv | `/opt/lmonitorserver/venv`（Python 3.11，FastAPI 0.167.0，Uvicorn 0.56.0） |
| 依赖源 | 直连 PyPI 超时，统一使用清华镜像 `-i https://pypi.tuna.tsinghua.edu.cn/simple` |
| 服务单元 | `lmonitorserver.service`，用户 `lmonitorserver`，`Restart=always` |
| 反向代理 | nginx 443 全量转发到 `127.0.0.1:8080`，保留自签证书 `/etc/nginx/ssl/euler-pc.*`；M5 定稿见 `deploy/nginx.conf`（`/api/ingest` IP 限流 30r/s burst 60、`/assets/` 缓存 1h、gzip、安全头、`server_tokens off`、未启用 HSTS） |
| 数据库 | `/opt/lmonitorserver/data/lmonitorserver.db`，WAL，`busy_timeout=5000` |

### 11.5 验收命令基線
```bash
# 健康检查（公开）
curl -sk https://127.0.0.1/api/health
# 未登录拦截
curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' https://127.0.0.1/
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1/api/servers
# 登录并复用 Cookie
curl -sk -c /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<密码>"}' https://127.0.0.1/api/auth/login
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/servers
```

### 11.6 上报与实时契约（M3 冻结）
- `POST /api/ingest` 鉴权流程：取 `X-Probe-Key`（缺失 → 401）→ `sha256` 后与 `servers.key_hash` 常量时间比较（不匹配 → 401）→ 校验 body（非法 JSON/超 1MB → 400/413）→ 同 `server_id` 距上次成功写入 <1s → 429（防重复/风暴）。
- 时间以服务端 `int(time.time())` 为准，忽略探针 `ts`，避免客户端时钟漂移污染曲线。
- 单事务写入：`metrics_raw` + `procs_raw`（Top5）+ `heartbeats` + `server_meta` UPSERT + `servers.last_seen`。
- 响应固定 `{"ok":true,"server_id":<id>,"ts":<server_ts>}`；任何错误都不写库。
- `/api/live` 的 `metrics` 允许为 `null`（在线但尚无采样，如刚创建/鸿蒙），前端需渲染"等待数据"。
- `status` 由 11.3 规则实时计算，接口不得返回 `key_hash`/`key_prefix` 之外的密钥信息。
- 前端刷新节奏：`/api/live` 2s、`/api/live/{id}` 2s（选中卡片）、`/api/live/{id}/pulse` 1s。

### 11.7 容器化交付约定（2026-12-17 新增）
- 形态：单容器 app 直连 TLS 443（80 由应用内重定向服务 301 到 HTTPS），不依赖 nginx；gzip 由 `GZipMiddleware`、上报限流由 `ingest.py` 应用层承担，与裸机 `direct` 模式一致。
- 镜像：`python:3.11-slim-bookworm` 基础镜像，按 `TARGETARCH`（amd64→x86_64、arm64→aarch64）把 `wheels/<arch>/*.whl` 解包到 `/opt/lmonitorserver/vendor`（不调用 pip、不联网），`ENV PYTHONPATH=/opt/lmonitorserver/vendor`。
- 入口：`docker/entrypoint.sh` 以 root 启动 → 修正挂载目录属主 → 以 `lmonitorserver` 用户 `init-db`、首次创建管理员（`LMONITORSERVER_ADMIN_PASSWORD` 缺省则随机打印一次）、按 `LMONITORSERVER_CERT_IP`/`LMONITORSERVER_PUBLIC_BASE` 生成自签证书 → `setpriv` 降权运行 Uvicorn（`--host 0.0.0.0 --port 443 --ssl-keyfile/--ssl-certfile --proxy-headers`）。
- 环境变量契约：`LMONITORSERVER_PUBLIC_BASE`、`LMONITORSERVER_CERT_IP`、`LMONITORSERVER_ADMIN_USER`、`LMONITORSERVER_ADMIN_PASSWORD` 由 compose 传入容器；`LMONITORSERVER_IMAGE`、`LMONITORSERVER_HTTPS_PORT`、`LMONITORSERVER_HTTP_PORT`、`LMONITORSERVER_STATE_DIR` 用于 compose 侧端口映射与卷挂载。
- 数据持久化：宿主机目录 `${LMONITORSERVER_STATE_DIR:-./lmonitorserver}/{data,logs,backup,ssl}` 分别挂载到 `/opt/lmonitorserver/data`、`/opt/lmonitorserver/logs`、`/opt/lmonitorserver/backup`、`/etc/lmonitorserver/ssl`；数据库结构与裸机完全一致，可互相迁移。
- 交付物：`Dockerfile` + `docker-compose.yml` + `docker/install.sh`（宿主机一键安装/升级/迁移）+ `docker/build-offline.sh`（构建并 `docker save` 离线镜像 tar、组装离线交付包）+ `docker/README.md`；根级 `wheels/` 为 Docker 构建上下文的依赖来源（与 `dist/lmonitorserver-*-offline/wheels` 同步）。

### 11.8 v1.4.0 版本变更（2026-12-17）
- 新增独立页面 `/overview`（`overview.html` + `overview.js`，见 9.2），仅复用既有接口，后端 API 契约无变化；`app/main.py` 的 `PAGES` 与路由新增 `/overview`，FastAPI `version` 更新为 `1.4.0`。
- 各页面顶部菜单新增「状态总览」入口（看板/历史/帮助/服务器管理）。
- 版本号统一升至 `1.4.0`：`packaging/VERSION`、Docker 默认镜像标签 `lmonitorserver:1.4.0`、交付包名 `lmonitorserver-1.4.0-offline` / `lmonitorserver-1.4.0-docker-offline`、README 示例同步更新。

### 11.9 v1.5.0 版本变更（2026-12-17）
- 总览页改版（见 9.2）：行式服务器清单、详情标题带选中服务器、心跳折线、在线服务器 Top3 CPU 柱状图（右下）、离线清单显示离线时长、顶部 KPI 改为平均上下行速率与最高占用进程、在线率保留；移除类型分布与详情 Top5 进程表（进程展示改为全局柱状图）。
- 新增后端接口 `GET /api/overview/top-procs`（`app/overview.py`，需登录）：在线判定与 live.py 一致（非未接入类型、已配置密钥、`last_seen` 15s 内），取每台服务器 `procs_raw` 最新快照按 cpu 降序、pid 升序前 3；返回按 `servers.id` 升序。
- 服务器角色标签：`servers` 表新增 `roles TEXT NOT NULL DEFAULT ''`（追加在末尾）；`init_db` 新增幂等迁移 `_migrate_server_roles`（先于类型表重建执行，保证旧库 `SELECT *` 列序一致）；`app/db.py` 提供 `SERVER_ROLES=("db","nginx","web","other")` 与 `parse_roles/join_roles`；`servers.py` 新增角色校验（非法 400）并在增删改查响应返回 `roles` 数组；`live.py` 卡片返回 `roles`；服务器管理页新增角色多选与列表徽标；旧库升级自动加列、历史服务器默认无角色。
- 版本号统一为 `1.5.0`（`packaging/VERSION`、FastAPI version、Docker 默认镜像标签/README/脚本示例）；`docker/install.sh --upgrade` 修复跨版本目录升级时旧容器（另一 compose 项目）占用固定容器名 `lmonitorserver` 冲突：升级前检测并移除同名旧容器（宿主机数据目录不动）。
- 已知能力边界：角色标签需在「服务器管理」手工勾选；总览页最高进程平局按 `servers.id` 顺序取第一个；心跳折线展示每 5 秒桶内心跳次数。

### 11.10 v1.6.0 版本变更（2026-12-17）
- **服务器 IP 正/反链图**：
  - 新增 `conns` 表（随 SCHEMA `CREATE TABLE IF NOT EXISTS` 自动为旧库建表）：`(server_id, ts, peer_ip, direction in ('in','out'), connections, ports, PRIMARY KEY(server_id, peer_ip, direction)) WITHOUT ROWID`；每次上报携带 `connections` 时单事务内整体替换该 server 快照；删除服务器时同步清理 `conns`。
  - 上报契约向后兼容新增可选 `connections` 数组（`peer_ip/direction/connections/ports`），上限 200 条；服务端用 `ipaddress` 校验规范化（IPv4-mapped 折叠、忽略 loopback/未指定/组播、忽略自身 IP），非法 direction 返回 400；缺省 `connections` 字段（旧探针）保留已有快照，空数组清空快照。
  - Linux/macOS 探针新增 `collect_connections()`：Linux 解析 `ss -Htn`（回退 `netstat -an`），macOS 解析 `netstat -an -p tcp`；本地端口在 LISTEN 集合则 `in`（反向入站），否则 `out`（正向出站），按（对端 IP, 方向）聚合保留前 100 组及端口样例。Windows 探针新增 `Get-TcpConnections`（`Get-NetTCPConnection` Listen/Established 集合判定方向）。
  - 新增 `GET /api/overview/links`（需登录，`app/overview.py`）：在线判定与 top-procs 一致；正向边 source=服务器IP→peer，反向边 source=peer→服务器IP；按 (source,target) 合并 forward/reverse 计数与端口样例；外部对端按总连接数保留 Top 16（`peer_limit`、`hidden_peers`），全部纳管服务器始终作为节点（含离线/异常状态，仅在线贡献边）。
  - 前端新增共享组件 `/assets/linkgraph.js`（Canvas 力导向确定性布局、按 node signature 缓存位置；绘制服务器节点=状态色圆+名称/IP、外部节点=空心圆+IP；正向青/反向紫/双向确认绿；支持全部/正向/反向筛选、节点与边悬停 tooltip、点击服务器节点回调选中、ResizeObserver 自适应）。
  - 总览页中间列下部新增 `.p-links` 面板（高 214px，位于服务器清单之下）；实时看板底部新增全宽 `.linkpanel`（高 186px）；两页均每 2s 拉取 `/api/overview/links`，与既有轮询并行，失败静默降级不影响主数据。总览点击节点调用 `selectServer`，看板点击节点调用 `select` 并同步选中高亮。
- 版本统一升至 `1.6.0`；帮助页新增正/反链图说明；旧探针需更新脚本（重新执行安装命令或替换探针文件后重启服务）才开始上报连接数据。

### 11.11 v1.6.1 版本变更（2026-12-17）
- 修复 Windows 探针安装一行命令在旧版 Windows PowerShell（默认 TLS1.0）下出现「基础连接已经关闭: 发送时发生错误」导致 `iwr` 下载失败的问题：
  - （v1.6.2 修正）服务器管理生成的命令不再外包 `powershell -Command "..."`（外层 PowerShell 会提前展开双引号内的 `$ErrorActionPreference`/`$env:TEMP` 导致子进程收到错误语句），改为与帮助页一致的可直接粘贴进管理员 PowerShell 的单行语句链；
  - `app/servers.py` `_install_cmd("windows")` 与 `app/static/help.js` 帮助页命令统一在开头加入 `$ErrorActionPreference='Stop'` 与 `try {[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12} catch {};`，随后关闭自签证书校验并下载/执行安装脚本；
  - 帮助页命令保持 `powershell -NoProfile -ExecutionPolicy Bypass -File` 调用（避免默认 Restricted/RemoteSigned 执行策略拦截）；安装脚本 `install.ps1` 内下载探针与探针自身 `Initialize-Http` 早已显式设置 TLS1.2，本次补齐下载安装脚本本身这一处缺口；
  - `probes/windows/install.ps1` 顶部示例注释同步为 TLS1.2 版本；`help.html` 静态缓存版本更新为 `20261217a`；应用与交付版本升至 `1.6.1`。

### 11.12 v1.6.2 版本变更（2026-12-17）
- 修复 v1.6.1 服务器管理「增加服务器/轮换密钥」生成的 Windows 安装命令外壳问题：原返回值外包 `powershell -NoProfile -ExecutionPolicy Bypass -Command "..."`，用户直接粘贴到 PowerShell 时外层会先展开双引号里的 `$ErrorActionPreference`/`$true`/`$env:TEMP`（`$ErrorActionPreference='Stop'` 会被展开成 `Continue='Stop'` 之类语法错误）；改为返回与帮助页一致的直接可执行语句链（`$ErrorActionPreference='Stop'; try {Tls12} catch {}; 关闭证书校验; iwr 下载; powershell -NoProfile -ExecutionPolicy Bypass -File 执行安装脚本`），不再有外层字符串展开问题；`help.html` 证书 FAQ 补充 TLS1.2 说明；版本与交付物升至 `1.6.2`。

### 11.13 v1.6.3 版本变更（2026-12-17）
- 修复 Windows PowerShell 5.1 下 `iwr` 自签证书回调报「基础连接已经关闭: 发送时发生错误」的根因：内层异常为「此线程中没有可用于运行脚本的运行空间…你尝试调用的脚本块为: $true」。原因是用 PowerShell 脚本块 `{ $true }` 赋值给 `ServicePointManager.ServerCertificateValidationCallback`，.NET 在线程池的 TLS 线程调用该脚本块时无 PowerShell Runspace，回调抛出异常导致请求中断（TLS1.2 与 TCP 均可正常协商）。
- 修复方式：所有 Windows 侧绕过自签证书校验的位置统一改为 `Add-Type` 编译纯 .NET `ICertificatePolicy` 实现 `LMonitorServerTrustAllCerts` 并赋值给 `ServicePointManager.CertificatePolicy`（回调由 .NET 线程直接执行，不依赖 PowerShell Runspace；同时保留显式 TLS1.2）：
  - `app/servers.py`：`_install_cmd("windows")` 生成命令；
  - `app/static/help.js`：帮助页 Windows 命令模板；`help.html` FAQ 文案与 `help.js?v=20261217b` 缓存版本；
  - `probes/windows/install.ps1`：下载 `probe-windows.ps1` 的 HTTPS 请求及顶部示例；
  - `probes/windows/lmonitorserver-probe.ps1`：`Initialize-Http`（探针上报不再受该回调问题影响）；
- 同时将服务器管理/帮助页的粘贴命令整体包进 `& { ... }` 子作用域，避免 `$ErrorActionPreference='Stop'` 泄漏到用户的 PowerShell 会话影响后续命令；版本与交付物升至 `1.6.3`。

### 11.14 v1.7.0 版本变更（2026-12-17）
- **全局顶部错误日志采集框**：
  - 数据库新增 `error_logs` 表（随 SCHEMA `CREATE TABLE IF NOT EXISTS` 自动为旧库建表）：`(id INTEGER PRIMARY KEY AUTOINCREMENT, os_type TEXT NOT NULL, stage TEXT NOT NULL, message TEXT NOT NULL, created_by TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL)` + 索引 `idx_error_logs_created(created_at DESC, id DESC)`；
  - 新增路由 `app/error_logs.py`（`/api/error-logs`）：`GET`/`POST`/`DELETE /{id}`，全部走 `require_user`（未登录 401）；`os_type` 白名单为常用类型子集 `windows/openeuler/ubuntu/centos/macos/other`；`stage` 去除首尾空白后 1–300 字、`message` 1–20000 字；`created_by` 记录当前登录用户名；
  - 新增共享前端组件 `/assets/errorlog.js`（纯原生 JS 自注样式，无第三方依赖）：脚本在所有登录页面（`/`、`/overview`、`/servers`、`/history`、`/help`）加载后自动注入到 `.bar` 之后；折叠条显示「错误日志采集 · 已保存 N 条」，点击/Esc 展开收起；展开面板 `position:absolute; top:100%` 浮层覆盖页面内容，最大高度 `min(76vh,620px)` 内部滚动，不挤压实时看板/状态总览的一屏布局；
  - 表单：操作系统类型下拉（Windows/OpenEuler/Ubuntu/CentOS/macOS/其他，必选）、执行阶段描述输入框（必填）、错误信息文本域（必填，等宽字体）；「保存」提交 `POST /api/error-logs`，成功后清空阶段描述与错误信息、刷新历史列表并更新折叠条计数；「复制错误信息」优先 `navigator.clipboard.writeText`，失败回退 `textarea + execCommand('copy')`，仅复制错误信息原文（不包含操作系统与阶段）；历史列表逐条展示本地时间、操作系统徽标、阶段描述、错误信息（`textContent` 渲染防 XSS），每条支持「复制错误信息」（仅错误信息）与「删除」（DELETE 后刷新），空态显示「暂无已保存的错误日志」；
  - 页面脚本版本 query 升至 `?v=1.7.0`；应用/镜像/交付版本统一升至 `1.7.0`。

### 11.15 v1.7.1 版本变更（2026-12-17）
- 错误日志采集框增强：
  - 新增「错误时间（保存时自动记录）」只读字段：展开时显示当前时间并每秒刷新，保存时由服务端以保存时刻写入 `error_logs.created_at`，历史记录展示为「错误时间：YYYY-MM-DD HH:mm:ss」；
  - 错误信息文本域高度由 76px 提升至 `min-height:320px`（`rows=12`、可纵向拖拽、`maxLength=20000`，面板最大高度提升为 `min(86vh,720px)` 内部滚动），可容纳 4000 字以上错误信息的填写与查看；
  - 「复制错误信息」更正为「复制全部信息」：表单按钮与历史记录按钮均复制同一条格式化记录，包含错误时间、操作系统类型、执行阶段描述、错误信息四个字段（表单复制时错误时间取当前显示时间，历史复制取该条记录实际保存时间）；
  - 版本与交付物升至 `1.7.1`。

### 11.16 v0.0.9 版本变更（2026-12-17）
- 修复 Windows 同一 PowerShell 会话中残留旧版证书脚本块回调导致的 `iwr` 再次报「基础连接已经关闭: 发送时发生错误」：
  - 旧版命令曾把 PowerShell 脚本块 `{$true}` 赋给静态属性 `ServicePointManager.ServerCertificateValidationCallback`；该属性在同一 PowerShell 进程内持续生效，且优先级高于 `CertificatePolicy`。因此即使用新命令设置了纯 .NET `ICertificatePolicy`，若在旧会话中执行，旧脚本块仍会被 .NET TLS 线程调用并再次触发「此线程中没有可用于运行脚本的运行空间」→ `iwr` 失败；
  - 服务器管理生成命令（`servers.py`）、帮助页命令模板（`help.js`）、`install.ps1` 示例与下载逻辑、`lmonitorserver-probe.ps1` `Initialize-Http` 均在设置 `CertificatePolicy` 前显式执行 `[Net.ServicePointManager]::ServerCertificateValidationCallback = $null`，清除会话残留回调；
  - 帮助页 FAQ 提示：若同一 PowerShell 窗口执行过旧版命令失败，建议新开管理员 PowerShell 窗口再执行；`help.js` 缓存版本更新为 `?v=20261217c`；版本与交付物升至 `0.0.9`。

### 11.17 v0.0.9 项目更名与交付冻结（2026-12-17 22:36:16 +0800）
- **项目更名**：项目名由旧称全面更名为 **LMonitorServer**，版本号重置为 **0.0.9**，冻结版本日期为 **2026-12-17 22:36:16 +0800**（写入 `packaging/VERSION_DATE`、`app/main.py` 常量 `VERSION_DATE` 与 `/api/health` 的 `version_date` 字段，并同步在 README 系列文档头部）。
- **全量标识改名**（不保留旧名称兼容，面向全新安装）：
  - 展示名/类名/任务名统一使用 `LMonitorServer` 前缀（如 `LMonitorServerLinkGraph`、`LMonitorServerTrustAllCerts`、计划任务 `LMonitorServerProbe`、证书 Organization）；
  - 环境变量前缀统一改为 `LMONITORSERVER_`（`LMONITORSERVER_DB/PROBES/BACKUP_DIR/JOBS_LOG/PUBLIC_BASE/CERT_IP/ADMIN_*/HTTPS_PORT/HTTP_PORT/IMAGE/STATE_DIR/SECRET/SSL_*/DATA_DIR/LOG_DIR...`）；
  - 路径/文件名/服务名/容器名/镜像名/包名统一小写 `lmonitorserver`：`/opt/lmonitorserver`、`/opt/lmonitorserver/data/lmonitorserver.db`、`/etc/lmonitorserver/ssl/lmonitorserver.{crt,key}`、`/etc/lmonitorserver-probe.conf`、`/opt/lmonitorserver-probe/lmonitorserver-probe.py`、`/var/log/lmonitorserver-probe.log`、systemd `lmonitorserver(.service)` / `lmonitorserver-probe.service`、launchd `com.lmonitorserver.probe`、Windows `C:\ProgramData\LMonitorServer`、容器/镜像 `lmonitorserver:0.0.9`、Cookie `lmonitorserver_session`、localStorage `lmonitorserver.split`、备份 `lmonitorserver-YYYYMMDD.db`、交付物 `lmonitorserver-0.0.9-*.tar.gz`；
  - 源文件同步更名：`deploy/lmonitorserver.service`、`probes/{linux,macos}/lmonitorserver-probe.py`、`probes/windows/lmonitorserver-probe.ps1`（内容引用一致）；项目根目录最后更名为 `LMonitorServer`。
- **离线安装适配全新 OpenEuler**：`packaging/install.sh` 优先使用系统自带 `runuser`（缺失回退 `sudo`），不依赖预装 nginx/pip/venv/openssl/sudo；`useradd -r -U` 保证服务组存在；全新 OpenEuler 24.03 LTS（Python 3.11，含 sqlite3）可直接离线安装；其他 Python 版本需按 packaging/README §11 补充对应原生 wheel（文档已如实标注）。
- **交付目录清理**：删除旧版 `dist/`、截图目录、`__pycache__`、`.pyc`、`.DS_Store`；仅保留 0.0.9 最终离线交付包与校验和；清理构建机临时构建目录与临时验证文件。

### 11.18 v0.0.9 总览页布局改版、Top 5 饼图轮播与实时刷新修复（2026-12-17）
- **接口契约**：`GET /api/overview/top-procs` 每台服务器返回 `procs` 由 Top 3 调整为 Top 5（`TOP_N=5`，仍按 `cpu DESC, pid ASC` 稳定排序；在线过滤规则不变），数据结构不变，向后兼容前端；`/api/live`、`/api/overview/links`、`/api/live/{id}/pulse` 契约不变。
- **总览页布局（`overview.html`）**：主区域由三栏 grid 调整为「左侧统计（跨两行）+ 中间清单/链路 + 右侧详情」+ 底部通栏 `p-tops`（`grid-column: 2 / span 2`、高 176px）；右侧详情压缩 `.dtiles/.dext/.dinfo` 间距与字号（`.dext` 改 3 列单行标签值 + 省略号），图表容器分为 `.hbbox`（`flex:8 1 0; min-height:56px`）与 `.netbox`（`flex:11 1 0; min-height:76px`）；`.p-links` 高度改为 `clamp(168px, 23vh, 214px)`；新增 `.pie-grid/.pie-card/.pie-wrap/.pie-legend` 等样式；`.hb-dot.offline/no_key/not_instrumented` 显式配色；`body.stale` 停止在线心跳动画并弱化数据区。
- **各服务器 Top 5 饼图（`overview.js`）**：`renderPies` 按 `#pieGrid` 宽度计算每屏数量 `clamp(3, floor((w+8)/208), 5)`（1366 宽 4 个、1600 宽 5 个），每台在线服务器一张 Canvas 饼图（扇区=Top5 正 CPU 占比，配色 `#38dbe8/#4f9cf9/#b98cff/#f5c451/#ff8f8f`，中心/头部显示 Top1 百分比，右侧图例列出 Top5 名称与 CPU%）；页码 `第 x/y 页` 与 10s/20s 切换按钮；`updatePieRotation` 以 `interval:pages` 为 key 仅在页数/间隔变化时重建定时器，避免 2s 轮询重置轮播；间隔写入 `localStorage(lm_overview_pie_interval)`；点击饼图卡片调用 `selectServer` 并随 `syncSelection` 高亮。
- **实时刷新一致性（`overview.js`）**：`liveTick` 的 `/api/live`、`/api/overview/top-procs`、`/api/overview/links` 三请求改为独立容错（`/api/live` 失败置 `connectionLost` 与 `body.stale` 并显示重试提示，其余失败返回 null 保留旧值不阻塞 `renderAll`）；`renderAll` 顺序更新 KPI/分布/角色/异常/表格/饼图/详情状态，`linkGraph.setData` 移到 `renderAll` 之后并 `try/catch`；`pulseTick` 成功返回后若 `online` 状态或错误态变化立即调用 `liveTick()` 实现秒级联动，`selectedStatus()` 统一合并 live 列表状态与 pulse，`syncDetailStatus()` 在每次渲染同步详情头部；`api()` 支持 `method/body`，`/api/auth/logout` 改为 POST（修复 405）。
- **多服务器滚动（`linkgraph.js`）**：新增 `.lg-scroll` 滚动容器包裹 Canvas；`prepCanvas(vw,vh)` 支持虚拟画布尺寸；`computeLayout` 在 `servers.length>6 || nodes.length>12` 时采用单行胶片布局（服务器+外部对端等距一行），`draw` 将虚拟画布宽度设为 `max(viewW, nodes*140+100)`，实现横向滚动查看全部节点，少量节点时保持原椭圆力导布局；tooltip 坐标改为相对 stage 的视口坐标（`canvasPos` 仍相对 canvas 内容坐标），保证滚动后悬停/点击命中正确。
- **测试数据与验证**：隔离 mock + 生产 euler-pc 实测；生产 21 台（在线 13、离线 6、未接入 2）验证表格/角色清单/离线/链路均滚动、1600 为 5 饼图/页 3 页、1366 为 4 饼图/页 4 页、10s 自动翻页与 20s 切换正常、模拟网络离线进入 stale 并在恢复后自动续报；生产备份、镜像回退标签与测试脚本位置见 `docs/acceptance.md` §26。

### 11.19 v0.0.9 总览页二次优化：正反链图放大弹窗、离线异常表格、网络速率高度（2026-12-17）
- **正反链图弹窗（`overview.html` / `overview.js`）**：新增 `#lgModal > #lgModalBox > (.lg-modal-head + #linkGraphModal + #lgModalResize)`；默认 90vw×86vh（`min-width:min(620px,94vw)`、`max-width:96vw`、`max-height:94vh`）；`initLinkModal()` 绑定 ✕、遮罩点击、Esc 关闭及右下角 handle 的 `mousedown/mousemove/mouseup` 尺寸调整（写 `box.style.width/height`，由 `ResizeObserver` 驱动图重绘）；`openLinkModal()` 懒创建第二个 `LMonitorServerLinkGraph` 实例（`wrap:#linkGraphModal`），打开时同步主图 filter（`getFilter/setFilter`）、`state.linksData` 与选中 IP（`setSelected`），并 `requestAnimationFrame → resize()`；`liveTick` 中 `state.linksData` 保存最新 `/api/overview/links`，主图与已打开弹窗同步 `setData`；主图 `create({onOpen: openLinkModal})`，面板标题新增「放大 ⤢」按钮 `#btnLinkExpand`；`linkgraph.js` 点击回调新增 `opts.onOpen(hit)`（节点选中 `onSelect` 保留）。
- **链路图布局与坐标（`linkgraph.js`）**：`computeLayout(nodes, edges, mode, cols)` 新增 `mode`：`film`（单行胶片，矮面板 viewH<210）/`grid`（高面板 viewH≥210，列数 `clamp(2..N, floor((max(viewW,480)-100)/150))`，虚拟画布 `vw=max(viewW,cols*150+100)`、`vh=max(viewH,rows*96+60)`）/`ellipse`（≤6 服务器且 ≤12 节点）；`sig` 包含 mode+cols 防串布局；`nameMax` 网格 128 / 胶片 104；`showTip` 改用 `stage.clientWidth/clientHeight` 夹取位置（视口坐标），`canvasPos` 保持 canvas 内容坐标，解决大画布滚动后 tooltip 与点击命中偏差。
- **离线/异常表格（`overview.html` / `overview.js`）**：`.p-alerts` 内改为 `.alertwrap > table.alerttable`（colgroup 32/26/19/23%，thead sticky，tbody#alertList）+ `#alertEmpty`；行结构 `tr.arow[data-id]`（保留 `.arow` 供 `syncSelection` 复用）含四列：`span.an` 名称、`span.aip` IP、`td.ast > .badge` 状态、右对齐 `span.adur` 时长；`td:first-child` 左侧 2px 状态色条（offline #ff7b7b / no_key #f5c451 / not_instrumented #9fb0c9）；行高 20px；空态切换 `alertWrap.hidden/alertEmpty.hidden`；`updateAlertDurations` 时长文本改为纯 `fmtDuration(age)`（title 保留「已离线 …」全文），`aggr` `alertEls` 结构不变。
- **详情图表比例（`overview.html`）**：`.hbbox { flex:7 1 0; min-height:56px }`、`.netbox { flex:16 1 0; min-height:104px }`；1600×900 实测心跳 96px/网络 217px，1366×768 实测心跳 56px/网络 125px；新增全局 `[hidden]{display:none!important}` 保障显隐切换。
- **验证**：Node mock + 生产 Edge CDP 实测（1600/1366）：弹窗 1440×774、28 节点网格一屏 1412×683 显示、悬停 tooltip、节点选中、拖拽缩放 1440×774→1140×594 画布重排 1101×540、Esc/✕/遮罩关闭、主图 filter 反向→弹窗镜像反向（7 链路）均通过；离线表格 8 行 20px 行高在 1366 158px 可见 8 行；饼图 5/4 个每页与 10/20s 轮播复测无回归；无 JS 异常；临时管理员清理。
