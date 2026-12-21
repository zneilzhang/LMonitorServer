# LMonitorServer 验收报告

验收对象：多服务器监控系统 LMonitorServer（euler-pc，openEuler 24.03 LTS-SP3，`192.0.2.10`）。下文按里程碑/版本顺序记录，各节日期为当时取证日期。

## 1. 验收范围与方法

| 项 | 内容 |
|---|---|
| 覆盖里程碑 | M0 环境清理、M1 基础平台、M2 服务器管理、M3 探针与实时看板、M4 历史与数据治理、M5 上线收敛 |
| 验收方式 | 代码审查 + 真实接口验证 + 真实探针上报 + 落库核对 + 无头浏览器截图 + 主机重启回滚演练 |
| 验证入口 | 统一 `https://127.0.0.1`（nginx 443 反代），不使用 8080 直连 |
| 初始取证 | v1.0：2026-12-11 23:50 ～ 2026-12-12 00:30 |

各版本通用动作（后文只写差异）：自检 `python3 -m py_compile app/*.py`、`bash -n packaging/install.sh`、`node --check`；隔离验证用独立端口 + 独立数据目录，不触碰生产 `/opt/lmonitorserver-docker/state`；升级前 SQLite `.backup` 快照 + `PRAGMA integrity_check`；临时管理员/服务器用完即删，最终 `users=[('admin',)]`；交付包 `sha256sum -c` + 条目数核对、无 `._*`/`.DS_Store`。各版本交付包命名 `dist/lmonitorserver-<版本>-docker-offline.tar.gz` 与 `dist/lmonitorserver-<版本>-offline.tar.gz`，后文只写版本号。

## 2. PRD 验收标准逐条核对

| # | 验收标准 | 证据 |
|---|---|---|
| 1 | 未登录访问 `/`、`/servers`、`/history` 被拦截 | 三者 `303 → /login`；`/api/live` 401 |
| 2 | 安装命令可执行，10 秒内在线 | 安装 0 秒、上线 6 秒；`status=online` |
| 3 | 无密钥/错密钥上报 401 且不产生数据 | 均 401；`metrics_raw` 227 → 227 |
| 4 | 删除服务器后历史 1 分钟内不可查 | `/api/history/{id}` 404；关联表行为 0 |
| 5 | 24 小时多指标曲线、进程回溯 | 五指标 200（`source=raw`，含 `%`/`kb/s`/`次/桶`）；进程 5 条 Top5 |
| 6 | 1366×768 一屏、无横向滚动 | 看板与历史页均在 768px 内完整呈现 |
| 7 | 重启后自启、探针续报 | 三单元 `active`+`enabled`；`metrics_raw=223`、`metrics_agg=14` |
| 8 | 旧系统目录与服务清除 | 旧目录/脚本/单元/静态页均无；8787/8788 未监听；8080 仅 `127.0.0.1` |

**PRD 验收结论：8/8 通过。**

## 3. 各里程碑核查汇总

| 里程碑 | 核查项数 | 关键修复（全部通过） |
|---|---|---|
| M0 | 4 | 旧系统打包备份（14 条目）后清理 |
| M1 | 8 | CLI 工作目录、静态挂载路径（`/assets` ↔ `static/` 根） |
| M2 | 22 | 管理页底部白条（`html{background}`） |
| M3 | 26 | 探针 `PROC_NET` 未定义崩溃、删除漏清 `server_meta`、安装命令缺 `-k` |
| M4 | 20 | 进程表 PID 列截断 |
| M5 | 18 | 见第 4 节 |

## 4. M5 专项核查

| 类别 | 检查项（8 项全部通过） |
|---|---|
| nginx 定稿 | `nginx -t` 通过、reload 无中断 |
| 上报限流 | 200 并发：69 个 401、131 个 503；限流后真实探针正常 |
| 静态优化 | `max-age=3600`；`dashboard.js` gzip 35KB → 9KB |
| 安全头 | `nosniff`、`SAMEORIGIN`、`Referrer-Policy: no-referrer`、`server_tokens off` |
| 备份与还原 | 备份库 `integrity_check` = ok；恢复后 `servers=1`、`metrics_raw=77` |
| 服务与数据 | 三单元 `enabled`+`active`；重启前后 raw/agg 均保留 |
| 文档交付 | `usage.md`、`deploy.md`，无占位符与真实密钥 |
| macOS 真机 | MacBook Pro（macOS 26.7.3 / 内核 25.6.0 / 8 核）`install/macos.sh`：launchd 注册、5 秒上报；CPU 61.4%→27.7%、内存 10.43/16 GB、网速 232.9/204.1 kb/s |

## 5. 安全核查

| 项 | 结论 |
|---|---|
| 探针密钥 | 24 字节随机 → 48 位 hex；库中仅存 SHA-256 与 6 位指纹；明文只在新增/轮换响应出现一次；`/api/live`、`/api/servers` 无 `key_hash`/`key_prefix`，探针日志不输出密钥 |
| 会话 | `lmonitorserver_session`，HttpOnly + Secure + SameSite=Lax，12 小时；连续 5 次密码错误锁定 10 分钟 |
| 边界 | 仅监听 127.0.0.1:8080；对外仅 443（80 跳转）；上报体 1MB 上限 + IP 级限流 |
| 接口暴露 | `/docs`、`/redoc`、`/openapi.json` 全部关闭 |

## 6. 遗留问题与风险

| # | 问题 | 影响/建议 |
|---|---|---|
| 1 | macOS launchd 未做断电/重启演练 | 重启后 `sudo launchctl print system/com.lmonitorserver.probe` 确认 |
| 2 | 鸿蒙本期仅登记不采集 | 状态固定「未接入探针」，PRD 列范围外 |
| 3 | 任务状态（`runs`/`last_ok`）存内存，重启归零 | 短期显示「上次成功 从未」；如需持久化落 `settings` 表 |
| 4 | `logs/jobs.log` 无内置轮转；自动备份按 `lmonitorserver-*.db` 清理 7 份 | `deploy.md` 第 4 节留档 + truncate；手工备份统一 `manual-*` 前缀 |
| 5 | 初始管理员密码 CLI 随机生成 | 交付前 `set-password` 改用户自有密码 |
| 6 | 自签证书首次访问告警 | 未启用 HSTS；`usage.md` 1.2/1.3 节处理方式 |
| 7 | 上报体字段强校验（缺字段 400） | 自研探针须对齐契约（`architecture.md` 已冻结） |

## 7. 交付物清单

| 类别 | 路径 |
|---|---|
| 应用代码 | `app/{main,db,security,auth,cli,servers,ingest,live,history,jobs}.py` |
| 前端 | `app/static/{login,index,servers,history}.html`、`app.css`、`dashboard.js`、`history.js` |
| 探针 | `probes/linux/{lmonitorserver-probe.py,install.sh}`、`probes/macos/{lmonitorserver-probe.py,install.sh}` |
| 部署 | `deploy/lmonitorserver.service`、`deploy/nginx.conf` |
| 文档 | `docs/{memory,prd,architecture,milestones,agents,usage,deploy,acceptance}.md` |

## 8. 完成度与结论

| 维度 | 完成度 | 说明 |
|---|---|---|
| PRD 功能需求（FR-A～FR-F） | 100% | 除鸿蒙采集（范围外）全部实现 |
| PRD 验收标准 | 100%（8/8） | 见第 2 节 |
| 非功能需求（NFR-1～NFR-8） | 90% | NFR-8 的 OpenAPI 按安全要求关闭（`/docs` 不可用） |
| 里程碑（M0～M5） | 100% | 六里程碑全部交付并通过门禁 |
| 文档完备性 | 100% | 需求、架构、计划、调度、使用、部署、验收八份齐全 |

**验收结论：可交付。** 核心链路（登录→看板→服务器管理→密钥与安装→上报→历史→数据治理）真机通过；仅 macOS 重启后守护自启未演练。

## 9. v1.1 变更验收（2026-12-12）

看板改版、7 类服务器类型、Windows 探针、`/help` 全部通过：卡片单列纵向（`mgrid` 残留 0）、心跳灯 1 秒闪动；左栏 340→460px（`localStorage['lmonitorserver.split']`，≤1020px 堆叠）；类型迁移逐字段一致、`ip` UNIQUE 保留、非法类型拒绝、幂等；`/install/windows.ps1`、`/install/probe-windows.ps1` 均 200（UTF-8 BOM）；Android 无密钥、`not_instrumented`。遗留：Windows 探针未真机验证。

## 10. v1.2 变更验收（2026-12-12）

网络双折线、CPU 扩展信息、心跳灯间隔、缓存策略全部通过：双曲线预载 10 分钟再 2s 轮询；心跳灯按 `last_seen` 差值（1–10 秒，未知 5 秒）；扩展信息 `euler-pc` = `aarch64 / Cortex-A53 / ARM`、`mac-client` = `x86_64 / Intel(R) Core(TM) i5-1038NG7 / Intel`；HTML `no-cache`、`/assets/*` 300 秒、`?v=20261212c`；`server_meta` 幂等 ALTER 补三列。遗留：已装探针需重跑安装命令才能上报 CPU 架构/厂家。

## 11. Docker 交付验收（2026-12-17）

环境：euler-pc（aarch64），Docker 28.5.2 + compose v5.8.1 + buildx 0.39.1（`storage-driver=vfs`，`python:3.11-slim-bookworm`）；`--https-port 8443 --http-port 8080` + 独立数据目录。`install.sh --ip 192.0.2.10 --https-port 8443 --http-port 8080 --state-dir …` 自动 load 镜像并通过健康检查；`/api/health` 200、未登录 `/api/servers` 401，安装命令含 `https://192.0.2.10:8443/install/linux.sh`；`/api/live` online、Top5 与 `cpu_arch/cpu_model/cpu_vendor` 落库；`setpriv` 降权 uid 10001；`--migrate-db` 后 `users/servers/metrics_raw/procs_raw = 1/1/18215/91075`。缺陷：非 443 端口跳转误带宿主机 HTTP 端口 → 新增 `LMONITORSERVER_PUBLIC_HTTPS_PORT`（复测 `http://127.0.0.1:8080/login` → `301 …:8443/login`）。交付 1.3.0 双包（108 MB）。遗留：amd64 未构建（§13）；默认 443/80 未实测（§14）。

## 12. v1.4.0 服务器状态总览验收（2026-12-17）

`lmonitorserver:1.4.0`（8443/8080 + 独立数据目录），模拟 9 台（5 在线 / 1 离线 / 1 未配置密钥 / 2 未接入），Chrome 无头渲染 1600×900 与 1366×768。未登录 `/overview` 跳登录、登录 200；离线占位不编造数据；1366×768 无溢出；列表 2s、详情 2s、心跳 1s；修复心跳图仅当前会话数据 → `/api/history/{id}?metric=hb` 预载。交付 1.4.0 双包（docker-offline `39c0b0d4…f7baa2`）。

## 13. v1.4.0 回归测试与 amd64 镜像验收（2026-12-17）

arm64 冒烟 35 项 **35/35 PASS**（鉴权、五类状态、密钥轮换、删除后 404 等）；amd64 以 QEMU 交叉构建（`binfmt --install amd64` + `build-offline.sh --platform linux/amd64`，`docker inspect` = `amd64 / linux`）并跑通同一套冒烟（`timeout` 5s→12s、`retries` 3→4、等待 40s→90s）；双架构合并包 1.4.0 docker-offline（`f0102ab7…59bf9add`），`install.sh` 按 `uname -m` 选架构或 `--image-tar`。**本节 sha 为 v1.4.0 最终包，取代 §11/§12 单架构包。**

## 14. 生产环境切换 Docker（C17，2026-12-17）

443/80 由裸机 systemd（v1.3.0）切为 Docker（v1.4.0 双架构包，默认 443/80，旧库迁移）。

### 14.1 切换前备份（裸机在线备份）
在线快照 `lmonitorserver-20261217-before-docker.db`（13,201,408 字节，`62c69bf2…b0acc638`，`integrity_check=ok`；users=1 / servers=1 / metrics_raw=18803 / procs_raw=94015）；另留存 `opt-lmonitorserver-baremetal-20261217.tar.gz`（19 MB，含旧目录、证书与两单元）。

### 14.2 切换动作
1. `systemctl stop lmonitorserver && systemctl disable lmonitorserver`（探针保持运行）。
2. 解压双架构包到 `/opt/lmonitorserver-docker/lmonitorserver-1.4.0-docker-offline`。
3. `bash install.sh --ip 192.0.2.10 --state-dir /opt/lmonitorserver-docker/state --migrate-db /root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-docker.db`：加载 arm64 镜像 → 迁移旧库 → 443/80 启动 → 健康检查通过。

### 14.3 切换后验证
`docker inspect` 为 `healthy`、`restart=unless-stopped`，80/443 由 `docker-proxy`，旧服务 `inactive/disabled`；`/api/health` 200、未登录 `/overview` 303 → `/login`；`users=1`、`servers=1`，`metrics_raw`/`procs_raw` 持续增长、`integrity_check=ok`；探针上报地址不变、`last_seen` 0–4s；`docker restart` 后 `healthy`。

### 14.4 回退方案
`docker compose -f /opt/lmonitorserver-docker/lmonitorserver-1.4.0-docker-offline/docker-compose.yml down`，再 `systemctl enable --now lmonitorserver`（原目录与 `/etc/lmonitorserver` 保留）。备注：`198.51.100.77` 遗留测试探针以失效密钥 401；重置管理员 `docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'`。

## 15. v1.5.0 总览页改版与服务器角色标签（2026-12-17）

实现：清单行式表格（点击选中）+ 详情（指标卡、6 项扩展信息、心跳折线、网络双折线）+ 进程 Top3 柱状图；新增 `GET /api/overview/top-procs`（需登录，仅在线 Top3、按 `servers.id` 升序）、`servers.roles`（`db/nginx/web/other`，旧库幂等 `ALTER TABLE`）、KPI 平均上/下行；`/api/live`、`top-procs` 每 2s；版本 `1.5.0`。验证：8 台仿真接口全 PASS（未登录 401、非法角色 400、最高 `redis-server 55.0%`）；生产 `--upgrade` healthy、`servers.roles` 自动加列。交付 1.5.0 双包（amd64 镜像 QEMU 构建）。遗留：amd64 仅 QEMU 验证。

## 16. 最终交付包目标机安装与运行验证（2026-12-17）

1.5.0 docker-offline（`db8eef7b…ccab2688`）全新安装通过：`sha256sum -c` OK、102 条目、无 `._*`/`.DS_Store`；容器 healthy、uid 10001，HTTPS `/api/health` 200（1.5.0）、HTTP 80 → 301；未登录 `/api/live`、`top-procs` 401，非法角色 400，上报 200，`docker restart` 后数据保留、`integrity_check=ok`；随后 `--upgrade` 恢复生产。注：验证目录与生产同名时 compose 会复用旧容器（`docker/README.md` §11.2.2）。

## 17. v1.6.0 服务器 IP 正/反链图（2026-12-17）

实现：探针新增 `collect_connections()`（Linux `ss -Htn`／`netstat -an`；ESTABLISHED，本地端口属 LISTEN 则 `in` 否则 `out`，滤除 loopback/组播/链路本地/自身 IP）与 Windows `Get-TcpConnections`，上报新增可选 `connections`；`conns` 表主键 `(server_id, peer_ip, direction)`，`ingest` 校验归并（非法 direction 400、上限 200 条/机、120 对端），删除服务器同步清理；新增 `GET /api/overview/links`（需登录，正向 source=服务器IP→peer、反向 source=peer→服务器IP，外部对端 Top16 + `hidden_peers`）；版本 `1.6.0`。验证：隔离容器节点 6、链路 4（正向 3/反向 2/全部 4），`A→B forward=2 reverse=2`，环回被滤、非法 direction 400，20 个外部对端触发 Top16 截断 `hidden_peers>0`；生产 `--upgrade` 后 `conns` 有写入。交付 1.6.0 双包。边界：Windows 采集仅静态检查；5 秒快照可能漏短连接；外部对端 Top16；旧探针无连接边。

## 18. v1.6.1 Windows 安装命令 TLS1.2 兼容修复（2026-12-17）

根因：`iwr https://192.0.2.10/install/windows.ps1` 报「基础连接已经关闭: 发送时发生错误」——PowerShell 5.1 默认 SSL3/TLS1.0，Nginx 仅 `TLSv1.2 TLSv1.3`；仅管理页生成命令与帮助页下载缺 TLS1.2 设置。修复：`_install_cmd("windows")` 加 `$ErrorActionPreference='Stop'` 与 `try {[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12} catch {};`，再 `iwr -UseBasicParsing` 下载并 `& $env:TEMP\lmonitorserver-install.ps1 -Server ... -Key ...`；`help.js` 同步、`help.html` 缓存 `?v=20261217a`；版本 `1.6.1`。交付 1.6.1 双包。边界：未在真实 Windows 执行；有代理先 `Test-NetConnection 192.0.2.10 -Port 443`。

## 19. v1.6.2 Windows 安装命令可直接粘贴修正（2026-12-17）

问题：外层 `powershell ... -ExecutionPolicy Bypass -Command "..."` 会在粘贴时被外层 PowerShell 展开变量（`$ErrorActionPreference` → `Continue`、`$env:TEMP` → 实际路径），子进程报语法错误。修复为直接语句链：`$ErrorActionPreference='Stop'` + `try { SecurityProtocol=Tls12 } catch {}` → 自签校验回调 → `iwr -UseBasicParsing` 下载 → `powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\lmonitorserver-install.ps1" -Server ... -Key ...`；版本 `1.6.2`。交付 1.6.2 双包。边界：本机无 PowerShell，未实机粘贴。

## 20. v1.6.3 Windows 自签证书脚本块回调无 Runspace 修复（2026-12-17）

根因：Windows 10（Build 26200，PowerShell 5.1.26100.7920）下 `ServerCertificateValidationCallback = {$true}` 用脚本块作 .NET TLS 回调，`iwr` 在 .NET 线程池线程调用时报「此线程中没有可用于运行脚本的运行空间」（诊断 `TLS12_SET=OK`、`TCP443=OK`）。修复：改用 `Add-Type` 编译纯 .NET `ICertificatePolicy` 并赋值 `ServicePointManager.CertificatePolicy`（类名 `LMonitorServerTrustAllCerts`，`-as [type]` 防重复编译），覆盖 `_install_cmd("windows")`、`help.js`、`install.ps1`、`lmonitorserver-probe.ps1`；粘贴命令外层加 `& { ... }`；`help.js?v=20261217b`；版本 `1.6.3`。交付 1.6.3 双包。边界：Windows 实机待确认；`Add-Type` 不可用改用 PowerShell 7 `-SkipCertificateCheck` 或 `curl.exe -k`。

## 21. v1.7.0 全局顶部错误日志采集框（2026-12-17）

实现：所有登录页导航栏下方折叠窄条，展开浮层不挤压一屏；新增 `error_logs` 表与需登录的 `/api/error-logs`（`GET/POST/DELETE`，`require_user`，白名单/长度/空值校验，记 `created_by/created_at`）；面板下方展示历史（时间、操作系统、阶段、错误信息）可复制/删除；OS 下拉 `Windows / OpenEuler / Ubuntu / CentOS / macOS / 其他`；`app/static/errorlog.js` 自注入 DOM（计数/保存/复制/历史/删除/Esc/剪贴板降级）注入五页面；版本 `1.7.0`。验证：未登录增删查 401、登录 200；非法 OS（linux）400「操作系统类型不合法」；空阶段/空错误信息 400；阶段 301 字、错误信息 20001 字 400；保存返回 `id/os_type/stage/message/created_by/created_at`；删除 200、重复删除 404。交付 1.7.0 双包。边界：历史最多返回最新 200 条（`total` 为总数）；文本用 `textContent` 渲染防 XSS；所有登录用户可查看/删除。

## 22. v1.7.1 错误日志采集框增强（2026-12-17）

变更：错误时间自动取保存时刻（只读，写 `error_logs.created_at`，列表显示 `YYYY-MM-DD HH:mm:ss`）；输入框 `rows=12`、`min-height:320px`、`maxLength=20000`，面板 `min(86vh,720px)` 内部滚动；按钮改「复制全部信息」，复制四字段（表单用当前只读时间、历史用 `created_at`，未填写提示「请先填写错误信息」）：

```
错误时间：YYYY-MM-DD HH:mm:ss
操作系统类型：Windows
执行阶段描述：...
错误信息：
...
```

验证：接口回归与无头浏览器（文本域 ≥320px、时间格式、剪贴板与四字段一致、刷新持久化、删除、Esc）通过；生产升级 `lmonitorserver:1.7.1` healthy，`/assets/errorlog.js?v=1.7.1` 含 `mselTime`。交付 1.7.1 双包。

## 23. v0.0.9 Windows 旧会话证书回调残留修复（2026-12-17）

根因：Windows 10（Build 26200，PowerShell 5.1）执行 1.7.1 命令仍报 `iwr … 发送时发生错误`——此前会话的 `ServerCertificateValidationCallback = {$true}` 已写入进程级静态属性，.NET `ServicePoint` 优先调用它、仅在为空时才回退 `CertificatePolicy`。修复：`_install_cmd("windows")`、`help.js`、`install.ps1`、`lmonitorserver-probe.ps1` 均在设置 `CertificatePolicy` 前加 `[Net.ServicePointManager]::ServerCertificateValidationCallback = $null;`；`help.html` 提示同窗口失败过建议新开管理员 PowerShell、`help.js?v=20261217c`；版本升至 `0.0.9`。交付 0.0.9 双包。边界：Windows 实机待新窗口复测；仍失败需 `.Exception.InnerException.ToString()` 与代理配置。

## 24. v0.0.9 交付收尾（2026-12-17）

双架构包：`build-offline.sh --platform linux/arm64`、`linux/amd64`、`linux/amd64,linux/arm64 --skip-build`；manifest 为 `arm64/linux`、`amd64/linux`；106 条目、无 `._*`/`.DS_Store`。

| 交付物 | 大小 | sha256 |
|---|---|---|
| `dist/lmonitorserver-0.0.9-docker-offline.tar.gz` | 199,717,892 B | `daa17994747afe9d69cb464338c8f7e9ab9ca56656f901e2588764a491a341e0` |
| `dist/lmonitorserver-0.0.9-offline.tar.gz` | 26,978,974 B | `fd56176db75ca2c43b261d04dab9df0178be2c39741b848415d464757b5c1f43` |

内嵌 arm64（86,568,956 B）/amd64（87,346,745 B）镜像 sha256 见包内 `images/sha256sums.txt`。裸机包全新离线安装（`--https-port 9443 --mode direct`）：健康检查 200 `version 0.0.9`、新增监听仅 9443；冒烟 23 项 ALL PASS（未登录 401、五页面 200、`install_cmd` 含 `:9443`、错密钥 401、`top-procs`/`links`/`history`/`jobs` 200、错误日志增删 200、删除服务器后详情 404）。待确认：Windows 探针实机复测（backlog A1）；容器版本不一致由 §25 关闭。

## 25. 生产环境统一升级到 lmonitorserver:0.0.9（2026-12-17）

升级前 `msmon`（`msmon:1.7.2`），状态目录 `/opt/msmon-docker/state`；在线备份 `pre-upgrade-backup/msmon-20261217-before-0.0.9.db`（16,531,456 字节，`integrity_check=ok`）。过程：解压新包 → `docker stop msmon`（旧目录/镜像保留回退）→ 新建 `state/{data,logs,backup,ssl}`（快照复制为 `data/lmonitorserver.db`、沿用 `secret.key`、证书改名）→ `install.sh --ip 192.0.2.10 --https-port 443 --http-port 80 --state-dir /opt/lmonitorserver-docker/state`。验证：healthy、`/api/health` = `0.0.9`、HTTP 80 → 301；users=1、servers=2 均 online；探针零改动续报；`verify-009` 验证五页面、`/api/live/1`、`top-procs`、`links`、`history`（517 点）、`/api/error-logs` 正常。回退：旧目录与 `msmon:1.7.2` 保留。

## 26. 服务器状态总览改版与实时刷新修复（2026-12-17，M19）

实现：①详情紧凑化（4 指标瓦片 + 单行扩展信息，`.hbbox`/`.netbox` 8:11）；②`top-procs` `TOP_N=3→5`，「各服务器 Top 5」饼图（Top5 扇区 + Top1% + 图例），轮播 10 秒 / 20 秒写 localStorage；③实时刷新解耦（`liveTick`/`pulseTick`），断连 `body.stale` 提示「实时数据连接中断…正在自动重试」，修复登出未用 POST（原 405）。**完成度 100%（4/4）。** 上线 `?v=20261217d`（生产 `--force-recreate`）；21 台数据下 KPI 与链路（节点 28 · 链路 31）一致、两分辨率无溢出。遗留：清理压测数据与 feeder；`dist/` 未重打；未改探针。

## 27. 服务器状态总览二次优化（2026-12-17，M20）

实现：①链图放大弹窗（点击主图或「放大 ⤢」，1440×774，独立实例每 2 秒同步、过滤带入，28 节点一屏，可拖拽缩放）；②Top5 饼图为 M19 复核；③异常清单四列表格（服务器 / IP / 状态 / 离线时长，20px 行高），生产 8 条全部可见；④`.hbbox` 7 : `.netbox` 16。**完成度 100%（4/4）。** 上线：`linkgraph.js` 新增 `onOpen`/`getFilter()`、布局扩 `film/grid/ellipse`，`?v=20261217e`；生产备份后重建镜像 `--force-recreate`，回退镜像保留。遗留：清理压测数据；`dist/` 未重打。

## 28. M20 修复：放大弹窗仅允许右上角 ✕ 关闭（2026-12-17）

拖动右下角缩小弹窗时释放点落在遮罩，触发遮罩 click 使弹窗消失。修改：移除遮罩点击与 Esc 关闭，仅保留 `#lgModalClose`（右上角 ✕），静态资源 `?v=20261217f`。验证：拖拽后弹窗保持（1440×774 → 990×424），遮罩与 Esc 不关闭、✕ 关闭。部署 `--force-recreate`（`sha256:babcf593c21e`），回退镜像 `…-before-modal-close-fix`。

## 29. 用户验收确认、测试数据清理与离线交付包重打（2026-12-17）

用户确认 M19/M20 改版与 M21 修复通过，最终生产镜像 `lmonitorserver:0.0.9`（`sha256:babcf593c21e…a4ce`）。清理：停 `feeder.py` 并删除目录、备份 `…-before-testdata-cleanup.db`；删除 19 台压测服务器（`servers 19`、`heartbeats`/`metrics_raw` 各 6282、`metrics_agg 387`、`procs_raw 22815`、`conns 33`）；保留 `euler-pc-offline`、`os-windows`、`admin`、错误日志 1 条；`VACUUM` 后 DB 15,507,456 B、`integrity_check = ok`。

| 交付物 | 大小 | sha256 |
|---|---|---|
| `dist/lmonitorserver-0.0.9-docker-offline.tar.gz` | 199,741,467 B | `c49e4c5b8d8bb8633430d68d5d1d0a0dd61c3172bd3145637bff65acf1f982cd` |
| `dist/lmonitorserver-0.0.9-offline.tar.gz` | 27,007,656 B | `6b289838f2b5b95cb29d710b09762cc72c0572f64b66a676547e37dcb36ac3f5` |

镜像静态资源含 `?v=20261217f`、`app/overview.py` 含 `TOP_N = 5`；裸机包 109 条目、`shasum -a 256 -c` 通过；`dist/` 仅 2 个包与 `.sha256`。

## 30. v2.0.0 一期后端验收：跨隔离摆渡与便捷管理（2026-12-21）

### 30.1 范围与方法
本地双实例（`LMONITORSERVER_SITE_MODE=external` 打包侧 / `internal` 导入侧）+ 独立数据目录；Python 3.13 + `vendor` 解包依赖；前端并行开发，页面 404 `page_not_deployed` 属预期。

### 30.2 摆渡链路（AC-A1～A25）
```bash
HOST=https://192.0.2.10        # 按现场替换
# 0) 登录（自签证书用 -k）
curl -sk -c /tmp/c.txt -X POST $HOST/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<密码>"}'
# 1) 外网侧：配置站点 + 立即打包
curl -sk -b /tmp/c.txt -X PUT $HOST/api/ferry/config -H 'Content-Type: application/json' \
  -d '{"ferry.site_key":"dmz-test","ferry.site_name":"外网DMZ","ferry.window":"24h","ferry.include_top_procs":1}'
curl -sk -b /tmp/c.txt -X POST $HOST/api/ferry/pack -H 'Content-Type: application/json'
curl -sk -b /tmp/c.txt "$HOST/api/ferry/pack/status?task_id=<task_id>"
curl -sk -b /tmp/c.txt "$HOST/api/ferry/packages"
curl -sk -b /tmp/c.txt "$HOST/api/ferry/signing-key"          # 取 key_id/public_key
curl -sk -b /tmp/c.txt -o /tmp/sample.lmsnap "$HOST/api/ferry/packages/<package_uid>/download"
# 2) 内网侧：导入公钥 → 预检 → 导入 → 重复导入
curl -sk -b /tmp/i.txt -X POST $HOST/api/ferry/public-keys -H 'Content-Type: application/json' \
  -d '{"key_id":"ed25519-20261221135205","public_key":"<Base64 raw32 或 PEM>"}'
curl -sk -b /tmp/i.txt -X POST "$HOST/api/ferry/import?precheck=1" \
  -H 'Content-Type: application/octet-stream' -H 'X-File-Name: sample.lmsnap' --data-binary @/tmp/sample.lmsnap
curl -sk -b /tmp/i.txt -X POST "$HOST/api/ferry/import" \
  -H 'Content-Type: application/octet-stream' --data-binary @/tmp/sample.lmsnap
# 也支持 multipart：
curl -sk -b /tmp/i.txt -X POST $HOST/api/ferry/import -F file=@/tmp/sample.lmsnap
# 3) 外网分组展示
curl -sk -b /tmp/i.txt $HOST/api/external/live
curl -sk -b /tmp/i.txt $HOST/api/external/servers/<id>
curl -sk -b /tmp/i.txt "$HOST/api/external/servers/<id>/trend?range=24h"
```

| 用例 | 结果 |
|---|---|
| 打包四步骤、包内 4 文件、路径安全、篡改 | 四步全 `ok`；额外文件、链接、`..`、篡改 1 字节 → 400 `FERRY_E_FORMAT`，隔离入 quarantine/ |
| 公钥上传、指纹、预检、导入、重复导入 | `SHA-256(raw)` 前 16 字节分组；预检 8 步全 `ok` 不写业务数据；`result=success`；重复 `FERRY_E_DUPLICATE`，计数不变 |
| 公钥停用/未知 key_id/换材料 | 400 `FERRY_E_KEY_UNKNOWN`；409 `FERRY_E_KEY_EXISTS`，需 `confirm_rotate=1` + `old_fingerprint` 才成功 |
| 站点/序号/时间 | 400 `FERRY_E_SITE_MISMATCH`（TOFU）；409 `FERRY_E_SEQ_CONFLICT`；400 `FERRY_E_SEQ_RANGE`（>`ferry.max_seq_jump`）；400 `FERRY_E_TIME_DRIFT`（超前 >24h 或超 30 天） |
| 外网分组/详情/趋势 | 计数正确；详情含 `seq/snapshot_ts/imported_at/signer_key_id`；趋势 `granularity=snapshot` 不插值 |

### 30.3 离线判定（AC-A10～A12）
```bash
# 改库构造边界（仅本用例，生产勿手工改库）
sqlite3 /opt/lmonitorserver/data/lmonitorserver.db \
  "update ferry_sites set latest_seq=20, last_snapshot_ts=strftime('%s','now')-3600"
sqlite3 ... "update ext_servers set last_seen_seq=1, last_seen_snapshot_ts=strftime('%s','now')-7200"
curl -sk -b /tmp/i.txt $HOST/api/external/live
```
实测：`missed=19` → `missing`；`missed=20` → `offline`；`last_seen_snapshot_ts` 落后 49 小时 → `offline`；站点落后 49 小时 → `data_stale=true`。

### 30.4 便捷管理（AC-B1～B28）
```bash
# 凭据（响应不含密码/私钥）
curl -sk -b /tmp/c.txt -X PUT $HOST/api/servers/1/credential -H 'Content-Type: application/json' \
  -d '{"username":"ops","auth_type":"password","password":"<密码>"}'
curl -sk -b /tmp/c.txt $HOST/api/servers/1/credential
curl -sk -b /tmp/c.txt -X POST $HOST/api/servers/1/credential/test
# Web SSH（POST 取一次性 ws_url，供 xterm.js 连接）
curl -sk -b /tmp/c.txt -X POST $HOST/api/ops/ssh/sessions -H 'Content-Type: application/json' \
  -d '{"server_id":1,"cols":120,"rows":30}'
curl -sk -b /tmp/c.txt $HOST/api/ops/sessions
# RDP：下载 .rdp（一次性令牌，120 秒）
curl -sk -b /tmp/c.txt -X POST $HOST/api/ops/rdp/2 -H 'Content-Type: application/json'
curl -sk -b /tmp/c.txt -o /tmp/win.rdp $HOST/api/ops/rdp/<token>/file
# 审计
curl -sk -b /tmp/c.txt "$HOST/api/ops/audit?protocol=rdp&page_size=20"
curl -sk -b /tmp/c.txt "$HOST/api/ops/audit/export" -o /tmp/audit.csv
# 探针
curl -sk -b /tmp/c.txt $HOST/api/ops/probe/versions
curl -sk -b /tmp/c.txt -X POST $HOST/api/ops/probe/precheck -H 'Content-Type: application/json' \
  -d '{"server_ids":[1],"action":"install"}'
curl -sk -b /tmp/c.txt -X POST $HOST/api/ops/probe/tasks -H 'Content-Type: application/json' \
  -d '{"action":"install","server_ids":[1],"concurrency":3}'
curl -sk -b /tmp/c.txt $HOST/api/ops/probe/tasks/<task_id>
curl -sk -b /tmp/c.txt "$HOST/api/ops/probe/winrm-guide?server_id=2"
```

| 用例 | 结果 |
|---|---|
| 凭据增改删/测试 | 密文落库（`LMCRED1` 前缀），GET 只返回 `has_passphrase`；不可达 `OPS_E_UNREACHABLE` + `elapsed_ms`；Windows 下 `auth_type=ssh_key` → 400「仅支持密码认证」 |
| Web SSH 建会话/鉴权 | 返回 `ws_url?token=<一次性>`、`idle_timeout_s=900`；无 Cookie **4401**、token 无效 **4403**、过期 **4408**、重复使用 **4409**；同服务器第 4 个 409，pending 120s 未连过期释放 |
| 登出/改密 | 登出后旧 Cookie 401；改密后其它会话失效 |
| .rdp 下载 | 含 `prompt for credentials:i:1`、无密码；二次下载 404；`resolution` 生效 |
| 审计与 viewer 权限 | 记 `credential_create/rdp_file/web_ssh`，CSV 可导出；viewer 读 200、写 403 |
| 探针版本/预检 | `/versions` 返回 `target_version=2.0.0`；不可达逐项 `tcp:failed` + `OPS_E_UNREACHABLE` |
| 任务冲突/WinRM/重启 | 重复创建 409 `OPS_E_BUSY`；5985/5986 不可达 `ready=false` + 引导，不回退 SMB/WMI；重启后未完成任务落 `failed` 并提示重试 |

### 30.5 回归与约束
既有 `/api/health`、登录、`/api/live`、`/api/ingest`、`/api/history`、`/api/overview/*`、`/api/jobs/status` 契约未变；写操作新增同源校验（`Origin: http://evil.example` → 403，同源 200）；依赖已补 `wheels/x86_64`、`wheels/aarch64`（cp311–cp314），运行期不联网。遗留：真机 Web SSH 与 Windows WinRM 待联调。

## 31. v2.0 前后端联调（2026-12-21）

external `127.0.0.1:8200`、internal `127.0.0.1:8201` 双实例，前端补丁 12 个 `app/static` 文件（`?v=20261221a`）。

| 页面/项 | 结果 |
|---|---|
| `/ferry/pack`（外网） | 站点 `dmz-int`、序号 0003、包表 3 行；「立即打包」四步完成 |
| `/ferry/import`（内网）、内网直访 `/ferry/pack` | 3 条记录（成功/成功/重复）、预检 8 步；内网直访 200 但导航隐藏，提示「尚未配置站点」 |
| 实时看板 | 外网DMZ 分组 3 台，`离线`/`快照缺失(19)`；趋势 24 点不插值 |
| Web SSH / RDP | `[会话结束 code=4500] OPS_E_UNREACHABLE`，无假成功；`address:s:10.30.0.21:3389`，二次下载 404 |
| `/ops/probe`、`/ops/audit` | 2 个失败任务（`OPS_E_UNREACHABLE`/`OPS_E_WINRM`）；7 条审计，`probe/credential/rdp/ssh`=2/2/2/1 |

### 31.2 契约与安全回归
```bash
# 页面（登录 Cookie 后）
curl -sk -b /tmp/c.txt -o /dev/null -w '%{http_code}\n' https://HOST/ferry/import
curl -sk -b /tmp/c.txt -o /dev/null -w '%{http_code}\n' 'https://HOST/assets/v2-common.js?v=20261221a'
# 只读账号
curl -sk -b /tmp/viewer.txt -X PUT https://HOST/api/ferry/config -H 'Content-Type: application/json' -d '{"pack_minute":9}'   # 403
# 重复包 / 篡改包
curl -sk -b /tmp/c.txt -X POST https://HOST/api/ferry/import -H 'Content-Type: application/octet-stream' --data-binary @pkg1.lmsnap  # duplicate
curl -sk -b /tmp/c.txt -X POST https://HOST/api/ferry/import -H 'Content-Type: application/octet-stream' --data-binary @tampered.lmsnap # 400 FERRY_E_CHECKSUM
# CSRF
curl -sk -b /tmp/c.txt -X PUT https://HOST/api/ferry/config -H 'Origin: http://evil.example' ... # 403
```

| 用例 | 结果 |
|---|---|
| 页面/静态资源、viewer | 登录后 200、未登录 303 跳登录；viewer 读 200、写 403 |
| 重复包 / 篡改包 | `duplicate`；400 `FERRY_E_CHECKSUM`（隔离包可下载） |
| 凭据接口 / `.rdp` 令牌 | 仅 `configured/username/auth_type`，不含密码/私钥；令牌一次性，二次 404 |
| 外网趋势 / 探针版本 | `range=24h` 返回 24 点，含 `snapshot_ts` 与 `metrics`；`/versions` 返回 `2.0.0`（Linux/Windows 一致） |

### 31.3 联调修复清单
`app/probe_ops.py` 任务 SQL 列名 `t.username`→`t.operator` + 异常/重启兜底；`app/audit.py` `protocol` 输出业务类别 + `transport`；`app/ferry.py` `key_id` 改公钥指纹派生、支持裸公钥上传、预检返回 `ready/checks/package`；`app/external.py` 兼容 `ext_id`、趋势补 `snapshot_ts/metrics`；`app/ops_ssh.py` WebSocket 改纯文本帧；`app/servers.py` 补 `probe_version`。

### 31.4 缺陷修复回归

| 用例 | 结果 |
|---|---|
| 无公钥/停用公钥导入、公钥表不可用 | 400 `FERRY_E_KEY_UNKNOWN` 并落 `rejected`；表不可用 400 `FERRY_E_FORMAT`（不 500） |
| 篡改包 / 二进制损坏 | 400 `FERRY_E_CHECKSUM` / `FERRY_E_FORMAT` |
| 正常/重复导入 | `success`（3 台 75 点）/ `duplicate` |
| 审计 CSV 公式注入 | `= + - @ TAB CR` 开头单元格前置单引号，数值列不变 |

```bash
bash dev-seed.sh      # 灌入双实例联调数据
bash dev-regress.sh   # 一期联调用例
```

## 32. 蓝队一期修复验收（2026-12-21，红队 R-01～R-23）

基线 `cfb43d4` + `integrated.patch`（`b2a4fc1`）；external `127.0.0.1:8200` / internal `127.0.0.1:8201`，数据目录 `/tmp/blue/{ext,in}`，`PYTHONPATH=vendor:.`；沙箱缺 `python-multipart`，multipart 用例改走 `octet-stream + X-File-Name`（生产清单仍含 `python-multipart==0.0.20`）；真机 SSH/WinRM 未接入，只验证「不假成功 + 审计如实记录」；除注明外均通过。

| ID | 修复与验证结论 |
|---|---|
| R-01/R-02 验签与序号 | 按 `signer_key_id` + `site_key` TOFU：伪造 key_id → `FERRY_E_KEY_UNKNOWN`、跨站点 → `FERRY_E_SITE_MISMATCH`；`seq` 单调 + `max_seq_jump=500`、漂移 24h/30 天 → `FERRY_E_SEQ_RANGE`/`FERRY_E_TIME_DRIFT` |
| R-03/R-05 会话与密钥轮换 | `sessions`（token 哈希）、`users.enabled`、`cli set-status`：登出/改密后旧 Cookie 401；换材料需 `confirm_rotate=1`+`old_fingerprint`，静默覆盖 409、轮换 200 并审计 |
| R-04 会话并发 | pending 按 `expires_at` 释放、上限 500 + 60s 清理：第 4 个 409，130s 后 200 |
| R-06/R-07 来源校验 | Origin 按 scheme+host+port 比对：异端口 403、同源 200；可信代理白名单：伪造 `X-Real-IP` 70 次上报 → 429 |
| R-08/R-09 任务与 WS | 任务级 started/finished + `session_id=task_id`，`failed` 带 `duration_s`；拒绝路径先 `accept()` 再按 4401/4403/4408/4409 关闭 |
| R-10/R-17/R-23 输入与响应 | 服务器名拒控制字符、`.rdp` 文件名白名单（`bad\r\nname` 400）；`/favicon.ico` 200；统一安全响应头 + `/api/*` `no-store` |
| R-14/R-15 站点隔离与体积 | `/ferry/pack` 仅 external、`/ferry/import` 仅 internal（反向 403）；`Content-Length` 前置拒绝：40MB 上传 0.09s 返回 413 |
| R-16 WinRM | `WINRM_TLS=validate`、`WINRM_HTTPS_ONLY=1` 开关生效（默认仍 `ignore`）——**部分修复** |
| R-18/R-19 权限与限流 | 中间件先拦 viewer 写请求：`POST /api/servers {}` → 403 而非 422；IP 10 分钟 20 次失败 429，不存在用户执行等价 scrypt |
| R-21/R-22 RDP 与 WinRM 验证 | `.rdp` `resolution`（`1920x1080` → `desktopwidth:i:1920`）；`winrm-guide/verify` 主动认证并写审计（真机未覆盖） |

未修复/降级：R-11（viewer 只读态 KPI/凭据列，涉前端与新接口，建议下轮交付）、R-12/R-13/R-20（纯前端渲染）、R-16 默认值（现场多为自签证书，先给开关）、L-01/L-02/L-05（低置信理论项）。

```bash
export PYTHONPATH="$PWD/vendor:$PWD"
# 双实例
LMONITORSERVER_SITE_MODE=external LMONITORSERVER_DB=/tmp/blue/ext/db.sqlite \
  LMONITORSERVER_SECRET=/tmp/blue/ext/secret.key LMONITORSERVER_FERRY_DIR=/tmp/blue/ext/ferry \
  python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8200 &
LMONITORSERVER_SITE_MODE=internal LMONITORSERVER_DB=/tmp/blue/in/db.sqlite \
  LMONITORSERVER_SECRET=/tmp/blue/in/secret.key LMONITORSERVER_FERRY_DIR=/tmp/blue/in/ferry \
  python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8201 &
bash dev-seed.sh && bash dev-regress.sh
# 红队攻击复现（应全部被拒）
curl -b "$IC" -X POST http://127.0.0.1:8201/api/ferry/import \
  -H 'Content-Type: application/octet-stream' --data-binary @forged-unknown-key.lmsnap   # FERRY_E_KEY_UNKNOWN
curl -b "$IC" -X POST http://127.0.0.1:8201/api/ferry/import \
  -H 'Content-Type: application/octet-stream' --data-binary @forged-seq-424242.lmsnap    # FERRY_E_SEQ_RANGE
curl -b "$IC" -X POST http://127.0.0.1:8201/api/ferry/public-keys -H 'Content-Type: application/json' \
  -d '{"key_id":"ed25519-xxx","public_key":"<另一把公钥>"}'                              # 409 FERRY_E_KEY_EXISTS
curl -b "$AC" -X PUT http://127.0.0.1:8201/api/ferry/config -H 'Origin: http://127.0.0.1:8200' -d '{}' # 403
curl -b "$AC" http://127.0.0.1:8201/ferry/pack                                          # 内网 403
```

## 33. 红队第二轮整改验收（2026-12-21）

基线 `cfb43d4` + `integrated.patch` + `backend-blue.patch`；external `127.0.0.1:8300` / internal `127.0.0.1:8301`，数据目录 `/tmp/r2/{ext,in}`，Python 3.13.5。

| # | 修复点 | 验证结果 |
|---|---|---|
| 1 | 公钥上传强制 `site_key`、触发器校验启用公钥站点、解绑确认 | 无 `site_key` → 400 `FERRY_E_SITE_REQUIRED`；旧库未绑定 → `FERRY_E_KEY_UNBOUND`；跨站点 → `FERRY_E_SITE_MISMATCH`；无 confirm 换绑/解绑 409/400，有 confirm 成功并审计 |
| 2 | `latest_seq` 复位 API + CLI，`max_seq_jump` 默认 500→72 | 伪造 seq=74 → `FERRY_E_SEQ_RANGE`；`reset-seq`（confirm+reason）后恢复；缺 confirm/原因过短 400；审计 `ferry_seq_reset` 2 条 |
| 3 | `audit.finish` 无行补写、未连接即过期会话也落审计 | 补写 `web_ssh/failed`；pending 120s 过期后 `/api/ops/sessions` 清空且有 `web_ssh fail` 审计 |
| 4 | ingest 主限流按探针密钥分桶（60req/s/探针），IP 桶 600req/s 兜底 | A/B 各放行 60 互不占额；IP 桶 650 次 → 600；nginx 与 install.sh 改 `$http_x_probe_key` |
| 5 | 部署清单固化 WinRM/TRUST_PROXY | `install.sh`、`deploy/lmonitorserver.service`、`docker-compose.yml`、`.env.example` 均含 `WINRM_TLS=validate`、`WINRM_HTTPS_ONLY=1`、`TRUST_PROXY`；`deploy.md` 安全清单新增 13～16 项 |
| 6 | 后端增量以等价基线导出 | `backend-blue2.patch` 仅含后端/部署/文档，`git apply --check` 通过 |

```bash
# 1) 公钥必须绑定站点
curl -b "$IC" -X POST http://127.0.0.1:8301/api/ferry/public-keys -H 'Content-Type: application/json' \
  -d '{"public_key":"<BASE64>"}'                       # 400 FERRY_E_SITE_REQUIRED
curl -b "$IC" -X POST http://127.0.0.1:8301/api/ferry/public-keys -H 'Content-Type: application/json' \
  -d '{"public_key":"<BASE64>","site_key":"dmz-int"}'  # 200 created
curl -b "$IC" -X PUT http://127.0.0.1:8301/api/ferry/public-keys/<KEY_ID> -H 'Content-Type: application/json' \
  -d '{"action":"unbind","confirm":true}'              # 200 unbound（同时停用）

# 2) 序号污染止血
curl -b "$IC" -X POST http://127.0.0.1:8301/api/ferry/sites/dmz-int/reset-seq \
  -H 'Content-Type: application/json' \
  -d '{"latest_seq":2,"reason":"伪造包污染后复位","confirm":true}'
PYTHONPATH=vendor:. LMONITORSERVER_DB=/tmp/r2/in/db.sqlite \
  python3 -m app.cli reset-site-seq --site-key dmz-int --latest-seq 3 --reason 'CLI 演练复位'

# 3) 未连接会话审计（120s 后）
curl -b "$IC" http://127.0.0.1:8301/api/ops/sessions          # 过期项消失
curl -b "$IC" 'http://127.0.0.1:8301/api/ops/audit?protocol=ssh&page_size=10'

# 4) 限流分桶（单元）
PYTHONPATH=vendor:. python3 -c "from app import ingest; \
  print(sum(ingest._rate_allow('probe:a',60) for _ in range(70)), \
        sum(ingest._rate_allow('probe:b',60) for _ in range(70)))"   # 60 60

# 5) 部署清单
grep -E 'WINRM_TLS|WINRM_HTTPS_ONLY|TRUST_PROXY|TRUSTED_PROXIES' \
  .env.example docker-compose.yml deploy/lmonitorserver.service packaging/install.sh
grep -E 'limit_req_zone|limit_req_status' deploy/nginx.conf packaging/install.sh
```

兼容与迁移：旧库（无 `site_key`、旧 `login_audit` CHECK）执行 `init-db` 后列迁移、审计枚举重建（保留历史行）与触发器创建均成功；启用中的未绑定旧公钥仍不可用，需 bind 或重传。

## 34. 部署实施反馈修正（2026-12-21，final2）

- **补丁基线**：`cfb43d4` → `integrated.patch` → `a76aaf3`（等价 `b2a4fc1`）→ `phase1-final.patch`；后者基线为 `a76aaf3`，不能直接用于 `cfb43d4`。
- **WinRM 受信 CA**：`WINRM_TLS=validate` 经 `app/remote.py` → pywinrm `server_cert_validation=validate` → requests `verify=True` → `REQUESTS_CA_BUNDLE`/`CURL_CA_BUNDLE`（未设取 `certifi.where()`，离线包 `/opt/lmonitorserver/vendor/certifi/cacert.pem`）；`deploy.md` §8.1 含导出 PEM、追加 CA、持久化环境变量与 `winrm-guide/verify` 验收；stub 只请求 `https://<ip>:5986/wsman`，无 5985 回退。
- **口径统一**：wheel 每架构 41 文件/23 发行包（补一期可选依赖后 56 文件/38 包）；Python 3.11–3.14（3.9/3.10 不支持）；nginx ≥1.25.1 用 `listen 443 ssl;` + `http2 on;`；`secret.key` 进程内缓存，替换后需重启；页面标题「登录审计」改「操作审计」。自检（`py_compile`、`bash -n`、`node --check`）通过，`grep` 确认无「各 23/各 56」口径断言与遗留「登录审计」表述。

## 35. v2.1.0 全量发布（2026-12-22）

- **基线合并**：`cfb43d4` → `integrated.patch` → `phase1-final.patch` → `phase1-final2.patch` → `perf/combined.patch`，得到 perf-combined 等价状态（`834436b`）；`wheels/` 保留 x86_64 + aarch64 双架构全量，未删减。
- **版本口径**：`packaging/VERSION`=2.1.0、`packaging/VERSION_DATE`=`2026-12-22 00:42:01 +0800`、`app/main.py`（`APP_VERSION`/`VERSION_DATE`）、`docker-compose.yml` 默认镜像 `lmonitorserver:2.1.0`、README 头部版本行一致；`/api/health` 返回 `version=2.1.0`。
- **性能验收**：24 项页面/接口 P50 平均改善 56.2%（页面 TTFB 1.29–1.42 → 0.41–0.53ms，`/api/history` -86.8%~-89.2%，`/api/ingest` P50 14.07 → 3.74ms，`ferry/pack` 1038 → 383ms）；110 条回归 110 通过 / 0 失败；`ferry/import` 未达标项瓶颈为 SQLite 提交 I/O（tmpfs 同代码 8.8ms），详见 `docs/perf-backend.md`。
- **契约不变**：接口字段、错误码、限流、单事务语义、状态计算不落库、raw 7 天 / agg 90 天保留与降采样均未改变，三平台探针无需改动。
- **文档精简**：仓库 16 个 `.md` 由 330027 字符压到 154168 字符（降幅 53.3%，`wc -m` 口径），保留全部命令、路径、配置项、接口字段、错误码、验收步骤与安全说明。
- **自检**：`python3 -m py_compile app/*.py`、`bash -n packaging/install.sh`、`bash -n docker/install.sh`、`node --check app/static/*.js` 全部通过；文档代码块围栏成对、README 相对链接可达。
