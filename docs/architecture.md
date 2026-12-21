# LMonitorServer 架构与开发文档

版本：v2.1.0　更新日期：2026-12-22 00:42:01 +0800　对应 PRD：v2.1.0

## 1. 架构总览

```
探针（Linux systemd / macOS launchd / Windows 计划任务）
   │ HTTPS POST /api/ingest，Header: X-Probe-Key
   ▼
nginx :443（TLS、/api/ingest 限流与体积限制、静态兜底、反代）
   ▼
Uvicorn/FastAPI 127.0.0.1:8080（会话鉴权、CRUD/实时/历史、asyncio 后台任务、静态）
   ▼
SQLite（WAL）/opt/lmonitorserver/data
```

浏览器与探针均经 nginx 到 FastAPI；服务端不主动连接探针（Push）。鸿蒙本期仅登记、无探针。

## 2. 组件职责

| 组件 | 职责 | 关键约束 |
|---|---|---|
| nginx | TLS 终止、`/api/ingest` 限流与体积限制、静态缓存、反代 | 仅暴露 443；`client_max_body_size 1m` |
| FastAPI | 认证、CRUD、上报写入、实时聚合查询、历史查询、静态托管 | 单 worker，asyncio 后台任务 |
| SQLite | 配置与指标持久化 | WAL、`synchronous=NORMAL`、busy_timeout=5000 |
| 探针 | 采集并 Push，本地失败重试 | 5s 周期，不落盘敏感信息 |
| 后台任务 | 离线判定、分钟聚合、保留清理、备份 | 与请求处理解耦，独立异常捕获 |

`app/`：`auth.py`（会话/登录/角色）、`security.py`（同源、响应头）、`servers.py`（CRUD/密钥/安装命令）、`ingest.py`（上报、下载白名单）、`live.py`（实时快照、状态计算）、`overview.py`（top-procs、links）、`history.py`、`error_logs.py`、`jobs.py`、`db.py`（DDL/迁移）、`ferry.py`、`external.py`、`credentials.py`、`remote.py`（SSH/WinRM）、`ops_ssh.py`（Web SSH/RDP）、`audit.py`、`config.py`、`cli.py`。

## 3. 数据模型（DDL）

```
users: id PK, username UNIQUE, password_hash, created_at, last_login_at, failed_count, locked_until
servers: id PK, name, ip UNIQUE, type CHECK IN('openeuler','ubuntu','centos','macos','windows','android','harmonyos'),
  description, key_hash, key_prefix, probe_port DEFAULT 443, enabled DEFAULT 1, last_seen, created_at, updated_at,
  roles DEFAULT '' (v1.5 末尾追加，逗号分隔 db/nginx/web/other)
server_meta: server_id PK, hostname, os, kernel, ips, cpu_model, cpu_vendor, cpu_arch, updated_at
metrics_raw [7 天，5s]: server_id, ts, uptime_s, cpu_pct, cpu_cores, load1, load5, load15, mem_total_kb,
  mem_used_kb, net_rx_kbps, net_tx_kbps; PK(server_id,ts) WITHOUT ROWID; idx_metrics_ts(ts)
metrics_agg [90 天]: server_id, minute_ts=floor(ts/60)*60, cpu_avg, cpu_max, mem_avg, mem_max, rx_avg, tx_avg,
  uptime_max, samples; PK(server_id,minute_ts) WITHOUT ROWID
procs_raw [7 天，Top5]: server_id, ts, pid, name, cmd, user, cpu, mem, state; PK(server_id,ts,pid) WITHOUT ROWID;
  idx_procs_ts(ts)
heartbeats [7 天]: server_id, ts, ok DEFAULT 1; PK(server_id,ts) WITHOUT ROWID; idx_hb_ts(ts)
settings: key PK, value
conns: server_id, ts, peer_ip, direction IN('in','out'), connections, ports;
  PK(server_id,peer_ip,direction) WITHOUT ROWID
error_logs: id PK AUTOINCREMENT, os_type, stage, message, created_by, created_at;
  idx_error_logs_created(created_at DESC, id DESC)
sessions: token_hash PK (只存 SHA-256(token))；过期/撤销 7 天清理
ferry_public_keys: key_id PK (无 id 列), site_key, fingerprint, enabled, previous_fingerprint, rotated_at,
  last_used_at (启用中的公钥 site_key 非空，触发器兜底)
ferry_sites: site_key PK, site_name, latest_seq, last_snapshot_ts, last_import_ts
ferry_packages / ferry_imports: 字段见 4.8.2；导入记录留 180 天 (至少留最近 30 天)
ext_servers / ext_metrics_raw [7 天]: site_key, ext_id, snapshot_ts, 指标列; PK(site_key,ext_id,snapshot_ts) WITHOUT ROWID
ext_metrics_agg [90 天]
server_credentials / login_audit [180 天] / probe_tasks / probe_task_items [90 天]
追加列: users.role DEFAULT 'admin'、server_meta.probe_version (ALTER TABLE 幂等补列)
```

写入：单连接批量事务，每周期一次 commit；查询按 `(server_id, ts)` 区间扫描，历史 >7 天走 `metrics_agg`。全部表由 `init_db()` 以
`CREATE TABLE IF NOT EXISTS` 幂等迁移（`schema_version=2`）。`data/ferry/quarantine/` 包 7 天，数据库备份留 7 份。

## 4. 接口契约

### 4.1 认证

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | body `{username, password}`，成功 Set-Cookie `lmonitorserver_session` |
| POST | `/api/auth/logout` | 清除会话 |
| GET | `/api/auth/me` | 当前用户（含 `role/can_write/site_mode`） |
| POST | `/api/auth/password` | 修改密码 `{old, new}` |

### 4.2 服务器管理（需登录）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/servers?q=&type=&status=&page=` | 列表（分页，含状态与 `roles`） |
| POST | `/api/servers` | 新增；响应含一次性 `key` 与 `install_cmd` |
| PUT | `/api/servers/{id}` | 改名称/IP/类型/描述/角色标签（`roles`） |
| DELETE | `/api/servers/{id}` | 删除并异步清理历史 |
| POST | `/api/servers/{id}/rotate-key` | 轮换密钥，响应含新密钥（仅一次） |

### 4.3 实时与历史（需登录）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/live` | 全部服务器最新快照（卡片汇总） |
| GET | `/api/live/{id}` | 单机实时指标 + Top5 进程 |
| GET | `/api/live/{id}/pulse` | 轻量心跳 `{ts,last_seen,online}`，供 1s 心跳线 |
| GET | `/api/overview/top-procs` | 总览页（v1.5）：在线机最新快照 Top3 CPU 进程（servers.id 升序，每台 cpu 降序、pid 升序） |
| GET | `/api/overview/links` | 正/反链图（v1.6）：`{ts,nodes,edges,peer_limit,hidden_peers}`，节点=全部服务器+外部 Top16 对端 IP，边含 `forward/reverse/connections/ports` |
| GET | `/api/error-logs` | 错误日志列表（v1.7）：`created_at DESC, id DESC`，最多 200 条 `{items,total}` |
| POST | `/api/error-logs` | 保存（v1.7）：`{os_type,stage,message}`；`os_type∈windows/openeuler/ubuntu/centos/macos/other`，阶段 1–300 字、错误信息 1–20000 字，非法 400；返回含 `created_by/created_at` |
| DELETE | `/api/error-logs/{id}` | 删除（v1.7）：不存在 404，返回 `{"ok":true}` |
| GET | `/api/history/{id}?from=&to=` | 曲线数据点，`metric` 取 `cpu/mem/rx/tx/hb`（见 4.7） |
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
响应：`200 {"ok":true,"server_id":3,"ts":...}`；错误码见 6。可选追加 `connections`（11.10）、`probe_version`（11.20）。

限流（红队 r2 / N-09）：应用层主桶按 `X-Probe-Key`（SHA-256 后分桶，默认 60 req/s/探针），
不再按来源 IP 全站共享；另保留来源 IP 600 req/s 的低优先级兜底桶，只用于压制未认证风暴。
nginx 的 `limit_req_zone` 同步改为 `$http_x_probe_key`，反代后不同探针互不占额。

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

仅上述六个白名单文件名可下载，不做目录遍历；`/install/` 前缀在 `session_guard` 放行（与 `/assets/` 同级）。Android 本期无文件（404），帮助页标注"开发中"。

### 4.7 历史查询（需登录，M4 冻结）
```
GET /api/history/{id}?metric=cpu|mem|rx|tx|hb&from=<unix秒>&to=<unix秒>
→ {"server_id":4,"metric":"cpu","unit":"%","source":"raw"|"agg","from":...,"to":...,"bucket":5,"points":[[ts,value],...]}
GET /api/history/{id}/procs?ts=<unix秒>
→ {"ts":<实际取到的快照秒>,"procs":[{pid,name,cmd,user,cpu,mem,state}]}
GET /api/jobs/status
→ {"jobs":[{"name":"agg","last_run":..,"last_ok":..,"last_error":null,"runs":..}, ...]}
```
- 单位：`cpu` `%`（raw `cpu_pct`，agg `cpu_avg`）；`mem` `%`（`mem_used_kb/mem_total_kb*100`，agg `mem_avg`）；`rx`/`tx` `kb/s`；`hb` `次/桶`（`heartbeats` 行数，0 表示无上报）。
- 数据源：`to` 在最近 7 天内且有 raw → `source="raw"`；否则 `metrics_agg`（仅 cpu/mem/rx/tx；`hb` 无聚合，超 7 天返空点）。
- 降采样：`bucket = max(5, ceil((to-from)/600))`，raw 按 `ts/bucket` 分组取均值；agg 按 `minute_ts`。点数上限 1200，超出加倍 bucket 重算。
- `from`/`to` 缺省最近 1 小时；`from >= to` → 400；跨度 > 90 天 → 400；不返回 `key_hash`/`key_prefix`。
- 进程快照：`procs_raw` 中 `ts <= 目标` 的最近一批（同 ts ≤5 条）；±60 秒内无数据返回空数组 + `ts:null`。

### 4.8 v2.0 摆渡与便捷管理接口（2026-12-21 冻结）

写操作 `require_admin`（viewer 403）；读操作允许登录用户；错误体统一
`{"ok":false,"result":"rejected","code":"FERRY_E_*|OPS_E_*","message":"中文说明","steps":[...]}`。
页面路由：`/ferry/pack`→`static/ferry-pack.html`、`/ferry/import`→`static/ferry-import.html`、
`/ops/probe`→`static/ops-probe.html`、`/ops/audit`→`static/ops-audit.html`（未部署 404 `page_not_deployed`）；
站点模式 `LMONITORSERVER_SITE_MODE=standalone|external|internal` 优先于 `settings.ferry.site_mode`。

#### 4.8.1 摆渡包格式（FR-A10～A15）

tar.gz，根目录仅 4 个文件：`manifest.json`、`servers.json`、`metrics.ndjson`、`signature.ed25519`。
`servers.json` 每项：`ext_id`（`srv-<id>`，不可变）、`name`、`ip`、`type`、`roles`、`status`、`last_seen_ts`、`uptime_s`、
`os`、`kernel`、`cpu_arch`、`cpu_model`、`cpu_cores`、`probe_version`；可选 `extra.top_procs`（不含命令行）/`extra.connections`（默认关闭）。
`metrics.ndjson` 每行：`ext_id`、`ts`（桶起点）、`cpu_avg/cpu_max`、`mem_avg/mem_max`、`load1/5/15`、`rx_kbps/tx_kbps`、`uptime_s`；
`24h` 窗口按 1 小时桶，`1period` 单桶。
`manifest.json`：`format_version`(1)、`site_key`、`site_name`、`seq`、`snapshot_ts`、`window_from`、`window_to`、
`generated_at`、`server_count`、`metric_count`、`content_sha256`、`signer_key_id`、`signature_alg`(ed25519)。

```
content_sha256 = sha256( canonical(manifest 去掉 content_sha256) || servers.json || metrics.ndjson )
canonical = JSON 键排序 + 分隔符 (",",":") + UTF-8 + 不转义中文
signature.ed25519 = Base64(Ed25519_sign(content_sha256 的 64 位 hex ASCII 字节))
package_uid = "<site_key>|<seq>|<snapshot_ts>|<content_sha256>"
```

私钥仅存 `data/ferry/signing/<key_id>.key`（0600）；`POST /api/ferry/signing-key` 生成/轮换（新旧 key_id 并存），`GET /api/ferry/signing-key/export` 导出 PEM 公钥。

#### 4.8.2 摆渡接口

```
GET /api/ferry/config → {config:{ferry.*}, site_mode, signing_key, outbox:{package_count,size_bytes,last_pack_at,next_pack_at}, public_key_count}
PUT /api/ferry/config ← 任意 ferry.* 子集（兼容不带 `ferry.` 前缀的键，GET 不带前缀），逐项范围校验，失败 400 中文原因
POST /api/ferry/pack → {task_id}（后台线程，步骤 collect/aggregate/sign/write）
GET /api/ferry/pack/status?task_id= → {status:running|success|failed, steps:[{name,status,message}], result|error}
GET /api/ferry/packages?limit=&before= → {items:[包元数据+file_exists], total}
GET /api/ferry/packages/{package_uid}/download → application/gzip
POST /api/ferry/import?precheck=1|0 ← multipart(file) 或 octet-stream + X-File-Name（也接受 ?mode=precheck / ?dry_run=1）
 → 200 {result:success|duplicate, package_uid, import_id, steps, precheck:{...}}；400/409/413 {result:rejected, code, message, steps}
GET /api/ferry/imports?site=&result=&from=&to=&page=&page_size= → 导入记录（成功/重复/失败）
GET /api/ferry/imports/{id} → 单条 +（管理员）包信息与服务器预览
GET /api/ferry/imports/{id}/download → 该次导入的包（成功在 archive/，失败在 quarantine/，管理员）
GET /api/ferry/public-keys → [{key_id,algorithm,public_key(Base64 raw),fingerprint,enabled,site_key,previous_fingerprint,rotated_at,last_used_at}]
POST /api/ferry/public-keys ← {key_id?,public_key:"Base64 raw32 或 PEM",site_key:"必填",confirm_rotate?,old_fingerprint?}
 → {ok,key_id,fingerprint,site_key,action:created|unchanged|bound|rotated}；缺 site_key → 400 FERRY_E_SITE_REQUIRED
 同 key_id 换材料须 confirm_rotate=1 且 old_fingerprint 匹配，否则 409 FERRY_E_KEY_EXISTS
PUT /api/ferry/public-keys/{key_id} ← {action:"bind",site_key,confirm?} / {action:"unbind",confirm:true}
 → 换绑/解绑（解绑同时停用），写 public_key_bind / public_key_unbind 审计
DELETE /api/ferry/public-keys/{key_id} → 停用（软删除，保留指纹审计）
GET /api/ferry/sites → 站点 latest_seq/last_snapshot_ts/last_import_ts/data_stale
POST /api/ferry/sites/{site_key}/reset-seq ← {latest_seq,reason,confirm:true}
 → 下调 latest_seq（须小于当前值），清理 last_snapshot_ts 与 ext_servers 超前序号，写 ferry_seq_reset 审计
```

导入校验顺序固定：**格式与路径安全 → 版本 → 站点 → 内容摘要 → 公钥存在 → 签名 → 重复/序号冲突 → 数据字段**；任一步失败
不写业务数据，失败包进 `data/ferry/quarantine/`，成功包进 `archive/`。`ext_id` 重复、IP/类型非法、`ts` 越界、计数不符判
`FERRY_E_DATA`；重复包 200 `result=duplicate` 不重复写入；同站点同 `seq` 不同内容判 `FERRY_E_SEQ_CONFLICT`(409)。

#### 4.8.3 外网快照与离线判定（FR-A27～A39）

```
GET /api/external/live
→ {ts, is_snapshot:true, offline_rules:{offline_pack_threshold,offline_hours,site_stale_hours},
   has_data, sites:[{site_key, site_name, latest_seq, last_snapshot_ts, last_import_ts,
                     data_stale, stale_reason, server_count, online_count, offline_count, missing_count,
                     servers:[{id, ext_id, name, ip, type, roles, status, status_reason,
                               snapshot_status, missed_packs, hours_since_seen, data_cutoff_ts,
                               probe_version, os, kernel, cpu_arch, cpu_model, metrics:{...},
                               can_operate:false, operate_hint}]}]}
GET /api/external/servers/{id}          → {server:{...,package:{seq,snapshot_ts,imported_at,...},site:{...},note}}
GET /api/external/servers/{id}/trend?range=24h|7d → {granularity:"snapshot", points:[{ts,cpu_avg,...}], empty, empty_text}
```

判定（Q-09）：`missed = latest_seq - last_seen_seq`、`hours = (last_snapshot_ts - last_seen_snapshot_ts)/3600`；`missed >= 20` **或**
`hours > 48` → `offline`（先到者，`status_reason` 说明命中哪条）；`1 <= missed < 20` 且未超时 → `missing`；否则取包内
`last_status`；站点级 `now - last_snapshot_ts > site_stale_hours` → `data_stale=true`。导入侧：`seq` 须严格大于同站点
`latest_seq` 且跨度 ≤ `ferry.max_seq_jump`（默认 72，小时包≈3 天；越界 400 `FERRY_E_SEQ_RANGE`）；`snapshot_ts` 超前超
`ferry.max_snapshot_skew_hours`（24h）或早于 `ferry.max_package_age_days`（30 天）→ 400 `FERRY_E_TIME_DRIFT`；可用性优先现场
把 `max_seq_jump` 设为 `< offline_pack_threshold`；序号被污染时用 `reset-seq`（API/CLI）下调并写审计。外网服务器 `can_operate=false`。

#### 4.8.4 运维凭据（FR-B1～B6）

```
GET    /api/servers/{id}/credential      → {configured,username,auth_type,updated_at,updated_by,last_used_at,last_result,ssh_host_key,has_passphrase}
PUT    /api/servers/{id}/credential      ← {username,auth_type:password|ssh_key,password?,private_key?,passphrase?,ssh_host_key?}
DELETE /api/servers/{id}/credential      → {ok:true}
POST   /api/servers/{id}/credential/test → {ok,code,message,reachable,authenticated,elapsed_ms,detail}
```

密文 `b"LMCRED1" + nonce(12) + AESGCM(payload)`，密钥 = SHA-256(`secret.key` + `|lmonitorserver/credential/v1`)；永不回显密码/私钥
（只返 `has_passphrase`）。Windows 仅密码（WinRM）；Linux/macOS 支持密码或私钥。SSH 指纹 TOFU：首连保存 `ssh_host_key`，
不一致返回 `OPS_E_HOSTKEY`。`python -m app.cli rekey-credentials --old-secret-file <path>` 换密钥后重加密全部凭据。

#### 4.8.5 Web SSH 与 RDP（FR-B7～B13）

```
POST /api/ops/ssh/sessions ← {server_id, cols?, rows?}
→ {session_id, ws_url:"/ws/ssh/<sid>?token=...", expires_at, idle_timeout_s, server:{...}, username, audit_note}
GET  /api/ops/sessions                  → 活跃会话（仅内存）
POST /api/ops/sessions/{sid}/disconnect → 管理员强制断开
POST /api/ops/rdp/{server_id}           → {token,file_name,download_url,expires_at,server,username,howto}；可选 {resolution:"1920x1080"}，缺省 1366×768
GET  /api/ops/rdp/{token}/file          → application/x-rdp（一次性，120s 过期）
```

校验三件套：会话 Cookie + admin + 一次性 token（120s 内首连、用后失效）。拒绝先 accept 再以业务码关闭（P3-R09）：`4401` 未登录/
非管理员、`4403` token 无效、`4408` token 过期、`4409` 已使用/已结束；连接失败 `4500`、凭据/服务器缺失 `4404`。并发槽统计
`pending`/`connecting`/`active`，超时未连的 pending 由 60s 清理任务与创建/列表/断接口释放；会话表上限 500，超出 503。帧协议：
客户端 `{"type":"input","data":...}` / `{"type":"resize","cols":..,"rows":..}` / `{"type":"ping"}`；服务端 `{"type":"ready"}` /
`{"type":"output","data":...}` / `{"type":"exit","code":4500,"message":...}` / `{"type":"pong"}`。空闲 15 分钟（`ops.ssh_idle_minutes`）
断开，同机并发上限 3（`ops.ssh_max_sessions`）。`.rdp` 只含地址、用户名、`prompt for credentials:i:1`，不写密码，关剪贴板/驱动器
重定向；文件名只保留 `[A-Za-z0-9._-]`，服务器名拒绝控制字符与引号（P3-R10）。

#### 4.8.6 远程操作审计（FR-B14～B18，页面名“操作审计”）

```
GET /api/ops/audit?from=&to=&user=&server=&protocol=&result=&page=&page_size=
→ {items:[{id,ts,username,source_ip,action,action_label,server_id,server_name,server_ip,
           protocol,result,session_id,duration_s,detail}], total, page, page_size}
GET /api/ops/audit/export?<同筛选>  → text/csv（最多 5 万行）
GET /api/ops/audit/{id}             → {item, note:"按需求不做录屏与命令级审计"}
```

`action ∈ web_ssh|rdp_file|probe_install|probe_upgrade|probe_uninstall|credential_create|credential_update|credential_delete|session_disconnect|public_key_upload|public_key_rotate|public_key_disable|public_key_bind|public_key_unbind|ferry_seq_reset|winrm_verify`；
**不记录命令、键盘、屏幕内容**；无修改/删除接口，仅按保留期清理。覆盖 Web SSH、RDP、探针任务、凭据、摆渡公钥/序号，
**不含控制台账号密码登录**（其限流见 `/api/auth/login` 与 journald）。来源 IP 采信规则见 4.8.9（P3-R07）。探针任务只写一条
任务级 `probe_*` 审计（`session_id=task_id`），逐台只写最终结果（P3-R08）；`audit.finish` 在 UPDATE 命中 0 行时按会话上下文
补写结束记录（N-04），未连接即过期的会话也落 `web_ssh/failed`。

#### 4.8.7 探针远程管理（FR-B19～B28）

```
GET  /api/ops/probe/versions       → {target_version, platforms:[{platform,version,available,size_bytes,installer}], methods, public_base}
POST /api/ops/probe/precheck       ← {server_ids, action} → {items:[{server_id,ok,code,current_version,target_version,checks:[{name,status,message}]}], all_ok}
POST /api/ops/probe/tasks          ← {action:install|upgrade|uninstall, server_ids, version?, concurrency?} → {task_id,...}
GET  /api/ops/probe/tasks?limit=20 → 最近任务列表（viewer 可看）
GET  /api/ops/probe/tasks/{task_id}→ {task:{status,...}, items:[{server_id,status,step,progress,from_version,to_version,error_code,log[]}]}
POST /api/ops/probe/tasks/{task_id}/cancel → 停止派发新目标（已开始的不强杀）
GET  /api/ops/probe/winrm-guide?server_id= → 被动：{tcp:{5985,5986}, wsman, commands, notes}（不使用凭据）
POST /api/ops/probe/winrm-guide/verify?server_id= → 主动认证并写 winrm_verify 审计
     → {tcp, wsman:{ok,scheme,message}, authenticated, admin, ready, reachable, commands, notes}
```

Linux 走 SSH（paramiko），上传 `install.sh` 与探针到 `/tmp/lmonitorserver-ops-*`，密钥写 0600 文件经 `--key-file` 传入（不进
argv/日志）；Windows 走 WinRM（pywinrm），文件分块写入 `C:\Windows\Temp\...`，密钥文件 `icacls` 收紧到 SYSTEM/Administrators。
同机同刻仅一个任务（`OPS_E_BUSY`，409）；任务中断（进程重启）启动时落 `failed`。安装/升级现场生成新密钥并立即下发（明文
不落库），失败回滚旧 `key_hash`。WinRM 未开启返回引导命令（`Enable-PSRemoting`、`TrustedHosts`、`Test-WSMan`）。

#### 4.8.8 前后端联调对齐（2026-12-21）

兼容层（不改 4.8.2/4.8.9 语义）：
- `/api/ferry/config` 另返 `site_key/site_name/stats`（外网 stats=latest_seq/last_pack_at/next_pack_at/package_count/outbox_bytes；内网 stats=latest_seq/last_snapshot_ts/last_import_at/last_seq/last_site_key/imported_count/imported_7d/duplicate_count/rejected_count），`window` 输出 `1p`、PUT 兼容 `1period`；`pack/status` 加 `task_id/progress/package/error_code/message`；预检 `result=ready` + `checks`（8 步：选择包/摘要/验签/站点序号/版本/去重/字段/汇总）；导入均带 `package`，正式导入另有 `duration_ms/imported_at/server_count/metric_count`。
- `key_id` 由指纹派生 `ed25519-<前16位>`；`/api/external/servers/{id}`、`/trend` 的 `{id}` 兼容 `ext_id`；审计 `protocol` 输出 `ssh|rdp|probe|credential|disconnect`（真实通道在 `transport`），结果 `success|fail|running` 并保留 `result_raw`；探针任务详情另返扁平字段与 `message/duration_ms`，`/versions` 加 `versions`；Web SSH 数据帧为纯文本双向原样传输并兼容 JSON 控制帧；`/api/servers` 加 `probe_version`。
- 验签兜底按 `created_at DESC, rowid DESC` 排序；导入链路 `sqlite3.Error` 兜底 400 `FERRY_E_FORMAT`；审计导出中和 CSV 公式注入（首字符属 `= + - @ TAB CR` 时前置单引号）。

#### 4.8.9 会话与安全加固（蓝队一期，2026-12-21）

- **会话可吊销（P2-R03）**：`sessions` 以 `token_hash` 为主键只存 SHA-256；鉴权校验签名 + 有效期 + 库内会话（未撤销、`enabled=1`）。登出撤销当前会话；改密撤销该用户全部会话并换发；`python -m app.cli set-password`、`set-status --username X --disabled 1` 立即撤销。
- **同源校验（P3-R06）**：写请求 `Origin/Referer` 按 scheme+host+port 与本站 Host、`LMONITORSERVER_PUBLIC_BASE` 比对，不符 403；无来源头的命令行与探针放行。
- **只读拦截（P4-R18）**：viewer 写请求在路由与字段校验前 403。
- **可信代理（P3-R07）**：仅 `LMONITORSERVER_TRUST_PROXY=1` 且命中 `LMONITORSERVER_TRUSTED_PROXIES`（CIDR，缺省仅回环）时采信 `X-Real-IP`。
- **登录防护（P4-R19）**：同 IP 10 分钟失败 20 次 429；不存在用户同样执行 scrypt。
- **响应头（P4-R23/R17）**：CSP `frame-ancestors 'none'`、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: same-origin`；`/api/*` 为 `Cache-Control: no-store`；`/favicon.ico` 空图标。
- **模式守卫（P3-R14）**：`/ferry/pack` 仅 `external`、`/ferry/import` 仅非 `external`，否则 403 JSON。
- **体积前置拒绝（P3-R15）**：先查 `Content-Length`，再按字节流式中断（`_receive` 计数 + `max_part_size`），写 `FERRY_E_SIZE`。
- **WinRM（P4-R22/R16）**：`LMONITORSERVER_WINRM_TLS=validate`、`LMONITORSERVER_WINRM_HTTPS_ONLY=1`（关 5985 明文回退）；应用内缺省 `ignore`，部署清单已固化 validate + HTTPS_ONLY=1；自签现场把 CA 配入 `vendor/certifi/cacert.pem` 或设 `REQUESTS_CA_BUNDLE`（见 `docs/deploy.md` §8.1）。

#### 4.8.10 红队第二轮整改（2026-12-21）

N-01 公钥必须绑定 `site_key`（触发器兜底，未绑定 400 `FERRY_E_KEY_UNBOUND`，删除 TOFU 回写，bind/unbind 见 4.8.2）；N-02 序号
复位只允许下调（见 4.8.2）；N-03 `ferry.max_seq_jump` 默认 500→72（见 4.8.3）；N-04 审计补写结束记录（见 4.8.6）；N-09 ingest
按探针密钥分桶（见 4.4）；R-16 部署清单固化 `WINRM_TLS=validate`、`WINRM_HTTPS_ONLY=1`、`TRUST_PROXY/TRUSTED_PROXIES`（见 4.8.9）。

## 5. 后台任务

| 任务 | 周期 | 逻辑 |
|---|---|---|
| 离线检测 | 无独立任务 | 状态在读接口实时计算（11.3） |
| 分钟聚合 | 60s | 上一完整分钟 raw 幂等 UPSERT 进 `metrics_agg`（cpu_avg/max、mem_avg/max、rx_avg、tx_avg、uptime_max、samples） |
| 保留清理 | 1h | 按第 3 节保留策略删除（分批 LIMIT 5000） |
| 备份 | 每日 | `sqlite3` 在线备份到 `/opt/lmonitorserver/backup/lmonitorserver-YYYYMMDD.db`，留 7 份 |
| 外网自动打包 | 60s 检查 | 仅 `site_mode=external` 且 `ferry.pack_enabled=1`；到点（每小时第 N 分 / 每天 H:M）打包，同时点去重；失败写 jobs.log 与 `ferry.last_pack_error` |
| 会话/令牌清理 | 60s | 过期未连 Web SSH pending 置 expired 释放并发槽；删过期 RDP 令牌；删过期/撤销超 7 天的 sessions（P2-R04/P2-R03） |

任务均为 asyncio 循环 + 独立 try/except，异常写 `/opt/lmonitorserver/logs/jobs.log` 并更新内存状态（`GET /api/jobs/status` 查 `last_run/last_ok/last_error/runs`）。SQLite 操作放线程（`asyncio.to_thread`），禁止在事件循环里做同步长事务。

## 6. 错误码

| HTTP | 场景 |
|---|---|
| 400 | 参数非法（IP 格式、类型非法）、摆渡包格式/摘要/签名/站点/版本/数据非法 |
| 401 | 未登录 / 探针密钥缺失或错误 |
| 403 | viewer 写操作；写操作 Origin/Referer 与本站不一致 |
| 404 | 服务器、包/公钥/审计记录不存在、页面未部署 |
| 409 | IP 已存在；`FERRY_E_SEQ_CONFLICT`；`OPS_E_BUSY`；SSH 会话超限 |
| 413 | 上报体过大（>1MB）；摆渡包超过 `ferry.max_package_mb` |
| 429 | 上报/登录频率超限 |
| 500 | 服务端异常（日志含 request_id） |
v2.0 业务错误码（响应体 `code`）：

```
FERRY_E_FORMAT 包结构/JSON/路径安全不合法；FERRY_E_VERSION format_version 高于本侧支持；FERRY_E_SIZE 包大小超限；
FERRY_E_CHECKSUM 内容摘要不一致；FERRY_E_SIGNATURE 验签失败；FERRY_E_KEY_UNKNOWN signer_key_id 未导入或已停用（不回退其它公钥）；
FERRY_E_KEY_EXISTS 同 key_id 已有不同公钥/站点，需显式轮换或换绑（409）；FERRY_E_KEY_UNBOUND 公钥未绑定站点；
FERRY_E_SITE_REQUIRED 上传公钥缺少合法 site_key；FERRY_E_SITE_UNKNOWN 复位序号时站点不存在（404）；
FERRY_E_SITE_MISMATCH 站点标识不匹配或公钥归属站点与包站点不一致；FERRY_E_DUPLICATE 重复包（200，跳过写入）；
FERRY_E_SEQ_CONFLICT 同站点同序号不同内容（409）；FERRY_E_SEQ_RANGE 序号回退/重放或单包跨度超 ferry.max_seq_jump；
FERRY_E_TIME_DRIFT 快照早于最新、超前超窗口或超 ferry.max_package_age_days；FERRY_E_DATA 字段/计数/时间窗口不合法；
OPS_E_NO_CREDENTIAL 未配置运维凭据；OPS_E_UNREACHABLE 目标端口不可达/超时；OPS_E_AUTH SSH/WinRM 认证失败；
OPS_E_HOSTKEY SSH 主机指纹与已保存不一致；OPS_E_WINRM WinRM 未启用或端口不通；OPS_E_PRECHECK 预检查/安装校验未通过；
OPS_E_BUSY 该服务器已有任务进行中；OPS_E_UNSUPPORTED 服务端缺少 SSH/WinRM 组件
```

## 7. 安全设计

1. 密码：scrypt（N=2^14）+ 随机盐，禁止 MD5/SHA1。
2. 会话：签名令牌（itsdangerous）+ 会话表（4.8.9）；Cookie `HttpOnly; Secure; SameSite=Lax`，12 小时。
3. 探针密钥：24 字节随机（hex 48 位），库中仅存 SHA-256，常量时间比较；创建/轮换后仅展示一次。
4. CSRF：写操作校验 `Origin/Referer` 同源（见 4.8.9 P3-R06），配合 SameSite。
5. 上报限流：见 4.4（nginx 按 `$http_x_probe_key` 分桶 + 应用层每密钥 60req/s + 来源 IP 600req/s 兜底）。
6. 部署：Uvicorn 仅 127.0.0.1；防火墙仅放行 443/22；`/docs` 生产关闭或限内网。
7. 审计：服务器增删改、密钥轮换及远程操作写审计（v1.1 落文件日志，v2.0 起写 `login_audit` 表）。

## 8. 部署方案（euler-pc）

| 项 | 值 |
|---|---|
| 代码目录 | `/opt/lmonitorserver` |
| Python | 系统 python3 + venv |
| 服务 | `lmonitorserver.service`（uvicorn app.main:app --host 127.0.0.1 --port 8080） |
| 数据库 | `/opt/lmonitorserver/data/lmonitorserver.db` |
| 日志 | `/opt/lmonitorserver/logs/app.log` |
| nginx | 新增 443 站点，root 指向 `/opt/lmonitorserver/app/static`，`/api/` 反代 8080 |
| 证书 | 自签（SAN 含 192.0.2.10、主机名） |
| 初始化 | `python -m app.cli init-db`、`create-admin` |

上线顺序：备份旧数据 → 删除旧服务/目录 → 部署新服务 → nginx 切换 → 冒烟验收。

## 9. 前端结构（零构建）

```
static/  login.html、index.html（看板）、servers.html（清单 CRUD）、history.html、help.html、overview.html（总览）、app.css
         js/dashboard.js（2s 轮询、1s 心跳线）、history.js（Canvas 折线）、overview.js（KPI/分布/详情/迷你图）、help.js
```

共享组件 `/assets/linkgraph.js`（正/反链图）、`/assets/errorlog.js`（错误日志采集框）。图表全部 Canvas 手绘，无构建链与 CDN 依赖。

### 9.1 看板交互约定（v1.2）
- 左侧服务器列表**单列纵向**，卡片只显示名称、IP、类型、状态、心跳灯（指标仅在右侧详情区）。
- 心跳灯：绿/白交替圆点，**间隔 = 该机实测上报间隔**（连续两次 `last_seen` 差值，夹在 1–10 秒，未知取 5 秒）；`offline`/`no_key`/`not_instrumented` 常亮灰。
- 右侧详情区：CPU%/内存/↓/↑ 四项卡、心跳图（1s 采样）、网络双折线（初始取近 10 分钟历史再增量追加）、扩展信息（主机名/操作系统/内核/CPU 架构/型号/厂家，未采集显示“—”）、Top5 进程表。
- 左右分栏可拖拽调宽（存 localStorage）；右上角菜单：`状态总览`(/overview)、`帮助`(/help)、`历史查询`(/history)、`服务器管理`(/servers)、`退出登录`。
- **静态资源缓存**（详见 `docs/perf-loading.md`）：HTML `Cache-Control: no-cache`（+ 弱 ETag，304）；`/assets/*` 内存常驻并预压缩（gzip，有 brotli 时并预生成 br），**带 `?v=<版本>` 返回 `public, max-age=31536000, immutable`**，不带版本号 `public, max-age=300`——所有静态引用必须带 `?v=`；首屏内联 `window.__BOOT__`（`/api/live`、`/api/auth/me`、`/api/external/live`）与 `app.css`+`v2.css`，`dashboard.js` 在 `load` 后接管。

### 9.2 服务器状态总览页约定（v1.5 改版，v1.6 增加链图）
- 页面：`GET /overview` → `overview.html`（需登录，注册在 `PAGES`，受 `session_guard` 保护），脚本 `/assets/overview.js?v=<版本>`；CSS 内联，不引第三方库/CDN。
- 布局：顶栏 + KPI 8 卡（纳管、在线含在线率、离线、未配置密钥、未接入探针、平均下行、平均上行、最高占用进程）+ 左栏（分布环形图、角色清单、离线/异常清单）+ 中栏清单表格（名称/IP/CPU/内存/↑/↓/运行时长/负载）+ 右栏详情（指标卡、扩展信息、心跳与网络折线）+ 进程 Top3 柱状图；`.p-links`（`flex:0 0 214px`）与 `.linkpanel`（186px）复用 `linkgraph.js`；1366×768 单屏可用。
- 轮询：`/api/live` 2s、`/api/overview/top-procs` 2s（未登录 401）、`/api/live/{id}` 2s、`/api/live/{id}/pulse` 1s；`/api/history/{id}?metric=hb` 预载近 60s 心跳桶、`metric=rx|tx` 预载近 10min 网络曲线；全局 1s 刷新离线时长，折线每 1s 滑窗。
- 状态：`online` 高亮；`offline`/`no_key`/`not_instrumented` 降透明度并给原因与空数据占位；首次进入选中首台在线机；选中机被删除时取消选择。
- 角色标签：`servers.roles TEXT NOT NULL DEFAULT ''`（`db,nginx,web,other`）；`POST/PUT /api/servers` 接收 `roles` 数组（非法 400）；`/api/live` 卡片与 `/api/servers` 返回 `roles`；管理页多选并在名称列展示徽标。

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
- `app.mount("/assets", StaticFiles(directory=app/static))`，URL `/assets/x.js` → `app/static/x.js`；禁止创建 `app/static/assets/`（否则 `/assets/assets/` 双前缀，M1 已踩坑）。

### 11.2 会话与接口鉴权
- 会话 Cookie：`lmonitorserver_session`，HttpOnly + Secure + SameSite=Lax，12 小时。
- `app/main.py` 的 `session_guard`：未登录页面 303 跳 `/login`，未登录 API 返回 401 JSON。
- 新路由只需 `include_router`，不重复实现鉴权；取当前用户用 `app.auth.require_user(request)`。
- 公开白名单：`/login`、`/assets/*`、`/install/*`（M3 起）、`/api/health`、`/api/auth/login`、`/api/ingest`。

### 11.3 服务器密钥与状态（M2 契约）
- 密钥：24 字节随机 → 48 位 hex；库中只存 `sha256(key)` 与 `key_prefix`（前 6 位）；明文只在「新增」「轮换密钥」响应出现一次，列表/详情永不返回。
- 状态为计算值，不落库：`type IN ('harmonyos','android')` → `not_instrumented`；`key_hash IS NULL` → `no_key`；`now - last_seen <= 15s` → `online`；其余（含 `last_seen` 为空）→ `offline`。
- 删除服务器时同事务清理 `metrics_raw / metrics_agg / procs_raw / heartbeats / server_meta / conns`。
- 安装命令：Linux（openeuler/ubuntu/centos）用 `/install/linux.sh`，macOS 用 `/install/macos.sh`（均见 4.5 示例，launchd 守护）；Windows 用 `/install/windows.ps1`（PowerShell 一行：TLS1.2 → 清空旧证书回调 → `Add-Type` 的 .NET `ICertificatePolicy` → `iwr` 下载 → `powershell -ExecutionPolicy Bypass -File install.ps1 -Server ... -Key ...`，需管理员权限注册计划任务）；android/harmonyos 无脚本、不生成命令。

### 11.4 运行环境记录

| 项 | 值 |
|---|---|
| venv | `/opt/lmonitorserver/venv`（Python 3.11–3.14，FastAPI 0.167.0，Uvicorn 0.56.0） |
| 依赖源 | 直连 PyPI 超时，统一用清华镜像 `-i https://pypi.tuna.tsinghua.edu.cn/simple` |
| 服务单元 | `lmonitorserver.service`，用户 `lmonitorserver`，`Restart=always` |
| 反向代理 | nginx 443 全量转发 `127.0.0.1:8080`，自签证书 `/etc/nginx/ssl/euler-pc.*`；定稿 `deploy/nginx.conf`（`/api/ingest` 按 `$http_x_probe_key` 分桶 30r/s burst 60、`/assets/` 缓存 1h、gzip、安全头、`server_tokens off`、未启用 HSTS；nginx ≥1.25.1 的 `http2` 弃用改法见 `docs/deploy.md` §3.8） |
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
- `POST /api/ingest` 鉴权：取 `X-Probe-Key`（缺失 401）→ `sha256` 与 `servers.key_hash` 常量时间比较（不符 401）→ 校验 body（非法 JSON/超 1MB → 400/413）→ 同 `server_id` 距上次成功写入 <1s → 429。
- 时间以服务端 `int(time.time())` 为准，忽略探针 `ts`。单事务写入：`metrics_raw` + `procs_raw`（Top5）+ `heartbeats` + `server_meta` UPSERT + `servers.last_seen`（带 `connections` 时同事务整体替换 `conns`）。
- 响应固定 `{"ok":true,"server_id":<id>,"ts":<server_ts>}`；任何错误都不写库。
- `/api/live` 的 `metrics` 允许 `null`；`status` 按 11.3 实时计算；接口不得返回 `key_hash`/`key_prefix` 之外的密钥信息。
- 前端节奏：`/api/live` 2s、`/api/live/{id}` 2s、`/api/live/{id}/pulse` 1s。

### 11.7 容器化交付约定（2026-12-17 新增）
- 形态：单容器 app 直连 TLS 443（80 由应用内 301 跳 HTTPS），不用 nginx；gzip 由 `GZipMiddleware`、上报限流由 `ingest.py` 承担。
- 镜像：`python:3.11-slim-bookworm`，按 `TARGETARCH`（amd64→x86_64、arm64→aarch64）把 `wheels/<arch>/*.whl` 解包到 `/opt/lmonitorserver/vendor`（不调 pip、不联网），`ENV PYTHONPATH=/opt/lmonitorserver/vendor`。
- 入口：`docker/entrypoint.sh` root 启动 → 修挂载目录属主 → `lmonitorserver` 用户 `init-db`、首次建管理员（`LMONITORSERVER_ADMIN_PASSWORD` 缺省随机打印）、按 `LMONITORSERVER_CERT_IP`/`LMONITORSERVER_PUBLIC_BASE` 生成自签证书 → `setpriv` 降权跑 Uvicorn（`--host 0.0.0.0 --port 443 --ssl-keyfile/--ssl-certfile --proxy-headers`）。
- 环境变量：`LMONITORSERVER_PUBLIC_BASE`、`LMONITORSERVER_CERT_IP`、`LMONITORSERVER_ADMIN_USER`、`LMONITORSERVER_ADMIN_PASSWORD` 由 compose 传入容器；`LMONITORSERVER_IMAGE`、`LMONITORSERVER_HTTPS_PORT`、`LMONITORSERVER_HTTP_PORT`、`LMONITORSERVER_STATE_DIR` 用于端口映射与卷挂载。
- 持久化：`${LMONITORSERVER_STATE_DIR:-./lmonitorserver}/{data,logs,backup,ssl}` 挂载到 `/opt/lmonitorserver/{data,logs,backup}`、`/etc/lmonitorserver/ssl`。
- 交付物：`Dockerfile`、`docker-compose.yml`、`docker/install.sh`、`docker/build-offline.sh`（`docker save`）、`docker/README.md`；根级 `wheels/` 为构建依赖源。

### 11.8–11.19 版本演进（v1.4.0 → v0.0.9，2026-12-17）

| 小节 / 版本 | 变更要点 | 涉及契约 |
|---|---|---|
| 11.8 v1.4.0 | 新增 `/overview`，菜单加「状态总览」，版本统一 1.4.0 | 无 |
| 11.9 v1.5.0 | 总览页改版；`servers.roles` 加列 + 迁移 `_migrate_server_roles`、`SERVER_ROLES`/`parse_roles`/`join_roles`；`install.sh --upgrade` 先去同名旧容器 | `GET /api/overview/top-procs` |
| 11.10 v1.6.0 | `conns` 表、`linkgraph.js`、探针 `collect_connections()` | 可选 `connections`（≤200 条，空数组清空）；`GET /api/overview/links` |
| 11.11–11.13 v1.6.1–1.6.3 | Windows 命令补 TLS1.2 与 `$ErrorActionPreference='Stop'`；证书回调改 `Add-Type` 的 `ICertificatePolicy`（`LMonitorServerTrustAllCerts`） | 无 |
| 11.14–11.16 v1.7.0/1.7.1/0.0.9 | `error_logs` 表 + `error_logs.py` + `errorlog.js`；设 `CertificatePolicy` 前清空 `ServerCertificateValidationCallback` | `/api/error-logs` |
| 11.17 v0.0.9 | 更名 LMonitorServer、重置 0.0.9、冻结 `2026-12-17 22:36:16 +0800`；前缀 `LMONITORSERVER_`；路径/服务小写 `lmonitorserver`；`install.sh` 优先 `runuser` | `VERSION_DATE`、`/api/health.version_date` |
| 11.18–11.19 v0.0.9 | `p-tops` 与 Top5 饼图轮播（10s/20s）；`liveTick` 独立容错 + `body.stale`；链图弹窗 `#lgModal`、`computeLayout` 增 `film/grid/ellipse` | `top-procs` 改 Top5（`TOP_N=5`）；`/api/auth/logout` 改 POST |

### 11.20 v2.0.0 一期后端：跨隔离摆渡与便捷管理（2026-12-21）

- **数据库**：`app/db.py` 幂等迁移 `schema_version=2`，追加表见第 3 节。
- **模块**：见第 2 节；`jobs.py` 扩清理并新增外网打包循环，`main.py` 挂新路由与写操作同源校验，`cli.py` 加 `--role`、`set-role`、`rekey-credentials`。
- **新增配置项**（`GET/PUT /api/ferry/config`）：`site_mode`、`site_key`、`site_name`、`pack_enabled`、`pack_interval`(hour/day/off)、`pack_minute`、`pack_hour`、`retain_mode`(count/days)、`retain_packages`(3-365)、`retain_days`(3-365)、`window`(1period/24h)、`include_top_procs`、`include_connections`、`max_package_mb`(1-128)、`offline_pack_threshold`(20)、`offline_hours`(48)、`site_stale_hours`(48)、`import_retain_days`、`public_key_retain_days`；运维项 `ops.ssh_idle_minutes`、`ops.ssh_max_sessions`、`ops.probe_concurrency`、`ops.audit_retain_days`。
- **新增环境变量**：`LMONITORSERVER_SITE_MODE`（优先于配置表）、`LMONITORSERVER_FERRY_DIR`（默认 `/opt/lmonitorserver/data/ferry`，含 `signing/ outbox/ archive/ quarantine/ tmp/`）。
- **依赖（离线 wheels 双架构已补）**：`python-multipart`、`paramiko`+`bcrypt`+`pynacl`、`pywinrm`+`requests`+`requests-ntlm`+`pyspnego`+`xmltodict`+`urllib3`+`certifi`+`charset-normalizer`；缺失时相关能力返回 `OPS_E_UNSUPPORTED`。
- **探针改造**：三平台探针新增 `probe_version`（`PROBE_VERSION`/`$ProbeVersion = '2.0.0'`）；`install.sh`/`install.ps1` 新增 `--key-file`/`-KeyFile`。
- **前端并行约定**：`static/ferry-pack.html`、`static/ferry-import.html`、`static/ops-probe.html`、`static/ops-audit.html` 对应 `/ferry/pack`、`/ferry/import`、`/ops/probe`、`/ops/audit`；未改动 `app/static` 既有文件。
- **自检**：`python3 -m py_compile app/*.py` 通过；双实例跑通打包→导出公钥→导入→重复包→篡改/未知公钥拒绝→离线边界（19 包 missing/20 包 offline/49h offline/站点 stale）→凭据与 .rdp→审计→任务冲突（用例见 `docs/acceptance.md` §v2.0）。
