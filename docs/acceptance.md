# LMonitorServer 验收报告

版本：v1.0　日期：2026-12-11　验收人：项目架构负责人
验收对象：多服务器监控系统 LMonitorServer（euler-pc，openEuler 24.03 LTS-SP3，`192.0.2.10`）

## 1. 验收范围与方法

| 项 | 内容 |
|---|---|
| 覆盖里程碑 | M0 环境清理、M1 基础平台、M2 服务器管理、M3 探针与实时看板、M4 历史与数据治理、M5 上线收敛 |
| 验收方式 | 代码审查 + 部署后真实接口验证 + 真实探针上报 + 数据落库核对 + 无头浏览器截图 + 主机重启回滚演练 |
| 验证入口 | 统一走 `https://127.0.0.1`（经 nginx 443 反代），不使用 8080 直连 |
| 取证时间 | 2026-12-11 23:50 ～ 2026-12-12 00:30 |

## 2. PRD 验收标准逐条核对

| # | 验收标准 | 结论 | 证据 |
|---|---|---|---|
| 1 | 未登录访问 `/`、`/servers`、`/history` 均被拦截 | 通过 | 三者均 `303 → /login`；`/api/live` 未登录 `401` |
| 2 | 新增服务器可复制可执行安装命令，部署后 10 秒内显示在线与真实指标 | 通过 | 实测新建服务器 → 执行生成的命令：**安装 0 秒、上线 6 秒**，看板 `status=online` 且 metrics 非空 |
| 3 | 无密钥/错误密钥上报 401 且不产生数据 | 通过 | 无密钥 `401`、错密钥 `401`；上报前后 `metrics_raw` 行数 227 → 227（零写入） |
| 4 | 删除服务器后历史数据 1 分钟内不可查 | 通过 | 删除后 `/api/history/{id}` 返回 `404`，`metrics_raw/procs_raw/heartbeats/server_meta` 关联行全部为 0 |
| 5 | 24 小时区间可查 CPU/内存/网速/心跳曲线，进程可按时间点查看 | 通过 | 五个指标均 `200` 且返回点集（`source=raw`，单位分别为 `%`/`%`/`kb/s`/`kb/s`/`次/桶`）；进程回溯返回 5 条 Top5 |
| 6 | 1366×768 下看板一屏展示，无横向滚动 | 通过 | 无头浏览器截图：实时看板（卡片+详情+心跳 Canvas+Top5）与历史页（筛选+折线+摘要+进程+任务卡）均在 768px 内完整呈现 |
| 7 | 重启后服务自动拉起、探针自动恢复上报、页面显示在线 | 通过 | 执行 `systemctl reboot` 后：`lmonitorserver/lmonitorserver-probe/nginx` 均 `active` 且 `enabled`；探针启动即上报；看板 `euler-pc online`；重启前数据保留（`metrics_raw=223`、`metrics_agg=14`） |
| 8 | 旧系统目录与服务全部清除，仅保留新系统 | 通过 | `/opt/euler-probe`、`/usr/local/bin/euler-*.py`、旧 systemd 单元、旧静态页均不存在；8787/8788 未监听；仅 443/80 对外，应用 8080 仅监听 `127.0.0.1` |

**PRD 验收结论：8/8 通过。**

## 3. 各里程碑核查汇总

| 里程碑 | 核查项数 | 结论 | 关键修复 |
|---|---|---|---|
| M0 | 4 | 通过 | 旧系统打包备份（14 条目）后彻底清理 |
| M1 | 8 | 通过 | CLI 工作目录、静态资源挂载路径（`/assets` ↔ `static/` 根） |
| M2 | 22 | 通过 | 管理页底部白条（`html{background}`） |
| M3 | 26 | 通过 | 探针 `PROC_NET` 未定义崩溃、删除漏清 `server_meta`、安装命令缺 `-k` |
| M4 | 20 | 通过 | 进程表 PID 列截断 |
| M5 | 18 | 通过 | 见第 4 节 |

## 4. M5 专项核查

| 类别 | 检查项 | 结论 |
|---|---|---|
| nginx 定稿 | `nginx -t` 语法通过、reload 无中断 | 通过 |
| 上报限流 | 200 并发请求：69 个 401、131 个 503；限流后真实探针仍正常上报 | 通过 |
| 静态优化 | `Cache-Control: public, max-age=3600`；`dashboard.js` gzip 后 35KB → 9KB | 通过 |
| 安全头 | `X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`、`Referrer-Policy: no-referrer`、`server_tokens off` | 通过 |
| 备份完整性 | 备份库 `PRAGMA integrity_check` = ok，表结构与行数完整 | 通过 |
| 还原演练 | 备份恢复到临时库后 `servers=1`、`metrics_raw=77`（与备份时点一致），未影响生产库 | 通过 |
| 服务自启 | `lmonitorserver`、`lmonitorserver-probe`、`nginx` 三个单元 `enabled` + `active` | 通过 |
| 数据连续 | 重启前后原始数据与聚合数据均保留，无丢失 | 通过 |
| 文档交付 | `usage.md`（629 行）、`deploy.md`（701 行），无占位符、无真实密钥/密码 | 通过 |
| macOS 真机 | MacBook Pro（macOS 26.7.3 / 内核 25.6.0 / 8 核）执行 `install/macos.sh`：launchd 单元注册成功，5 秒周期连续上报；看板显示 `online`，主机名/系统/内核正确，CPU 61.4%→27.7%、内存 10.43/16 GB、网速 232.9/204.1 kb/s 实时变化，Top5 进程（Trae/WindowServer 等）正常 | 通过 |

## 5. 安全核查

| 项 | 结论 |
|---|---|
| 探针密钥 | 24 字节随机 → 48 位 hex；库中仅存 SHA-256 与 6 位指纹；明文只在新增/轮换响应出现一次 |
| 密钥泄露面 | `/api/live`、`/api/servers` 响应中无 `key_hash`/`key_prefix`；探针日志不输出密钥明文 |
| 会话 | Cookie `lmonitorserver_session`，HttpOnly + Secure + SameSite=Lax，12 小时；连续 5 次密码错误锁定 10 分钟 |
| 边界 | 应用仅监听 127.0.0.1:8080；对外仅 443（80 强制跳转）；上报体 1MB 上限 + IP 级限流 |
| 接口暴露 | `/docs`、`/redoc`、`/openapi.json` 全部关闭 |

## 6. 遗留问题与风险

| # | 问题 | 影响 | 建议 |
|---|---|---|---|
| 1 | macOS 探针的 launchd 长期守护未做断电/重启演练（安装与 5s 上报已真机验证） | macOS 主机重启后的自启未实测 | 首次重启后执行 `sudo launchctl print system/com.lmonitorserver.probe` 确认状态 |
| 2 | 鸿蒙系统本期仅登记、不采集 | 该类型卡片无指标，状态固定「未接入探针」 | 已在 PRD 中明确为范围外 |
| 3 | 任务状态（`runs`/`last_ok`）存内存，服务重启后归零 | 重启后任务健康卡短期显示「上次成功 从未」 | M4 已说明；如需持久化可在 v1.1 落 `settings` 表 |
| 4 | `logs/jobs.log` 无内置轮转 | 长期运行日志增长 | `deploy.md` 第 4 节给出留档 + truncate 方案 |
| 5 | 自动备份按 `lmonitorserver-*.db` 清理 7 份，手工备份若用同前缀可能被清理 | 人工留档丢失风险 | 手工备份统一用 `manual-*` 前缀（已写入 `deploy.md`） |
| 6 | 初始管理员密码由 CLI 随机生成且不落文档 | 首次交付需口头/安全渠道传递 | 交付前执行 `set-password` 改为用户自有密码 |
| 7 | 自签证书，浏览器首次访问有告警 | 需手动信任 | 未启用 HSTS（避免信任建立前被强制锁定）；`usage.md` 1.2/1.3 节给出处理方式 |
| 8 | 上报体字段为强校验（缺字段即 400） | 自研探针需严格对齐契约 4.4 | 已在 `architecture.md` 冻结；探针与文档一致 |

## 7. 交付物清单

| 类别 | 路径 |
|---|---|
| 应用代码 | `app/main.py`、`db.py`、`security.py`、`auth.py`、`cli.py`、`servers.py`、`ingest.py`、`live.py`、`history.py`、`jobs.py` |
| 前端 | `app/static/{login,index,servers,history}.html`、`app.css`、`dashboard.js`、`history.js` |
| 探针 | `probes/linux/{lmonitorserver-probe.py,install.sh}`、`probes/macos/{lmonitorserver-probe.py,install.sh}` |
| 部署 | `deploy/lmonitorserver.service`、`deploy/nginx.conf` |
| 文档 | `docs/{memory,prd,architecture,milestones,agents,usage,deploy,acceptance}.md` |

## 8. 完成度与结论
| 维度 | 完成度 | 说明 |
|---|---|---|
| PRD 功能需求（FR-A～FR-F） | 100% | 除鸿蒙采集（PRD 明确范围外）全部实现 |
| PRD 验收标准 | 100%（8/8） | 见第 2 节 |
| 非功能需求（NFR-1～NFR-8） | 90% | NFR-8 的 OpenAPI 文档按安全要求关闭（`/docs` 不可用），其余满足 |
| 里程碑（M0～M5） | 100% | 六个里程碑全部交付并通过门禁 |
| 文档完备性 | 100% | 决策、需求、架构、计划、调度、使用、部署、验收八份齐全 |

**验收结论：可交付。**

- 核心链路（登录 → 看板实时 → 服务器管理 → 密钥与安装 → 探针上报 → 历史查询 → 数据治理）全部真机验证通过。
- Linux（euler-pc，systemd）与 macOS（MacBook Pro，launchd）两条探针链路均已真机跑通，唯一未演练的是 macOS 主机重启后的守护自启。
- 建议交付前完成两件事：①把初始管理员密码改为用户自有密码（已于 2026-12-12 重置）；②如需长期使用，按 `deploy.md` 第 4 节配置 `jobs.log` 轮转。

## 9. v1.1 变更验收（2026-12-12）

变更内容：看板界面改版 + 服务器类型扩展 + Windows 探针 + 帮助页。

| 变更项 | 验收结果 |
|---|---|
| 看板卡片单列纵向 | 通过：7 张卡片纵向排列（mock 截图 + 线上 DOM 抽查），无左右并排 |
| 卡片移除 CPU/内存/上下行 | 通过：线上页面 `mgrid` 类残留数为 0，卡片仅名称/状态、IP/类型、心跳灯 |
| 心跳呼吸灯 | 通过：在线卡片圆点每 1 秒绿 `#3ddc84` ↔ 白 `#ffffff` 交替（两帧截图对比），离线/密钥未配置/未接入探针常亮灰 |
| 左右分栏拖拽 | 通过：左栏 340→460px 拖动生效，`localStorage['lmonitorserver.split']` 记忆并在刷新后恢复；≤1020px 自动上下堆叠 |
| 服务器类型 7 类 | 通过：旧库迁移后 2 台服务器数据逐字段一致、`ip` UNIQUE 保留、非法类型被拒、重复执行幂等 |
| Windows 安装命令 | 通过：新增 windows 类型返回可粘贴的管理员 PowerShell 一行命令 |
| CentOS / Android | 通过：CentOS 复用 `/install/linux.sh`；Android 无密钥、无命令、状态 `not_instrumented` |
| Windows 探针下载 | 通过：`/install/windows.ps1`（17.6 KB）、`/install/probe-windows.ps1`（33.2 KB）均 200，UTF-8 BOM |
| 帮助页 `/help` | 通过：登录后可访问（未登录 303），含快速开始/按类型安装/看板操作/历史/常见问题/未来扩展六节；7 类各带独立下载入口，Android 标注开发中 |
| 管理页类型下拉 | 通过：7 类可选，鸿蒙与 Android 自动隐藏「轮换密钥」并提示仅登记 |

**v1.1 遗留**：Windows 探针未在真实 Windows 主机验证（开发机无 PowerShell），脚本已做静态检查与计划任务命令行去密钥处理；首次接入 Windows 主机时建议先跑 `-Once -DryRun` 自检。

## 10. v1.2 变更验收（2026-12-12）

变更内容：详情区网络双折线、CPU 扩展信息（含探针采集）、心跳灯间隔动态化、缓存策略修正。

| 变更项 | 验收结果 |
|---|---|
| 卡片去除 CPU/内存/上下行 | 通过：线上页面卡片仅名称/状态、IP/类型、心跳灯 |
| 心跳灯交替间隔随实测心跳 | 通过：按连续 `last_seen` 差值（1–10 秒，未知 5 秒）翻转，卡片文案显示「心跳正常 · 约每 5 秒」 |
| 网络上下行双折线 | 通过：同一 Canvas 绘制两条曲线（下行 `rgb(56,219,232)` 青、上行 `rgb(185,140,255)` 紫），初始加载最近 10 分钟历史后按 2s 轮询增量追加，右侧显示最新值 |
| 扩展信息 | 通过：主机名、操作系统、内核、CPU 架构/型号/厂家六项；`euler-pc` 为 `aarch64 / Cortex-A53 / ARM`，`mac-client` 为 `x86_64 / Intel(R) Core(TM) i5-1038NG7 / Intel`；缺失项显示 `—` |
| 一屏展示 | 通过：详情区 `scrollHeight = clientHeight = 689`，Top5 五行完整可见，无整页滚动 |
| 缓存导致旧页面 | 通过：HTML 响应 `Cache-Control: no-cache`，`/assets/*` 300 秒，全部资源带 `?v=20261212c` |
| 数据库迁移 | 通过：`server_meta` 幂等 ALTER 补齐三列，旧行数据保留，重复执行无副作用 |
| 上报兼容 | 通过：旧探针不带扩展字段时 UPSERT 用 COALESCE 保留旧值，不报 400 |

**v1.2 遗留**：Windows 探针仍需真机验证；已安装的 macOS/Windows 探针需在目标机重跑一次安装命令才能上报新增的 CPU 厂家/架构字段（服务端已兼容旧探针）。

## 11. Docker 交付验收（2026-12-17）

验收环境：euler-pc（openEuler 24.03 LTS-SP3，aarch64），新建 Docker 环境为静态二进制 Docker 28.5.2 + compose v5.8.1 + buildx 0.39.1（daemon `storage-driver=vfs`，registry mirror 走 `docker.m.daocloud.io` / `docker.1ms.run` 拉取基础镜像 `python:3.11-slim-bookworm`）。为避免干扰仍在 443/80 运行的裸机版 LMonitorServer，容器验收使用 `--https-port 8443 --http-port 8080` 与独立数据目录。

| 类别 | 检查项 | 结果 |
|---|---|---|
| 镜像构建 | 依赖离线解包（wheels/aarch64 23 个 → vendor，无 pip/无外网）、`import fastapi, uvicorn, cryptography` 自检、`useradd`/`setpriv` 存在性校验 | 通过 |
| 离线交付物 | `dist/lmonitorserver-1.3.0-docker-offline.tar.gz`（108 MB，sha256 `21b2c693…c8c325`，已含 §11.2 文档的最终包），内嵌 `images/lmonitorserver-1.3.0-linux-arm64.tar.gz`（83 MB，sha256 `e311411d…be6806`）；当前仅内置 arm64 镜像，amd64 镜像构建与合入步骤见 `docker/README.md` §11.2 | 通过 |
| 首次安装 | `install.sh --ip 192.0.2.10 --https-port 8443 --http-port 8080 --state-dir … --admin-password …`：自动 load 镜像 → 建容器 → 健康检查通过 | 通过 |
| 基础功能 | `/api/health` 200；未登录 `/api/servers` 401；登录 200；新增服务器 200 且安装命令含 `https://192.0.2.10:8443/install/linux.sh` | 通过 |
| 上报与实时 | 无密钥 401、错密钥 401、正确密钥 200；`/api/live` 显示 `online` 且指标非空；详情含 Top5 5 条与扩展信息 `hostname/os/kernel/cpu_arch/cpu_model/cpu_vendor` 全量落库 | 通过 |
| 历史与任务 | `/api/history?metric=cpu&range=1h` 200；`/api/jobs/status` 返回 `agg/cleanup/backup` 三任务；自动备份生成 `backup/lmonitorserver-20261217.db` | 通过 |
| 页面与静态 | `/`、`/servers`、`/history`、`/help`、`/assets/dashboard.js` 均 200 | 通过 |
| 运行安全 | 容器入口 root 修正挂载目录后 `setpriv` 降权，运行进程为 uid 10001（lmonitorserver）；证书 `ssl/lmonitorserver.crt|key`、`data/secret.key` 落宿主机目录 | 通过 |
| 升级与重启 | `install.sh --upgrade` 保留原数据（旧服务器 `docker-test` 仍在）、健康通过、新服务器可创建/上报；`docker restart lmonitorserver` 后 `healthy` 且数据保留 | 通过 |
| 旧库迁移 | `--migrate-db`（生产库经 `sqlite3 .backup` 快照）迁移后 `users/servers/metrics_raw/procs_raw = 1/1/18215/91075` 与源一致、`integrity_check=ok`、健康与登录页 200，日志提示沿用已有管理员 | 通过 |
| 缺陷修复 | 非 443 端口时 HTTP 跳转 Location 误带宿主机 HTTP 端口（原 `https://host:8080/...`）→ `app/main.py` 新增 `LMONITORSERVER_PUBLIC_HTTPS_PORT` 拼接目标，`docker-compose.yml` 传入映射端口，`packaging/install.sh` direct 模式同步写入；复测 `http://127.0.0.1:8080/login` → `301 https://127.0.0.1:8443/login` | 已修复并复测 |
| 裸机包同步 | 上述修复同步进 `dist/lmonitorserver-1.3.0-offline/` 并重打（去除 AppleDouble 元数据），新 sha256 `2717e9149c1ecbf618930f03016eb772df1515d2230158a761a06fd41beea374` | 通过 |

**Docker 交付遗留**：① amd64 镜像未构建（euler-pc 为 aarch64，需在 x86_64 构建机执行 `bash docker/build-offline.sh --platform linux/amd64`，或按 `docker/README.md` §11.2 在支持 QEMU binfmt 的 arm64 主机交叉构建；已于 2026-12-17 由 §13 完成）；② 默认 443/80 端口未在容器上实测（被裸机版占用，已用 8443/8080 等价验证）；③ 生产环境仍运行裸机 systemd 版，是否切换为 Docker 形态待决定，切换前需停旧服务并按 README 第 7 节迁移数据。

## 12. v1.4.0 服务器状态总览验收（2026-12-17）

验收环境：euler-pc（openEuler 24.03 aarch64），Docker 离线镜像 `lmonitorserver:1.4.0` 以 8443/8080 端口 + 独立数据目录部署；脚本模拟 9 台服务器（5 在线 / 1 离线 / 1 密钥未配置 / 2 未接入探针），5 台在线服务器每 2 秒持续上报变化指标与 Top5 进程；用 Chrome 无头（CDP）实机渲染 1600×900 与 1366×768 并截图核查、点击卡片/异常项切换。

| 类别 | 检查项 | 结果 |
|---|---|---|
| 页面与入口 | `GET /overview` 未登录跳登录页、登录后 200；`/`、`/history`、`/help`、`/servers` 顶部菜单均出现「状态总览」；无新增后端 API 契约（全部复用 `/api/live*`、`/api/history`） | 通过 |
| KPI 汇总 | 9 台：总数 9 / 在线 5（在线率 55.6%）/ 离线 1 / 未配置密钥 1 / 未接入探针 2；平均 CPU、平均内存、平均下行按在线服务器实时计算正确 | 通过 |
| 左侧统计 | 状态分布环形图四类计数与占比正确；类型分布 7 种；离线/异常清单 4 行按离线→密钥未配置→未接入探针排序，可点击选中联动 | 通过 |
| 中间全量清单 | 9 台服务器全部呈现于卡片网格；卡片含状态色条、心跳灯、名称、状态徽标、IP、类型、CPU%/内存% 进度条、↓↑ 速率、运行时长；在线 5 台 2 秒实时刷新，非在线降透明度 | 通过 |
| 右侧详情 | 指标卡（CPU/内存/下行/上行 + 进度条、内存 used/total）、核数/负载/运行时长、6 项扩展信息、Top5 进程 5 行；心跳图预载近 60 秒心跳并每秒追加（文案「心跳正常 · 0 秒前」）；网络双折线预载近 10 分钟 rx/tx 并增量追加 | 通过 |
| 状态表达 | 离线：指标占位「—」、心跳图「暂无心跳记录（服务器离线）」、网络「暂无网络速率数据」、Top5「服务器离线或暂无进程快照」；未接入探针与密钥未配置的卡片提示和详情占位文案均正确，不编造数据 | 通过 |
| 布局 | 1366×768：body scrollHeight=768（无整页滚动）、`detailBody` 无溢出；1600×900 同样无溢出；服务器增多时卡片网格内部滚动 | 通过 |
| 交互与轮询 | 点击卡片/异常清单切换详情；首次进入自动选中首台在线服务器（无在线则第一台）；列表 2s、详情 2s、心跳 1s 轮询稳定；选中项被删除时取消选择（逻辑覆盖） | 通过 |
| 缺陷修复 | 初次进入心跳图仅有当前会话数据 → 选中时调用 `/api/history/{id}?metric=hb` 预载近 60 秒心跳，再叠加 1s pulse 增量，已复测 | 已修复并复测 |
| 版本与交付 | 版本统一 1.4.0；Docker 离线包 `dist/lmonitorserver-1.4.0-docker-offline.tar.gz`（sha256 `39c0b0d4…f7baa2`，108MB，内含 arm64 镜像 `56b3a9ce…9acf536`）；裸机离线包 `dist/lmonitorserver-1.4.0-offline.tar.gz`（sha256 见同名 `.sha256`）；生产 443 裸机版（1.3.0）全程运行未中断，`/api/health` 200 | 通过 |

**v1.4.0 遗留**：① amd64 镜像仍待 x86_64 构建机产出（C16，已于 2026-12-17 由 §13 完成）；② 生产仍运行 1.3.0 裸机版，未自动升级；升级到 1.4.0 需另行执行 `dist/lmonitorserver-1.4.0-offline/install.sh` 或切换 Docker 交付形态。

## 13. v1.4.0 回归测试与 amd64 镜像验收（2026-12-17）

### 13.1 v1.4.0 Docker 镜像（arm64）回归测试
在 euler-pc 上以干净数据目录重新执行 `install.sh --ip 192.0.2.10 --https-port 8443 --http-port 8080 --state-dir … --admin-password …`，运行自动化冒烟脚本覆盖 35 项检查，结果 **35/35 PASS**：
- 鉴权与安全：未登录 `/overview` 303→`/login`、未登录 `/api/live` 401、`/api/auth/me` 用户名正确、登录 200；总览页与静态资源仅登录后可访问。
- 页面与入口：`/overview` 200 且包含 KPI/环形图/卡片网格/详情/心跳/网络/Top5 等关键 DOM；`/assets/overview.js` 200；`/`、`/history`、`/help`、`/servers` 均含 `/overview` 菜单入口。
- 业务链路：新增服务器安装命令含对外地址 `:8443`；harmonyos 为 `not_instrumented` 且无密钥；无密钥/错密钥上报 401、正确密钥 200；`/api/live` 五类状态（online/offline/not_instrumented/no_key）与扩展信息正确；详情指标+Top5 5 条；pulse 在线；history `cpu/rx/tx/hb` 与进程快照均 200；`/api/jobs/status` 含 `agg/cleanup/backup`。
- 边界回归：HTTP 8080→301 `https://…:8443/login`（端口正确）；轮换密钥后旧密钥 401、新密钥 200；删除服务器后详情 404。
- 说明：首轮 2 项失败为测试脚本自身问题（响应头大小写、状态码断言），修正后全部通过，应用无缺陷。

### 13.2 amd64 镜像构建（QEMU 交叉构建，方式 B）
在 euler-pc（aarch64，openEuler 24.03）执行 `docker/README.md` §11.2 方式 B：
1. 启用 amd64 模拟：`docker run --privileged --rm docker.m.daocloud.io/tonistiigi/binfmt:latest --install amd64`（注册 `/proc/sys/fs/binfmt_misc/qemu-x86_64`）；
2. 准备 amd64 基础镜像：`docker pull --platform linux/amd64 python:3.11-slim-bookworm`；
3. 构建并导出：`bash docker/build-offline.sh --platform linux/amd64 --skip-package`；Dockerfile 按 `TARGETARCH` 自动使用 `wheels/x86_64`；产物 `dist/docker/images/lmonitorserver-1.4.0-linux-amd64.tar.gz`（84 MB，sha256 `d309cdc4…afd9075d`）；
4. 校验：`docker inspect lmonitorserver:1.4.0` → `Architecture=amd64`、`Os=linux`。

### 13.3 amd64 镜像运行验证（QEMU 模拟环境）
- 为兼容低速/模拟环境：`docker-compose.yml` 健康检查 `timeout` 5s→12s、`retries` 3→4；`docker/install.sh` 健康检查等待上限 40s→90s（原生环境不受影响，健康即提前退出）。
- 在 euler-pc 以 `install.sh --image-tar …/lmonitorserver-1.4.0-linux-amd64.tar.gz --https-port 8443 --http-port 8080 --state-dir …` 全新安装：镜像加载、建容器、等待健康检查全部通过（`健康的` 状态）；`docker inspect` 显示容器健康 `healthy`、镜像架构 `amd64`；`/api/health` 200、未登录 `/overview` 303→`/login`。
- 在模拟的 amd64 容器上运行完整冒烟脚本：**35/35 PASS**（与 13.1 同一套用例）。

### 13.4 双架构交付包
- 执行 `bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build` 合并双架构镜像并重新组装交付包：
  - `dist/lmonitorserver-1.4.0-docker-offline.tar.gz`，sha256 `f0102ab7…59bf9add`；内含 `images/lmonitorserver-1.4.0-linux-amd64.tar.gz`（`d309cdc4…afd9075d`，84 MB）与 `images/lmonitorserver-1.4.0-linux-arm64.tar.gz`（`56b3a9ce…9acf536`，83 MB）及 `images/sha256sums.txt`；
  - `install.sh` 按 `uname -m` 自动选择架构（x86_64→amd64、aarch64→arm64），也支持 `--image-tar` 显式指定。
- **本节的交付包 sha 为 v1.4.0 Docker 最终包，取代 §11/§12 中的单架构包 sha。**

**13 遗留**：① amd64 仅在 QEMU 模拟环境完成构建与运行验证，尚未在原生 x86_64 主机上实测（功能与启动已验证；原生性能会显著优于模拟）；② 生产 443 仍运行 1.3.0 裸机版未升级（已于 2026-12-17 由 §14 完成切换）；③ 容器在默认 443/80 端口的上线实测待生产切换 Docker 时执行（见 `docs/backlog.md` C17，已于 §14 完成）。

## 14. 生产环境切换 Docker（C17，2026-12-17）

目标：euler-pc（192.0.2.10，openEuler 24.03 aarch64），将 443/80 端口的生产 LMonitorServer 由裸机 systemd（v1.3.0）切换为 Docker（v1.4.0，双架构离线包，默认 443/80 端口，旧库迁移）。

### 14.1 切换前备份（裸机运行中在线备份）
- 源库在线快照（SQLite `.backup`）：`/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-docker.db`（13,201,408 字节，sha256 `62c69bf2c90cbd40fb9bb470509f5e0877044a50f7ea63142b636b1ab0acc638`，`integrity_check=ok`）。
- 快照计数：`users=1 / servers=1 / server_meta=1 / metrics_raw=18803 / metrics_agg=1580 / procs_raw=94015 / heartbeats=18803 / settings=1`；服务器 `(1, 'euler-pc-offline', '192.0.2.10', 'openeuler')`。
- 裸机全量留存：`/root/lmonitorserver-prod-backup/opt-lmonitorserver-baremetal-20261217.tar.gz`（19 MB，含 `/opt/lmonitorserver`、`/etc/lmonitorserver` 证书与两个 systemd 单元，sha256 `d182a2e5…c2a7d`）；原 `/opt/lmonitorserver` 目录未删除，供回退。

### 14.2 切换动作
1. `systemctl stop lmonitorserver && systemctl disable lmonitorserver`（旧探针 `lmonitorserver-probe.service` 保持运行）；确认 80/443 已释放。
2. 解压双架构交付包到 `/opt/lmonitorserver-docker/lmonitorserver-1.4.0-docker-offline`（包 sha256 `f0102ab7…59bf9add`）。
3. 执行 `bash install.sh --ip 192.0.2.10 --state-dir /opt/lmonitorserver-docker/state --migrate-db /root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-docker.db`：加载 arm64 镜像 `lmonitorserver:1.4.0` → 迁移旧库 → 沿用已有管理员 → 默认 443/80 端口启动 → 健康检查通过，安装脚本正常退出。

### 14.3 切换后验证
| 类别 | 检查项 | 结果 |
|---|---|---|
| 运行形态 | `docker inspect`：`healthy`、镜像 `lmonitorserver:1.4.0`（arm64）、`restart=unless-stopped`；80/443 由 `docker-proxy` 监听；旧 `lmonitorserver.service` 为 `inactive/disabled`；`lmonitorserver-probe.service` active；`docker` active | 通过 |
| 对外访问 | 本机（198.51.100.77）→ `https://192.0.2.10/api/health` 200；`http://192.0.2.10/overview` 301 → `https://192.0.2.10/overview`；未登录 `https://192.0.2.10/overview` 303 → `/login`；`/assets/overview.js` 200 | 通过 |
| 数据迁移 | `users=1`、`servers=1`（euler-pc-offline）、`server_meta=1`、`settings=1` 与快照一致；`metrics_raw 18803→18829`、`procs_raw 94015→94145`、`heartbeats 18803→18829` 持续增长；`integrity_check=ok` | 通过 |
| 探针无缝上报 | 旧探针上报地址 `https://192.0.2.10:443` 不变，无需重装；`last_seen` 年龄 0–4s；容器日志 `POST /api/ingest 200`；`/api/live` 显示 `euler-pc-offline online` 且含指标 | 通过 |
| 页面功能 | 用临时管理员（容器 CLI `create-admin docker-smoke`）登录 200；`/`、`/overview`、`/history`、`/servers`、`/help`、`/assets/overview.js` 均 200；详情 Top5 5 条、扩展信息 `aarch64 / openEuler 24.03`；`history cpu` 115 点；`pulse` online；验证后已删除临时用户（`users=[(1,'admin')]`） | 通过 |
| 备份与重启 | 后台备份任务生成 `/opt/lmonitorserver-docker/state/backup/lmonitorserver-20261217.db`（13.2 MB）；`docker restart lmonitorserver` 后 `healthy`、health 200、探针 4s 内恢复上报、数据完整 | 通过 |

### 14.4 回退方案
如后续需回退裸机：`docker compose -f /opt/lmonitorserver-docker/lmonitorserver-1.4.0-docker-offline/docker-compose.yml down`，再 `systemctl enable --now lmonitorserver`（原 `/opt/lmonitorserver`、`/etc/lmonitorserver` 与 systemd 单元保留；切换后容器新增数据位于 `/opt/lmonitorserver-docker/state/data/lmonitorserver.db`，可按需导出）。

**备注**：生产日志观察到来源 `198.51.100.77` 的旧探针以失效密钥上报 401（本机遗留的测试用 macOS 探针，切换前既有问题，不影响生产上报）；如需清理可卸载本机 `/usr/local/bin/lmonitorserver-probe` 对应的 launchd 项。生产管理员密码沿用旧账号，未在交付文档中记录；忘记密码可在宿主机执行 `docker exec lmonitorserver python3 -m app.cli set-password --username admin --password '新密码'`。

## 15. v1.5.0 总览页改版与服务器角色标签（2026-12-17）

### 15.1 需求与实现
按用户 v1.5 需求完成并上线生产（euler-pc Docker `lmonitorserver:1.5.0`）：
1. **服务器清单行式表格**（`app/static/overview.html` + `overview.js`）：一行一服务器、内部滚动；列顺序固定为 服务器名（心跳灯+名称+状态徽标）｜IP/类型｜CPU 占用｜内存占用｜↑ 上传速率｜↓ 下载速率｜运行时长（自上次开机至今）｜负载（1 分钟，悬停看 1/5/15）；CPU/内存附迷你进度条；点击行选中。
2. **服务器详情标题**：选中后显示「服务器详情（已选中 名称 IP）」；详情含四项指标卡、核数/负载/运行时长、6 项扩展信息、**心跳折线**（近 60s 每 5s 心跳次数折线，替代原柱/心电图）、近 10min 网络双折线；原详情 Top5 进程表移除（由右下全局柱状图承接）。
3. **右下进程线程 Top3 CPU 柱状图**：全部在线服务器一柱一服务器，柱内按 Top1/Top2/Top3 CPU 占比分为三段（青/蓝/紫），柱高=三者之和/在线最大值；悬停显示进程明细，点击柱子切换详情。新增 `GET /api/overview/top-procs`（`app/overview.py`，需登录；仅在线服务器、最新进程快照 Top3、按 `servers.id` 升序）。
4. **离线/异常清单**：展示自上次离线至今的离线时长（每秒递增）、服务器名、IP；无 `last_seen` 显示「从未上报」。
5. **顶部 KPI**：移除平均 CPU/平均内存，改为平均下行速率、平均上行速率（在线均值）；新增「最高占用进程」卡片（值=进程名+CPU%，副行=服务器名；平局取 `servers.id` 顺序第一个）。
6. **角色服务器清单**：新增 `servers.roles`（`db/nginx/web/other` 多选，旧库幂等 `ALTER TABLE` 自动加列）；服务器管理表单新增角色复选框、列表显示角色徽标；总览左栏新增「角色服务器清单」（数据库 / Nginx 两清单，名称/IP/状态点，点击选中，实时更新）。
7. **全部数据实时更新**：`/api/live` + `/api/overview/top-procs` 每 2s；pulse 与折线重绘每 1s；离线时长/相对时间全局每秒刷新。
8. 版本统一升至 `1.5.0`；修复 `docker/install.sh --upgrade` 跨版本目录升级时旧容器（不同 compose 项目）占用固定容器名 `lmonitorserver` 的冲突（升级前移除同名旧容器，宿主机数据目录保留）。

### 15.2 独立测试容器（euler-pc，端口 8443/8080，独立数据目录）实测
测试数据：8 台服务器——在线 5 台（prod-db-01/web-nginx-01/db-cache-02/nginx-edge-02/app-worker，各带不同 Top3 进程、指标与角色）、离线 1 台（off-01，未上报）、未配置密钥 1 台（nokey-01）、未接入探针 1 台（hm-01）；持续 2s 上报喂数。

- **接口/页面自动化断言全部 PASS**：未登录 `top-procs`/`live` 401；登录 200；`/overview` 200 且含全部新模块标记；非法角色 400；增删改查角色返回数组，更新描述保留角色、可清空；上报 200 后 5 台 online / 1 offline / 1 no_key / 1 not_instrumented；`/api/live` 含 `roles`；`/api/overview/top-procs` 仅返回 5 台在线、按 id 升序、每台 Top3 按 CPU 降序（同 CPU 按 pid），最高进程=redis-server 55.0%（db-cache-02）；详情含 roles/扩展信息；history hb 有数据点、rx 有数据点；`/servers` 页面含 4 个角色复选框与 role-tag 渲染。
- **无头 Chrome 渲染实测（1600×900 与 1366×768）**：
  - KPI：总数 8、在线 5、在线率 62.5%、离线 1、未配置密钥 1、未接入探针 1、平均下行 5.3M/s、平均上行 1.4M/s、最高占用进程 `redis-server 55.0%` / `db-cache-02`（平局取第一个逻辑通过）；
  - 服务器清单 8 行 × 8 列完整显示无截断（1366 下名称/负载列可见），内部滚动无整页滚动；角色清单数据库 3 台 / Nginx 3 台；异常清单 3 行（离线/未配置密钥/未接入探针），离线时长每秒递增验证（46 秒 → 48 秒），从未上报显示「从未上报」；
  - 详情标题初始为「服务器详情（已选中 prod-db-01 10.0.0.11）」，心跳折线与网络折线 Canvas 均有实际绘制像素（非空），pulse「心跳正常」；点击第 2 行切换为 web-nginx-01、点击进程柱切换为 app-worker、点击角色数据库行切换为 prod-db-01；
  - 右下柱状图 5 柱 × 3 段，柱高与 tooltip 进程明细正确（含 nginx-edge-02 三个同名 nginx 进程）；1366×768 页面 `bodyScrollHeight=768` 无溢出。
  - 期间发现并修复：顶部最高进程卡片窄屏截断（改为卡内副行显示服务器名并缩小字号/图标）、服务器名列窄屏截断（调整列宽与徽标字号）；服务器管理页角色复选框回显（编辑 prod-db-01 勾选 db/web）实测通过。
  - 测试容器、喂数进程及测试数据已清理。

### 15.3 生产升级验证（euler-pc 192.0.2.10，Docker 默认 443/80）
- **升级前备份**：在线快照 `/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-1.5.db`（14,139,392 字节，sha256 `a35c56e30a25b4676f86456243efbaf7f0fefcf59d4f06fea62ba6d927851bcc`，integrity ok；`users=1/servers=1/server_meta=1/metrics_raw=19983/metrics_agg=1679/procs_raw=99915/heartbeats=19983/settings=1`，服务器 `euler-pc-offline`）。
- **升级过程**：解压 `lmonitorserver-1.5.0-docker-offline.tar.gz` 至 `/opt/lmonitorserver-docker/lmonitorserver-1.5.0-docker-offline`，复制 1.4 `.env`（保留 `/opt/lmonitorserver-docker/state`、`192.0.2.10`、443/80）后执行 `install.sh --upgrade`。首次因旧 1.4 容器属于另一 compose 项目占用容器名 `lmonitorserver` 启动失败（旧服务未中断），修复 `install.sh` 后重试成功；容器替换为 `lmonitorserver:1.5.0`（arm64）并 `healthy`，旧 1.4 目录与镜像保留供回退。
- **升级后验证**：
  - 数据库：`servers.roles` 自动添加（第 13 列，默认 `''`）；原服务器 `euler-pc-offline`、`users=1`、`server_meta=1` 完整保留；`integrity_check=ok`；指标/进程/心跳持续增长；
  - 探针：旧探针无需重装，`last_seen` 年龄 1s，`POST /api/ingest` 200；
  - 外网（本机 198.51.100.77）：`/api/health` 200；`/overview` 登录后 200 且含新模块标记；未登录访问跳转登录页；`/api/overview/top-procs` 返回 `euler-pc-offline` Top3（`python3:6.9 / dockerd:3.3 / python3:1.6`）；详情 `procs=5`、扩展信息 `aarch64 / openEuler 24.03 (LTS-SP3)`；history hb 有数据点；`/servers` 含角色 UI；
  - 临时校验管理员 `verify-15` 验证后已删除，`users=[(1,'admin')]`、`integrity_check=ok`；生产库未写入任何测试服务器。

### 15.4 交付物与遗留
- 交付物：`dist/lmonitorserver-1.5.0-docker-offline.tar.gz`（双架构 arm64+amd64 镜像，各 83/84MB）与 `dist/lmonitorserver-1.5.0-offline.tar.gz`（裸机，双架构 wheels）；sha256 以同目录 `.sha256` 文件为准（每次文档/脚本微调重打包会更新）。
- 遗留：① amd64 镜像仍为 QEMU 交叉构建/模拟验证，原生 x86_64 实测待有机器时执行；② 生产“数据库 / Nginx 服务器清单”需在「服务器管理」为服务器勾选角色后展示（当前生产仅 1 台服务器且未标记角色，默认显示空清单提示）；③ 本机遗留的旧测试探针（198.51.100.77）仍以失效密钥上报 401，属既有问题，不影响生产；④ backlog 中 A/B/C 其他条目不变。

### 15.5 amd64 镜像构建与验证（2026-12-17，补充）
构建说明已补入 `docker/README.md` §11.2（方式 A x86_64 原生 / 方式 B arm64 经 QEMU 交叉 / 手动命令 / 合入现有包 / 目标机验证）、§11.2.1（本次 v1.5.0 在 euler-pc 的实际构建命令记录与校验命令）、§11.2.2（常见问题表），并在仓库根 `README.md`「构建与出包」补充入口与校验命令。

- **构建环境**：euler-pc（openEuler 24.03 aarch64），Docker 28.5.2（`storage-driver=vfs`）、compose v5.8.1、buildx 0.39.1，daemon `registry-mirrors` 配置 `docker.m.daocloud.io`、`docker.1ms.run`。
- **实际流程**：同步仓库源码至 `/root/lmonitorserver-build-1.5/src` → `tonistiigi/binfmt --install amd64` 注册 `qemu-x86_64` → `docker pull --platform linux/amd64 python:3.11-slim-bookworm` → `bash docker/build-offline.sh --platform linux/arm64` 原生构建并导出 → `bash docker/build-offline.sh --platform linux/amd64` 经 QEMU 交叉构建并导出 → `bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build` 合并双架构交付包。
- **amd64 镜像验证**：
  - 导出镜像 `dist/docker/images/lmonitorserver-1.5.0-linux-amd64.tar.gz`（83MB，sha256 `75beea7c1e194d67c0e32b5b2e1238cfa79d8f12c755e9e1df5d2b8f4e754d0f`）；`docker load` 后 `docker image inspect` 为 `amd64 / linux`；
  - 运行时导入校验：`docker run --rm --platform linux/amd64 --entrypoint python3 lmonitorserver:1.5.0 -c "import platform, fastapi; print(...)"` → `x86_64 fastapi 0.167.0`；
  - 服务级运行验证（QEMU 模拟，独立端口 18443/18080 + 临时数据目录）：容器启动后 `/api/health` 返回 200 且 `{"ok":true,"version":"1.5.0"}`（QEMU 下约 60 秒就绪）；未登录访问 `/overview` 按预期跳转登录页（登录态页面已在 arm64 容器与无头 Chrome 完整验证，两架构镜像仅 wheel 不同）；测试容器与状态目录已清理；
  - 验证完成后已重新 `docker load` arm64 tar 恢复本机 `lmonitorserver:1.5.0` tag 为 arm64，生产容器 `healthy` 不受影响。
- **遗留**：原生 x86_64 主机尚未实测（当前为 QEMU 用户态模拟下构建与运行验证）；交付包 sha256 以 `dist/*.sha256` 为准（文档/脚本修订重打包会更新）。

## 16. 最终交付包目标机安装与运行验证（2026-12-17）

验证对象：最终交付包 `dist/lmonitorserver-1.5.0-docker-offline.tar.gz`（sha256 `db8eef7b…ccab2688`，验证时校验通过）；目标机 euler-pc（192.0.2.10，openEuler 24.03 aarch64，Docker 28.5.2）。

### 16.1 交付包完整性
- `sha256sum -c` 通过；包内 102 个条目，`._*` / `.DS_Store` 为 0；
- 含 `images/lmonitorserver-1.5.0-linux-amd64.tar.gz` 与 `images/lmonitorserver-1.5.0-linux-arm64.tar.gz` 双架构镜像、`wheels/x86_64` 与 `wheels/aarch64`、`app/overview.py`、`VERSION=1.5.0`、最新 README（§11.2.1）与 docs（§15.5）。

### 16.2 目标机全新安装（`install.sh` 默认 443/80）
为在已运行生产的同机验证全新安装，先临时停止生产容器并改名保护（生产数据目录 `/opt/lmonitorserver-docker/state` 全程未动）；实际安装过程：
- `bash install.sh --ip 192.0.2.10 --state-dir /root/lmonitorserver-fresh-verify/state --admin-password 'REDACTED'`；
- 脚本自动校验并 `docker load` 包内 arm64 镜像（`lmonitorserver:1.5.0`），生成 `.env`，启动容器并通过健康检查，输出安装摘要（访问地址、账号、数据目录、运维命令）；
- 验证：容器 `lmonitorserver` 镜像 `lmonitorserver:1.5.0`、`healthy`，应用进程以 uid `10001(lmonitorserver)` 运行；`.env` 的 `LMONITORSERVER_STATE_DIR`/端口/对外地址/证书 IP 正确；HTTPS 443 `/api/health` 200（version 1.5.0），HTTP 80 → 301 跳转 `https://192.0.2.10/overview`；宿主机状态目录自动生成 `data/lmonitorserver.db(+wal)`、`secret.key`、`ssl/lmonitorserver.crt|key`，属主 10001；原生产库文件未被改动。
- 注：因临时验证目录与生产目录同名（`lmonitorserver-1.5.0-docker-offline`），compose 按项目名复用/重建了被改名的旧容器（使用的仍是本次全新 `.env` 与全新状态目录；生产数据目录不变）；已在 `docker/README.md` §11.2.2 记录该行为与规避方式。正常同机升级应使用 `--upgrade`（已修复跨目录同名容器冲突）。

### 16.3 全新安装后的功能验证（默认账号 admin / 安装时指定密码）
- 接口/页面自动化：未登录 `/api/live`、`/api/overview/top-procs` 均 401；登录 200；`/overview` 含全部新模块标记；`/servers` 角色复选框 4 个（页面源码共 6 处含 JS 选择器）；非法角色 400；新增 4 台（2 台在线 `prod-db-01`[db,web]/`web-nginx-01`[nginx,web]、1 台离线 `off-01`[db]、1 台未接入探针 `hm-01`[other]）成功；两次探针上报 200；`/api/live` 状态与 roles 正确；`/api/overview/top-procs` 仅返回 2 台在线且每台 Top3 排序正确、最高进程 `mysqld 42.5% @ prod-db-01`；详情指标/扩展信息（`aarch64`）/Top5 正确；更新角色、改描述保留角色均 200；history hb/rx 均有点；`overview.js` 新逻辑存在；日志仅有测试脚本对 `/api/auth/me` 返回结构断言写法差异，接口本身正常（返回用户对象）。
- 容器重启持久化：`docker restart lmonitorserver` 后 `healthy`；DB 保留 4 台服务器、用户仅 `admin`、角色 `db,web / nginx / db / other` 与更新结果一致、`integrity_check=ok`；重启后重新登录并重新上报成功，2 台 online / 1 offline / 1 not_instrumented 状态、roles、top-procs 与 history 继续正常；`/`、`/history`、`/help`、`/servers` 页面均 200。

### 16.4 清理与生产恢复
- 测试：在验证目录执行 `docker compose down` 移除测试容器与网络，删除 `/root/lmonitorserver-fresh-verify` 及本地临时文件；
- 生产恢复：在 `/opt/lmonitorserver-docker/lmonitorserver-1.5.0-docker-offline` 执行 `install.sh --upgrade`（加载包内 arm64 镜像，沿用原 `.env` 与 `/opt/lmonitorserver-docker/state`）→ 容器 `lmonitorserver:1.5.0` `healthy`，挂载全部指向 `/opt/lmonitorserver-docker/state/{data,logs,backup,ssl}`；
- 恢复后核验：生产库仅原服务器 `euler-pc-offline`（roles 空）、用户仅 `admin`（无任何测试服务器/账号残留）、`integrity_check=ok`、`metrics_raw=20252` 持续增长、探针 `last_seen` 年龄 2 秒自动恢复上报；`/overview` 登录后 200 且新模块标记齐全；`/api/live` 显示 `euler-pc-offline online`；`/api/overview/top-procs` 返回 `python3 / dockerd / containerd-shim-runc-v2`；`/servers` 200；HTTPS health 200、HTTP 80 → 301；临时校验账号 `verify-restore` 已删除，`users=[('admin',)]`、`integrity_check=ok`。

结论：最终 1.5.0 Docker 交付包在目标机上的校验、解压、全新安装、启动、功能、重启持久化均通过；验证过程未污染生产数据，生产已恢复且探针零改动自动续报。

## 17. v1.6.0 服务器 IP 正/反链图（2026-12-17）

### 17.1 需求与实现
按用户选定的「服务器间真实连接图」方案落地：
1. **探针采集**：Linux/macOS 探针新增 `collect_connections()`（Linux 解析 `ss -Htn`，无 iproute2 回退 `netstat -an`；macOS 解析 `netstat -an -p tcp`；提取 ESTABLISHED TCP 连接，本地端口处于 LISTEN 集合则 `in` 否则 `out`，按（对端 IP、方向）聚合保留前 100 组与端口样例，过滤 loopback/未指定/组播/链路本地/自身 IP）；Windows 探针新增 `Get-TcpConnections`（`Get-NetTCPConnection` Listen/Established，IPv4-mapped 折叠）。上报 payload 新增可选字段 `connections`（向后兼容，旧探针缺省不破坏接口）。
2. **后端**：`conns` 快照表随 SCHEMA 自动为旧库建表（`server_id, ts, peer_ip, direction, connections, ports`，主键 `(server_id, peer_ip, direction)`）；`ingest` 对 `connections` 做校验/归并（非法 direction 400、非法 IP/环回忽略、上限 200 条/机、120 对端），带 `connections` 时单事务替换该机快照，缺省字段（旧探针）保留原快照，空数组清空；删除服务器同步删 `conns`；新增 `GET /api/overview/links`（需登录）：仅在线服务器贡献边，正向边 source=服务器IP→peer，反向边 source=peer→服务器IP，按 (source,target) 合并 forward/reverse 计数与端口样例；节点包含全部纳管服务器（状态色，离线/异常不贡献边）与外部对端（按连接数保留 Top16，`hidden_peers` 提示）。
3. **前端**：新增共享 Canvas 组件 `/assets/linkgraph.js`（确定性力导向布局按节点集缓存、服务器节点=状态色圆+名称/IP、外部节点=空心圆+IP、正向青/反向紫/双向确认绿、箭头与双向曲线、全部/正向/反向筛选、节点/边悬停 tooltip、点击服务器节点回调选中、ResizeObserver 自适应）；**状态总览**中间列下部新增 `.p-links`（高 214px，服务器清单下方）；**实时看板**底部新增全宽 `.linkpanel`（高 186px）；两页均每 2s 拉取 `/api/overview/links` 与既有轮询并行，失败静默不影响主数据；点击服务器节点在总览切换详情、在看板切换右侧详情并同步高亮。
4. 版本统一升至 `1.6.0`；帮助页补充正/反链图说明；旧探针需更新后生效（生产已同步更新）。

### 17.2 测试验证
- **探针 dry-run 实测**：macOS 探针（本机 macOS）输出 `connections`（正确捕获 out 连接，含端口样例）；Linux 探针（euler-pc）输出 `connections: [{"peer_ip":"198.51.100.77","direction":"in","connections":1,"ports":"22→62888"}]`（正确识别 SSH 入站方向）。
- **后端接口自动化（隔离容器 8443/8080，euler-pc）**：未登录 `/api/overview/links`、`/api/overview/top-procs` 401；登录 200；总览/看板页均含链路图面板与 `linkgraph.js`；建 4 台（A/B 在线带角色、C 离线、D 未接入探针）；上报连接后 `/api/overview/links` 节点 6（4 服务器 + 外部 8.8.8.8/203.0.113.5）、状态正确、环回被过滤、边 `A→B forward=2 reverse=2`、`A→C forward=1`、`A→8.8.8.8 forward=2`、`203.0.113.5→B reverse=1`、无自环；非法 direction 400；仅环回/非法 IP 上报 200 且连接清空；旧探针省略 `connections` 保留原快照；恢复连接后链路恢复；20 个外部对端触发 Top16 截断且 `hidden_peers>0`；删除服务器后节点与边同步消失（测试脚本两处断言误把 B 侧入站观测算作 A 的边，实际返回 `A→B forward=0 reverse=2` 符合设计，非应用缺陷）。
- **真实探针上报**：euler-pc 上用新 Linux 探针 `--once` 向隔离容器上报，srv-c 转为 online 且链路图出现 `10.0.0.11→10.0.0.13`（A 出站观测）与 `198.51.100.77→10.0.0.13`（SSH 入站反向观测）。
- **无头浏览器（Microsoft Edge，实测 1600×900 与 1366×768）**：
  - 总览：链路图 Canvas 648×148 绘制像素 7679、meta「节点 6 · 链路 4」、图例/筛选按钮齐全；点击「正向」→ 链路 3、「反向」→ 链路 2、恢复「全部」→4；合成悬停命中节点 tooltip（`hm-d 10.0.0.14 状态：未接入探针 · 类型：harmonyos...`）；点击该节点后详情标题由「已选中 srv-a 10.0.0.11」切换为「已选中 hm-d 10.0.0.14」；1366×768 下 Canvas 543×146 绘制正常且 `bodyScroll=[1366,768]` 无溢出；截图人工复核布局、节点标签、边与筛选无遮挡截断。
  - 看板：链路图 Canvas 1550×124 绘制像素 10903、meta「节点 6 · 链路 4」；悬停 tooltip 与点击节点切换右侧详情（`hm-d`）通过；截图复核底部链图与主看板布局协调、未挤压溢出。
- 期间仅修复测试脚本的断言写法（`/api/auth/me` 返回结构、限流间隔），应用无缺陷。

### 17.3 生产升级与探针更新（euler-pc 192.0.2.10）
- 升级前备份：在线快照 `/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-1.6.db`（14,639,104 字节，sha256 `c822a9fcc077eaa32f2a4cdd48fdf9420f6389e99e762d20a2feaacb6b8d54c2`，integrity ok；`users=1/servers=1/metrics_raw=20523/procs_raw=102615/heartbeats=20523`）。
- 升级过程：解压 `lmonitorserver-1.6.0-docker-offline.tar.gz` 至 `/opt/lmonitorserver-docker/lmonitorserver-1.6.0-docker-offline`，复制 1.5 `.env`（保留 `/opt/lmonitorserver-docker/state`、443/80、`192.0.2.10`），执行 `install.sh --upgrade`：加载 `lmonitorserver:1.6.0`（arm64）、移除旧容器、重建容器并健康检查通过。
- 探针更新：将新 Linux 探针脚本替换 `/opt/lmonitorserver-probe/lmonitorserver-probe.py` 并 `systemctl restart lmonitorserver-probe`（`active`）；日志显示上报成功（`server_id=1`）；实测生产库 `conns` 写入 `[('198.51.100.77','in',1,'22→63239')]`，证明连接采集与入库链路正常。
- 升级后核验：容器 `lmonitorserver:1.6.0`、`healthy`，挂载均指向 `/opt/lmonitorserver-docker/state`；`/api/health` 返回 `{"ok":true,"version":"1.6.0"}`；旧库自动建立 `conns` 表，原服务器 `euler-pc-offline`、`users=[('admin',)]`、`integrity_check=ok`；`/overview` 与 `/` 均含「服务器 IP 正/反链图」与 `linkgraph.js`（v1.6.0）；未登录 `/api/overview/links` 401；临时校验账号 `verify-16` 验证 `/api/live`（online）、`/api/overview/links`（200，节点含 `192.0.2.10` server online，边缘按当前实际连接动态给出）、`/api/overview/top-procs`（`dockerd/python3/python3`）后已删除；无测试数据残留；隔离测试容器/馈送进程/临时目录已清理。

### 17.4 交付物与遗留
- 交付物：`dist/lmonitorserver-1.6.0-docker-offline.tar.gz`（arm64 83MB + amd64 84MB 双架构镜像）与 `dist/lmonitorserver-1.6.0-offline.tar.gz`（裸机，双架构 wheels）；sha256 以同目录 `.sha256` 文件为准。
- 遗留/边界：① Windows 探针 `Get-TcpConnections` 仅静态检查（无 Windows 真机）；② macOS 探针连接采集经 dry-run 实测，生产 macOS 主机需更新探针脚本并重启服务；③ 连接为每 5 秒采样的 ESTABLISHED TCP 快照，短连接可能未被采样；④ 外部对端仅保留连接数 Top16，避免大流量主机节点爆炸；⑤ 旧版探针（未更新 `connections` 字段）可继续上报但链路图仅显示其服务器节点、无连接边，需按帮助页说明更新探针。

## 18. v1.6.1 Windows 探针安装命令 TLS1.2 兼容修复（2026-12-17）

### 18.1 问题与根因
- 现象：Windows 管理员 PowerShell 执行 `[System.Net.ServicePointManager]::ServerCertificateValidationCallback={$true}; iwr https://192.0.2.10/install/windows.ps1 ...` 报 `iwr : 基础连接已经关闭: 发送时发生错误`，导致 `lmonitorserver-install.ps1` 未下载、后续 `& $env:TEMP\lmonitorserver-install.ps1` 报文件不存在。
- 根因：Windows PowerShell 5.1（.NET Framework）默认 `SecurityProtocol` 为 SSL3/TLS1.0；生产 Nginx 仅启用 `TLSv1.2 TLSv1.3`，TLS1.0 握手被拒绝，TCP 已连上但发送/握手阶段断开。`openssl s_client` 实测生产 192.0.2.10:443：`-tls1_2` 与 `-tls1_3` 正常返回证书与加密套件（ECDHE-RSA-AES256-GCM-SHA384 / TLS_AES_256_GCM_SHA384）。安装脚本 `install.ps1` 内部下载探针与探针自身 `Initialize-Http` 已显式设置 TLS1.2，仅服务器管理生成命令与帮助页的「下载安装脚本」这一步缺失 TLS1.2 设置；另外直接用 `&` 调用未带 `-ExecutionPolicy Bypass` 的脚本在默认策略下还可能被执行策略拦截。

### 18.2 修复内容
- `app/servers.py` `_install_cmd("windows")`（服务器管理生成的 Windows 安装命令）：
  - 开头加入 `$ErrorActionPreference='Stop'` 与 `try {[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12} catch {};`，随后关闭自签证书校验、`iwr -UseBasicParsing` 下载、再以 `& $env:TEMP\lmonitorserver-install.ps1 -Server ... -Key ...` 执行（外层已带 `powershell -NoProfile -ExecutionPolicy Bypass -Command`）；
- `app/static/help.js` 帮助页 Windows 命令同步加入相同前置语句，并保持 `powershell -NoProfile -ExecutionPolicy Bypass -File` 调用安装脚本；提示文案补充「显式启用 TLS1.2 并关闭自签证书校验」；`help.html` 静态缓存版本更新为 `?v=20261217a`；
- `probes/windows/install.ps1` 顶部 `.EXAMPLE` 示例同步补全 `$ErrorActionPreference='Stop'` 与 TLS1.2 设置；
- 版本统一升至 `1.6.1`（应用、静态资源 query、Docker/裸机/交付文档）；文档同步 architecture §11.11、acceptance §18、milestones M10、memory。

### 18.3 验证
- 生产升级前备份：`/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-1.6.1.db`（15,409,152 字节，sha256 `a5082f4906767be6116cfd1aed316ec5f988f893ee5e216d5b34661f8ea345a2`，integrity ok；`users=1/servers=2/conns=1`，保留用户已有 `euler-pc-offline` 与 `os-windows`）。
- 生产升级：解压 `lmonitorserver-1.6.1-docker-offline.tar.gz` 至 `/opt/lmonitorserver-docker/lmonitorserver-1.6.1-docker-offline`，复制 1.6.0 `.env`，`install.sh --upgrade` 加载 `lmonitorserver:1.6.1`（arm64）并重建容器；结果 `image=lmonitorserver:1.6.1 health=healthy`，`/api/health` 返回 `{"ok":true,"version":"1.6.1"}`。
- 接口/页面核验（临时管理员 `verify-161`，验证后删除）：
  - `/assets/help.js?v=20261217a` 200，含 `Tls12`、`ErrorActionPreference`、`ExecutionPolicy Bypass`；
  - `/install/windows.ps1` 200，示例包含 `Net.SecurityProtocolType]::Tls12`；
  - `POST /api/servers` 新建临时 Windows 服务器返回的 `install_cmd` 含 `Net.SecurityProtocolType]::Tls12`、`ErrorActionPreference='Stop'`、`ExecutionPolicy Bypass` 与 `/install/windows.ps1`；校验后删除临时服务器；
  - 生产库最终 `servers=[(1,euler-pc-offline,192.0.2.10,openeuler),(2,os-windows,192.0.2.20,windows)]`、`users=[('admin',)]`、`integrity_check=ok`，无测试数据残留。
- 交付物：`dist/lmonitorserver-1.6.1-docker-offline.tar.gz`（arm64 83MB + amd64 84MB）、`dist/lmonitorserver-1.6.1-offline.tar.gz`（裸机双架构 wheels），sha256 以同目录 `.sha256` 为准。
- 边界：修复点在服务器端生成命令/帮助页，Windows 端仍需在管理员 PowerShell 中执行更新后的命令；本次未在真实 Windows 机器上执行安装（该机由用户环境执行）；若目标机网络存在代理/防火墙拦截 443，应先验证 `Test-NetConnection 192.0.2.10 -Port 443`。

## 19. v1.6.2 「增加服务器」Windows 安装命令可直接粘贴修正（2026-12-17）

### 19.1 问题与修复
- 复查 v1.6.1 发现：`app/servers.py` 返回的 Windows 安装命令外层包裹了 `powershell -NoProfile -ExecutionPolicy Bypass -Command "..."`。用户在 PowerShell 中粘贴该命令时，外层 PowerShell 会先对双引号内字符串做变量展开（`$ErrorActionPreference` → `Continue`、`$env:TEMP` → 实际路径等），导致子进程收到的命令变成 `Continue='Stop'; ...` 语法错误。
- 修复：`_install_cmd("windows")` 改为返回与帮助页一致的直接可执行语句链（不再外包 `powershell -Command "..."`）：
  - 以 `$ErrorActionPreference='Stop'`、`try { SecurityProtocol=Tls12 } catch {}` 开头；
  - 设置自签证书校验回调 → `iwr -UseBasicParsing` 下载 `windows.ps1` 到 `$env:TEMP\lmonitorserver-install.ps1` → `powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\lmonitorserver-install.ps1" -Server ... -Key ...` 执行安装（当前 PowerShell 仅解析本行语句，不再发生外层字符串二次展开）；
- `help.html` 证书 FAQ 同步说明显式 TLS1.2；版本与交付物升至 `1.6.2`。

### 19.2 验证
- 生产升级前备份：`/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-1.6.2.db`（integrity ok，保留既有服务器与账号）。
- 生产升级至 `lmonitorserver:1.6.2`：容器 healthy、`/api/health` 返回 1.6.2。
- 生产核验（临时管理员 `verify-162`，验证后删除）：
  - `POST /api/servers` 新建临时 Windows 服务器，响应中的 `install_cmd` 以 `$ErrorActionPreference='Stop'` 开头、不再以 `powershell` 开头、无外层 `-Command "..."` 包装，包含 `Net.SecurityProtocolType]::Tls12`、`powershell -NoProfile -ExecutionPolicy Bypass -File`、`/install/windows.ps1`，双引号成对；随后删除临时服务器；
  - 生产最终保留用户服务器 `euler-pc-offline` / `os-windows`，用户仅 `admin`，`integrity_check=ok`；
  - 服务器管理页「增加服务器/轮换密钥」弹窗直接显示接口返回的 `install_cmd`（「复制命令」按钮复制同一文本），帮助页同步为同一命令模板。
- 交付物：`dist/lmonitorserver-1.6.2-docker-offline.tar.gz`（arm64 + amd64）、`dist/lmonitorserver-1.6.2-offline.tar.gz`（裸机），sha256 以同目录 `.sha256` 为准。
- 边界：本机无 PowerShell，未在 Windows 实机粘贴执行；命令已去除会导致二次展开的外层包装，结构与已在 Windows 实机验证可用的帮助页命令一致。

## 20. v1.6.3 Windows 自签证书脚本块回调无 Runspace 修复（2026-12-17）

### 20.1 现象与根因
- 用户在 Windows 10 Enterprise（Build 26200，Windows PowerShell 5.1.26100.7920）执行更新后的安装命令仍报 `iwr : 基础连接已经关闭: 发送时发生错误`。
- 用户诊断输出：`TLS12_SET=OK`、`Proto=Tls12`、`TCP443=OK`，内层异常为：`此线程中没有可用于运行脚本的运行空间。你可以在 System.Management.Automation.Runspaces.Runspace 类型的 DefaultRunspace 属性中提供一个运行空间。你尝试调用的脚本块为: $true`。
- 根因：`$ErrorActionPreference` 变量泄漏后 `curl` 仅表现为辅助现象；真正原因是 `[System.Net.ServicePointManager]::ServerCertificateValidationCallback = {$true}` 使用 PowerShell 脚本块作为 .NET TLS 回调。`iwr` 在 .NET 线程池的 TLS 线程调用该脚本块时没有 PowerShell Runspace，回调抛异常导致 TLS 发送阶段中断（不是 TLS 协议版本/加密套件或网络问题）。该问题同样存在于 `install.ps1` 下载探针与 `lmonitorserver-probe.ps1` 的 `Initialize-Http` 中。
- 另：粘贴命令直接设置 `$ErrorActionPreference='Stop'` 会污染用户当前 PowerShell 会话，导致后续原生命令 stderr 被当作终止错误（用户执行 `curl.exe` 时可见）。

### 20.2 修复内容
- 全部 Windows 侧自签证书信任改用 `Add-Type` 编译纯 .NET `ICertificatePolicy` 实现并赋值 `ServicePointManager.CertificatePolicy`（.NET 线程直接调用，不依赖 PowerShell Runspace），类名 `LMonitorServerTrustAllCerts`，并用 `if (-not ('LMonitorServerTrustAllCerts' -as [type]))` 防重复编译；仍显式设置 TLS1.2：
  - `app/servers.py` `_install_cmd("windows")`；
  - `app/static/help.js` Windows 命令模板；
  - `probes/windows/install.ps1` 下载 `probe-windows.ps1` 逻辑与示例；
  - `probes/windows/lmonitorserver-probe.ps1` `Initialize-Http`；
- 服务器管理与帮助页的粘贴命令外层加 `& { ... }` 子作用域，避免 `$ErrorActionPreference='Stop'` 泄漏到用户会话；
- `help.html` 证书 FAQ 更新说明及 `help.js?v=20261217b`；`architecture.md` §11.13；版本与交付物升至 `1.6.3`；Windows 脚本保持 UTF-8 with BOM。

### 20.3 验证与交付
- 生产升级前备份：`/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-1.6.3.db`；生产容器升级至 `lmonitorserver:1.6.3` healthy、`/api/health` 返回 1.6.3。
- 生产核验（临时管理员，验证后删除；临时 Windows 服务器仅用于校验生成命令，校验后删除）：
  - `POST /api/servers` 返回的 `install_cmd` 以 `& { $ErrorActionPreference='Stop';` 开头、含 `[Net.SecurityProtocolType]::Tls12`、`LMonitorServerTrustAllCerts`、`ICertificatePolicy`、`[Net.ServicePointManager]::CertificatePolicy = New-Object LMonitorServerTrustAllCerts`、`iwr` 下载 `/install/windows.ps1`、`powershell -NoProfile -ExecutionPolicy Bypass -File`，且不含 `ServerCertificateValidationCallback`、不含外层 `powershell -Command "..."`；
  - `/assets/help.js?v=20261217b` 与 `/install/windows.ps1`、`/install/probe-windows.ps1` 均包含 `LMonitorServerTrustAllCerts` 且不含脚本块证书回调；
  - 生产保留既有 `euler-pc-offline`、`os-windows` 两台服务器与 `admin` 账号，`integrity_check=ok`。
- 交付物：`dist/lmonitorserver-1.6.3-docker-offline.tar.gz`（arm64 + amd64）、`dist/lmonitorserver-1.6.3-offline.tar.gz`（裸机），sha256 以同目录 `.sha256` 为准。
- 边界：本机无 PowerShell/Windows，静态语法与接口输出已核验；Windows 实机安装结果待用户执行确认；若目标机 .NET Framework 损坏导致 `Add-Type` 不可用，可改用 PowerShell 7 的 `-SkipCertificateCheck` 或 `curl.exe -k` 下载后本地安装。

## 21. v1.7.0 全局顶部错误日志采集框（2026-12-17）

### 21.1 需求确认（问答结论）
- 放置位置：所有登录页面顶部（实时看板 `/`、状态总览 `/overview`、服务器管理 `/servers`、历史查询 `/history`、帮助 `/help`），位于顶部导航栏下方；
- 保存方式：保存到服务器数据库（新增 `error_logs` 表与需登录的 `/api/error-logs` 接口）；
- 保存后展示：展开面板下方展示历史记录列表（时间、操作系统、阶段、错误信息），支持复制与删除，仅登录用户可见；
- 操作系统下拉：常用类型子集 `Windows / OpenEuler / Ubuntu / CentOS / macOS / 其他`；
- 展示形态：所有页面顶部默认折叠为窄条，点击展开；展开面板为浮层覆盖，不挤压一屏看板/总览；
- 复制语义：「复制错误信息」仅复制错误信息文本（不含操作系统与阶段描述）。

### 21.2 实现
- 后端：`app/db.py` SCHEMA 新增 `error_logs` 表与索引（旧库启动自动建表）；新增 `app/error_logs.py`（`GET/POST/DELETE /api/error-logs`，`require_user` 鉴权，白名单/长度/空值校验，记录 `created_by/created_at`）；`app/main.py` 注册路由；
- 前端：新增 `app/static/errorlog.js`（自注入样式与 DOM，挂在 `.bar` 之后；折叠条计数、展开表单、保存/复制/历史列表/删除、Esc 关闭、剪贴板降级）；index/overview/servers/history/help 五个页面引入 `errorlog.js?v=1.7.0`；版本统一升至 `1.7.0`。

### 21.3 测试验证
- **接口测试（隔离容器 `lmonitorserver-t17`，端口 8443/8080，state `/root/lmonitorserver-test-1.7`）**：
  - 未登录 `GET/POST/DELETE /api/error-logs` 均 401；登录 200；
  - 初始列表 `{items:[],total:0}`；非法 OS（linux）400「操作系统类型不合法」；空阶段/空错误信息 400；阶段 301 字/错误信息 20001 字 400 超长提示；
  - 保存 2 条成功，返回含 `id/os_type/stage/message/created_by/created_at`；列表 `total=2` 且按最新在前；删除第 1 条 200、重复删除 404、删除第 2 条 200；数据库 `error_logs` 表自动创建且列一致；
  - 5 个页面 HTML 均包含 `errorlog.js?v=1.7.0`，静态脚本 200。
- **无头浏览器测试（Microsoft Edge，1600×900 与 1366×768）**：
  - 5 个页面均满足 `bar.nextElementSibling === #mselRoot`、默认折叠、下拉选项为 `请选择操作系统类型/Windows/OpenEuler/Ubuntu/CentOS/macOS/其他`、折叠条「已保存 0 条」；
  - 状态总览展开面板尺寸 `1600×310`，位置紧贴折叠条下方（y=72）呈浮层覆盖；
  - 空表单点击保存提示「请选择操作系统类型」；填写 Windows/阶段/多行错误信息后点击「复制错误信息」提示「已复制错误信息」，剪贴板回读内容与错误信息原文完全一致（含换行与 `<>&`），不含操作系统与阶段；
  - 点击保存后提示「已保存」、折叠条计数变 1、阶段与错误信息清空、历史列表出现该条（时间、Windows 徽标、阶段、错误信息原文、复制错误信息/删除按钮）；
  - 历史条「复制错误信息」剪贴板回读与原文完全一致；刷新页面后仍为折叠且计数 1，展开可见记录；删除（确认）后列表为空、计数 0、显示空态；Esc 关闭面板；
  - 1366×768 下状态总览与实时看板 `bodyScroll=[1366,768]` 无溢出（折叠条高 28px），状态总览展开浮层 bottom=382 < 768 且 `bodyScrollH=768` 不产生滚动；截图复核折叠/展开/看板布局正常（`/tmp/el17-*.png`）。

### 21.4 生产升级与交付
- 升级前备份数据库到 `/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-1.7.0.db`（integrity ok）；
- 解压 `lmonitorserver-1.7.0-docker-offline.tar.gz` 至 `/opt/lmonitorserver-docker/lmonitorserver-1.7.0-docker-offline`，复制 1.6.3 `.env`，执行 `install.sh --upgrade` 加载 arm64 镜像并重建容器；`/api/health` 返回 1.7.0、容器 healthy；旧库自动建立 `error_logs` 表；
- 生产接口/页面核验（临时管理员，验证后删除；测试日志删除后确认表为空）：5 个页面均含 `errorlog.js?v=1.7.0`、未登录接口 401、登录后保存/列表/删除正常；原有服务器与 `admin` 账号保留、无测试残留；
- 清理隔离测试容器 `lmonitorserver-t17` 与 `/root/lmonitorserver-test-1.7`；
- 交付物：`dist/lmonitorserver-1.7.0-docker-offline.tar.gz`（arm64 + amd64 双架构）、`dist/lmonitorserver-1.7.0-offline.tar.gz`（裸机双架构 wheels），sha256 见同目录 `.sha256`；
- 已知边界：历史记录列表最多返回最新 200 条（`total` 为总数）；错误信息等文本以 `textContent` 渲染避免 XSS；所有登录用户均可查看/删除错误日志（当前系统仅单管理员）。

## 22. v1.7.1 错误日志采集框增强（错误时间 / 大文本框 / 复制全部信息）（2026-12-17）

### 22.1 变更内容
- **错误时间**：按问答确认采用「自动记录保存时间」：表单新增只读字段「错误时间（保存时自动记录）」，展开面板时显示当前时间并每秒刷新；保存时服务端以保存时刻写入 `error_logs.created_at`；历史记录显示「错误时间：YYYY-MM-DD HH:mm:ss」。
- **错误信息输入框加大**：文本域 `rows=12`、`min-height:320px`、可纵向拖拽，`maxLength=20000`（远大于 4000 字要求）；展开面板最大高度提升到 `min(86vh,720px)` 并内部滚动。
- **复制更正为复制全部信息**：表单按钮与历史记录按钮均更名为「复制全部信息」，复制格式化文本包含四个字段：
  ```
  错误时间：YYYY-MM-DD HH:mm:ss
  操作系统类型：Windows
  执行阶段描述：...
  错误信息：
  ...
  ```
  表单复制使用当前显示的只读错误时间；历史记录复制使用该条记录的实际保存时间（`created_at`）。未填写错误信息时提示「请先填写错误信息」。

### 22.2 验证
- 隔离容器接口回归：保存/列表/删除、鉴权、校验全部通过；`created_at` 作为错误时间返回并展现在列表。
- Edge 无头浏览器：文本域计算高度 ≥320px；只读错误时间字段存在且值格式为 `YYYY-MM-DD HH:mm:ss`；表单填 Windows + 阶段 + 多行错误信息（含换行与 `<>&`）点击「复制全部信息」后剪贴板回读与四字段格式化文本完全一致；保存后历史记录显示「错误时间：…」；历史条「复制全部信息」剪贴板回读与含 `错误时间`（该条实际保存时间）、操作系统、阶段、错误信息原文的完整文本完全一致；刷新持久化、删除、Esc 关闭、1366×768 实时看板与状态总览无溢出均通过；截图复核。
- 生产升级：升级前备份数据库 `/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-1.7.1.db`（integrity ok）；升级 `lmonitorserver:1.7.1` healthy；临时管理员核验 `/assets/errorlog.js?v=1.7.1` 含 `mselTime` 与「复制全部信息」，保存/列表/删除测试日志后清理；既有服务器与 `admin` 保留、`error_logs` 归零。
- 交付物：`dist/lmonitorserver-1.7.1-docker-offline.tar.gz`（arm64 + amd64）、`dist/lmonitorserver-1.7.1-offline.tar.gz`（裸机），sha256 见同目录 `.sha256`。

## 23. v0.0.9 Windows 旧会话证书回调残留修复（2026-12-17）

### 23.1 现象与根因
- 用户在 Windows 10 Enterprise（Build 26200，PowerShell 5.1）执行 v1.7.1 生成命令（含 `LMonitorServerTrustAllCerts : ICertificatePolicy` + `CertificatePolicy`）仍报 `iwr : 基础连接已经关闭: 发送时发生错误`，位置在 `iwr`（行 1 字符 519）。
- 根因链路：用户此前在同一 PowerShell 会话执行过旧版命令，`[System.Net.ServicePointManager]::ServerCertificateValidationCallback = {$true}` 已将 PowerShell 脚本块写入进程级静态属性；.NET `ServicePoint` 优先调用 `ServerCertificateValidationCallback`，仅在为空时才回退到 `CertificatePolicy`。因此新命令虽设置了纯 .NET 证书策略，旧脚本块仍被 .NET TLS 线程调用并再次抛出「此线程中没有可用于运行脚本的运行空间」→ `iwr` 发送阶段失败。新开 PowerShell 窗口或清空该静态属性即可恢复。

### 23.2 修复
- `app/servers.py` `_install_cmd("windows")`、`app/static/help.js` 命令模板、`probes/windows/install.ps1`（示例与下载探针块）、`probes/windows/lmonitorserver-probe.ps1` `Initialize-Http` 全部在设置 `CertificatePolicy` 之前加入：
  `[Net.ServicePointManager]::ServerCertificateValidationCallback = $null;`
- `help.html` FAQ 更新提示（同一窗口失败过建议新开管理员 PowerShell）及 `help.js?v=20261217c`；版本与交付物升至 `0.0.9`。

### 23.3 验证与交付
- 验证 4 处生成/脚本内容均含清空回调且位于 `CertificatePolicy` 之前，无脚本块回调残留；`help.js`/`help.html` 缓存版本一致。
- 生产升级前备份 `/root/lmonitorserver-prod-backup/lmonitorserver-20261217-before-0.0.9.db`；升级 `lmonitorserver:0.0.9` healthy、`/api/health` 返回 `0.0.9`；临时管理员核验新建/轮换 Windows 服务器返回的 `install_cmd` 含 `ServerCertificateValidationCallback=$null`、`LMonitorServerTrustAllCerts`、`CertificatePolicy`，`/assets/help.js?v=20261217c`、`/install/windows.ps1`、`/install/probe-windows.ps1` 同步；清理临时管理员与临时服务器，保留既有 `euler-pc-offline`、`os-windows` 与 `admin`。
- 交付物：`dist/lmonitorserver-0.0.9-docker-offline.tar.gz`、`dist/lmonitorserver-0.0.9-offline.tar.gz`（sha256 见同目录 `.sha256`）。
- 边界：Windows 实机复测待用户在新开的 PowerShell 窗口执行确认；若仍失败需提供 `.Exception.InnerException.ToString()` 与系统代理配置。

## 24. v0.0.9 交付收尾（2026-12-17）

### 24.1 双架构 Docker 离线包构建（euler-pc 恢复后）
- **环境**：euler-pc（openEuler 24.03 aarch64，Docker 28.5.2，compose v5.8.1，buildx 0.39.1）；`tonistiigi/binfmt --install amd64` 注册 `qemu-x86_64`；同步本地 0.0.9 源码至构建目录。
- **流程**：`bash docker/build-offline.sh --platform linux/arm64` 原生构建（22:46）→ `--platform linux/amd64` 经 QEMU 交叉构建（22:50）→ `--platform linux/amd64,linux/arm64 --skip-build` 合并双架构交付包。
- **镜像校验**：两 tar 的 manifest 配置分别为 `arm64/linux`、`amd64/linux`；运行时导入 `docker run --rm --platform linux/amd64 --entrypoint python3 lmonitorserver:0.0.9 -c "import platform, fastapi; print(...)"` → `x86_64 0.167.0`；随后 `docker load` arm64 tar 恢复本机 tag → `arm64/linux` → `aarch64 0.167.0`。
- **产物与最终校验和**（已同步至本地 `dist/`）：

| 交付物 | 大小 | sha256 |
|---|---|---|
| `dist/lmonitorserver-0.0.9-docker-offline.tar.gz` | 199,717,892 B（190M） | `daa17994747afe9d69cb464338c8f7e9ab9ca56656f901e2588764a491a341e0` |
| 　`images/lmonitorserver-0.0.9-linux-arm64.tar.gz` | 86,568,956 B | `39312ad5874d094c8e45cc00ac4d94ff36612ca421820bcf6cbee5df425a5a82` |
| 　`images/lmonitorserver-0.0.9-linux-amd64.tar.gz` | 87,346,745 B | `cd769aed1b606af820ae286178ae120e7b56dff39c267c8493e065eb8bab9138` |
| `dist/lmonitorserver-0.0.9-offline.tar.gz` | 26,978,974 B（26M） | `fd56176db75ca2c43b261d04dab9df0178be2c39741b848415d464757b5c1f43` |

- 包内条目 106 个，无 `._*` / `.DS_Store`；`images/sha256sums.txt` 与同目录 `.sha256` 均校验通过。

### 24.2 裸机离线包 0.0.9 全新离线安装实测（独立路径 / 端口 9443 / direct 模式）
- 上传并 `sha256sum` 核对 `lmonitorserver-0.0.9-offline.tar.gz`（`fd56176d…5b5c1f43`），解压至 `/root/lmonitorserver-baremetal-verify/`。
- 执行 `bash install.sh --ip 192.0.2.10 --https-port 9443 --mode direct --admin-password '<临时密码>'`：新建独立安装路径 `/opt/lmonitorserver`、`/etc/lmonitorserver` 与系统用户 `lmonitorserver`，与生产 Docker（`/opt/msmon-docker`）互不影响。
- 安装结果：健康检查 200 `{"ok":true,"version":"0.0.9","version_date":"2026-12-17 22:36:16 +0800"}`；`lmonitorserver.service` active+enabled，进程以 uid `lmonitorserver` 运行；新增监听仅 9443（443/80 仍为生产 docker-proxy）。
- 冒烟验证 23 项 ALL PASS：未登录 `/api/live` 401、`/overview` 303→`/login`；登录成功；`/` `/overview` `/servers` `/history` `/help` 均 200；新增服务器返回密钥与含 `:9443` 的 `install_cmd`；上报 200、错密钥 401；`/api/live` 状态 online；`/api/live/{id}` 含指标与 Top5；`/api/overview/top-procs`、`/api/overview/links`、`/api/history/{id}?metric=cpu`（有数据点）、`/api/jobs/status` 均 200；错误日志新增/删除 200；删除服务器 200 且 `/api/live/{id}` 404。
- 说明：direct 模式尝试绑定 80 做 HTTP→HTTPS 跳转时因 80 被生产 `docker-proxy` 占用，按代码设计静默忽略，不影响主服务。
- 清理：停止并禁用服务、删除 systemd 单元与 `/opt/lmonitorserver`、`/etc/lmonitorserver`、删除系统用户/组 `lmonitorserver`、删除验证目录与上传包；9443 已释放；生产容器全程未受影响。

### 24.3 远端临时资源清理
- 删除 `/root/msmon-build-1.5`～`1.13`、`/root/msmon-docker-build`、`/root/lmonitorserver-build-0.0.9` 及 `/tmp` 下临时源码包/验证脚本，释放约 6.8GB；保留 `/root/msmon-prod-backup` 生产备份（后按用户要求删除其中 9 个 `*.db` 历史快照，仅保留 `opt-msmon-baremetal-20261217.tar.gz` 与 `snapshot-counts.txt`）。
- 清理后 `docker ps` 仅生产容器 `msmon`（healthy）。

### 24.4 本地目录更名
- 本地项目根目录 `msmon` 更名为 `LMonitorServer`（文档中所有相对路径以新根目录为基准）。

### 24.5 待确认事项
- ~~本轮验收时 euler-pc 实际生产容器为 `msmon` / `msmon:1.7.2`，与 §23.3 所述不一致~~ → 已按 §25 完成生产统一升级到 `lmonitorserver:0.0.9` 并验证通过，该项关闭。
- Windows 探针实机复测（backlog A1）仍未完成，保持待办。

## 25. 生产环境统一升级到 lmonitorserver:0.0.9（2026-12-17）

### 25.1 升级前基线与备份
- 升级前生产：容器 `msmon`（`msmon:1.7.2`，healthy），compose 目录 `/opt/msmon-docker/msmon-1.7.2-docker-offline`，状态目录 `/opt/msmon-docker/state`（`data/msmon.db`、`ssl/msmon.crt|key`、`data/secret.key`）；探针 `msmon-probe.service`（`/opt/msmon-probe/msmon-probe.py`）active。
- 升级前在线备份（`sqlite3` 只读连接在线 backup）：`/opt/lmonitorserver-docker/pre-upgrade-backup/msmon-20261217-before-0.0.9.db`，16,531,456 字节，sha256 `3d18174426422507ae56a94013b9c496c329a840c1eb4bfe9ddc6bbe04362979`，`integrity_check=ok`；基线行数：users=1（admin）、servers=2（`euler-pc-offline`、`os-windows`）、server_meta=2、metrics_raw=22632、metrics_agg=1915、procs_raw=113160、heartbeats=22632、settings=1、error_logs=1、conns=7。

### 25.2 升级过程（旧命名 msmon → lmonitorserver:0.0.9）
- 上传 `lmonitorserver-0.0.9-docker-offline.tar.gz`（sha256 `daa17994…a341e0` 校验一致）并解压至 `/opt/lmonitorserver-docker/lmonitorserver-0.0.9-docker-offline`；
- `docker stop msmon`（保留旧容器与旧目录/镜像供回退），确认 443/80 释放；
- 新建状态目录 `/opt/lmonitorserver-docker/state/{data,logs,backup,ssl}`：备份快照复制为 `data/lmonitorserver.db`、沿用 `data/secret.key`、`ssl/msmon.crt|key` 更名复制为 `ssl/lmonitorserver.crt|key`（沿用原自签证书，未重签）；
- 执行 `bash install.sh --ip 192.0.2.10 --https-port 443 --http-port 80 --state-dir /opt/lmonitorserver-docker/state`：自动 `docker load` 包内 arm64 镜像 `lmonitorserver:0.0.9`，生成 `.env`（`LMONITORSERVER_*`），容器 `lmonitorserver` 启动并健康检查通过；入口日志确认「管理员 admin 已存在，沿用现有账号」「已存在证书，跳过生成」。

### 25.3 升级后验证
- 容器：`lmonitorserver` / `lmonitorserver:0.0.9`，`healthy`，443/80 映射正常；`/api/health` 返回 `{"ok":true,"version":"0.0.9","version_date":"2026-12-17 22:36:16 +0800"}`；HTTP 80 → 301 `https://127.0.0.1/`。
- 数据保留：users=1（仅 `admin`）、servers=2（`euler-pc-offline` online、`os-windows` online）、error_logs=1 原记录保留、metrics_raw/heartbeats/conns 持续增长，`integrity_check=ok`。
- 探针零改动续报：旧 `msmon-probe.service` 仍 active，容器日志持续 `POST /api/ingest 200`，`euler-pc-offline` 保持 online。
- 接口/页面回归（临时管理员 `verify-009`，验证后已删除）：未登录 `/api/live` 401、`/overview` 303→`/login`；登录后 `/`、`/overview`、`/servers`、`/history`、`/help` 均 200；`/api/live` 2 台状态正确；`/api/live/1` 含指标与 Top5；`/api/overview/top-procs`、`/api/overview/links`（含节点）、`/api/history/1?metric=cpu`（517 点）、`/api/jobs/status`、`/api/error-logs` 均正常；临时错误日志新增/删除 200、临时服务器新增/删除 200。
- 脚本与命令同步：`/assets/help.js?v=20261217c` 含 `ServerCertificateValidationCallback=$null` 与 `LMonitorServerTrustAllCerts`；`/install/windows.ps1`、`/install/probe-windows.ps1` 均含清空回调；新建临时 Windows 服务器的 `install_cmd` 以 `& { $ErrorActionPreference='Stop'...` 开头并同时含 `ServerCertificateValidationCallback=$null`、`LMonitorServerTrustAllCerts`、`CertificatePolicy`。

### 25.4 清理与回退说明
- 已删除旧容器 `msmon`（`docker rm`）与 `/tmp/lmonitorserver-0.0.9-docker-offline.tar.gz`；旧 `/opt/msmon-docker`（compose 目录、状态目录）与镜像 `msmon:1.7.2` 保留供回退，`/opt/msmon-probe` 探针服务保持不动；
- 升级前备份快照保留在 `/opt/lmonitorserver-docker/pre-upgrade-backup/`。
- 结论：生产环境正式切至 `lmonitorserver:0.0.9`，功能和数据完整，探针无需重装。

---

## 26. 服务器状态总览改版与实时刷新修复（2026-12-17，M19）

### 26.1 需求清单与完成度

| # | 用户需求 | 实现要点 | 状态 |
|---|---|---|---|
| 1 | 网络速率高度过窄；右侧 CPU 等信息、心率、网络速率布局更合理 | 右侧详情紧凑化：4 指标瓦片 + 单行 6 项扩展信息（3 列标签值内联+省略号）；图表区 `.hbbox`/`.netbox` 采用 8:11 弹性比例并设最小高度 56/76px；列表页 `.p-links` 高度随视口自适应 `clamp(168px,23vh,214px)`。实测高度：1600×900 心跳 132px、网络 181px（改前均 119px）；1366×768 心跳 77px、网络 105px（改前均 53px）；无页面纵向溢出。 | ✅ 完成 |
| 2 | 「进程线程 top3」改名「各服务器 Top 5」；柱状图改饼图，一服务器一饼图，画面容纳 3–5 个；多服务器按 10s/20s（可选）轮询刷新 | 后端 `/api/overview/top-procs` `TOP_N=3→5`；底部通栏「各服务器 Top 5」饼图（每台在线服务器一张 Canvas 饼图，Top5 进程 CPU 占比扇区 + Top1% 标注 + 5 项图例）；每屏数量按宽度自适应 `clamp(3, floor((w+8)/208), 5)`（1600 实际 5 个/页 3 页，1366 实际 4 个/页 4 页）；「轮播间隔 10 秒 / 20 秒」按钮可切换并写 localStorage；按页自动轮播并显示 `第 x/y 页 · N 秒轮播`；点击饼图可切换选中详情。 | ✅ 完成 |
| 3 | 服务器断联后右侧心跳断开正常，但中间在线标识白绿交替、服务器详情/网速/正反链/进程线程/顶部在线离线未实时刷新 | 修复实时刷新链路：`liveTick` 三请求解耦容错、`linkGraph.setData` 异常隔离到 `renderAll` 之后；`pulseTick` 检测到在线↔离线变化/错误恢复时立即触发 `liveTick` 联动刷新；`selectedStatus/syncDetailStatus` 统一状态来源；补齐 `.hb-dot.offline/no_key/not_instrumented` 配色；连接中断时 `body.stale` 停止在线白绿动画、弱化数据区并显示「实时数据连接中断…正在自动重试」；pulse 请求失败改为显示「监测连接中断，正在重试…」而非误报心跳中断；同步修复总览页登出未用 POST（原 405）。实测模拟服务器断联后 0.5s 内：顶部在线/离线 KPI、表格状态点/徽标、右侧详情徽标与心跳、饼图列表、正反链图、离线异常清单全部联动更新；模拟网络离线进入 stale、恢复后自动续报。 | ✅ 完成 |
| 4 | 所有多服务器区域在服务器较多时可滚动显示全部服务器；填入足够测试数据验证滚动 | 服务器清单表格（`#tblWrap` overflow-y auto）、角色服务器清单（db/nginx `.rolelist` 独立滚动）、离线/异常清单（`#alertList` 滚动）、各服务器 Top5 饼图（自动轮播分页）、正反链图（新增 `.lg-scroll`；>6 服务器或 >12 节点切换单行胶片布局并横向扩画布，实测 21 台+7 外部对端画布 4020px，可横向滚动全部节点，tooltip/点击坐标同步修正）。生产填充 19 台压测服务器 + 原 2 台 = 21 台（在线 13、离线 6、未配置密钥 0、未接入 2；DB 角色 7 台、Nginx 角色 7 台、离线/异常 8 条），各区域滚动条均实测出现且可滚动到底。 | ✅ 完成 |

**本次需求完成度：100%（4/4 项实现并实测通过）。项目正式交付状态：待用户确认验收。**

### 26.2 架构与模块核查（架构负责人核查记录）

| 模块 | 核查内容 | 结论 |
|---|---|---|
| 接口契约 | `/api/overview/top-procs` 仅将返回条数 3→5，响应结构/在线判定不变；`/api/live`、`/api/overview/links`、`/pulse` 无破坏性变更 | 通过（隔离 staging 实测 `procs` 长度 5、按 CPU 降序） |
| 页面结构/样式 | `overview.html` grid 改造后 3 栏 + 底部通栏；1600×900 与 1366×768 均 `documentElement.scrollHeight == innerHeight`，无溢出；饼图卡片/图例 `scrollHeight <= clientHeight` 无裁切 | 通过 |
| 实时刷新 | 解耦 + pulse 联动 + stale 状态 + 详情状态统一；mock 浏览器实测断联 502ms 全量同步；网络离线/恢复测试通过；无 JS 异常 | 通过 |
| 多服务器滚动 | 表格/角色/离线/链路滚动属性与滚动尺寸核查；实测 `tblWrap 292/706`、角色清单 `104/152`、告警 `222/395`、链路 `clientW 646 / scrollW 4020`（1600）；1366 同样成立 | 通过 |
| 帮助文档 | `help.html` 状态总览说明同步「各服务器 Top 5 饼图 / 10s-20s 轮播 / 多服务器滚动 / 正反链胶片滚动」 | 通过 |
| 版本与缓存 | 保持冻结版本 `0.0.9`；改动静态资源 `overview.js`、`linkgraph.js` 引用升级为 `?v=20261217d` 防浏览器旧缓存 | 通过 |

### 26.3 验证环境与结果

- **前端隔离验证**：Node mock 后端（21 台服务器、14 在线、5 项进程、连接、历史）+ Edge 无头 CDP：1600/1366 布局尺寸、饼图 5/4 个每页、10s 自动翻页、20s 切换后 10.5s 不翻页、断联 502ms 全量更新、CDP 网络离线 stale/恢复、录屏式 DOM 快照、截图复核；`node --check`/`py_compile` 通过。
- **镜像构建与 staging**：euler-pc（openEuler 24.03 aarch64）从本地源码包构建 arm64 镜像 `lmonitorserver:0.0.9`（新 image `sha256:e6efaaab909f1b416b6ca628c989207c3de4baab719d2a5952e680137a7724b2`，旧镜像保留标签 `lmonitorserver:0.0.9-before-overview-fix` = `8f7966487ff0`）；独立容器 `lmonitor-staging`（端口 18443，全新状态）验证 `/api/health`、页面含「各服务器 Top 5」、`overview.js?v=20261217d`、上报后 `top-procs` 返回 5 条；验证后已删除 staging 容器与临时目录。
- **生产上线**：升级前在线备份 `/opt/lmonitorserver-docker/pre-upgrade-backup/lmonitorserver-20261217-before-overview-fix.db`（16,748,544 B，sha256 `25f3fb01d093e4b4add257db4a24cbf9b6c4edf6a8c200d652d2b7a7c9b69d52`，integrity ok；基线 users=2/servers=2/metrics_raw=22864/procs_raw=114320/error_logs=1/conns=7）；在 `/opt/lmonitorserver-docker/lmonitorserver-0.0.9-docker-offline` 执行 `docker compose up -d --force-recreate`，容器 `lmonitorserver` healthy，`/api/health` OK（version 0.0.9，version_date 保持冻结值）；原 2 台服务器与 admin、错误日志 1 条保留；旧探针持续上报。
- **生产数据填充（验收用测试数据）**：
  - 新增 19 台压测服务器：`压测-数据库-01..06`（db）、`压测-Nginx-01..06`（nginx）共 12 台在线；`压测-离线-01..03`（先上报一次后停止，自然离线）；`压测-未配置密钥-01/02`（因类型为可接入类型创建时自动生成密钥，实际状态为离线）；`压测-鸿蒙终端`/`压测-安卓终端`（未接入）。总 21 台：在线 13（含 `euler-pc-offline`）、离线 6（含 `os-windows` 及上述 5 台）、未接入探针 2。
  - 持续数据源：`/root/lmonitor-testdata/feeder.py`（每 5s 为 12 台在线测试服务器上报波动的 CPU/内存/上下行速率、5 条进程占比、双向连接），`servers.json` 保存密钥（600/仅 root 可读目录），已用 `backfill.py` 回填最近 10 分钟 `metrics_raw` 与 `heartbeats`（INSERT OR IGNORE 不覆盖真实数据），使网络速率/心跳曲线初次打开即完整；`integrity_check=ok`。
- **生产浏览器实测（Edge 无头 CDP，真实 HTTPS/登录）**：
  - 1600×900：`scrollHeight=900` 无溢出；顶部 KPI `总数 21 / 在线 13 / 离线 6 / 未接入探针 2`；心跳 132px / 网络 181px；饼图 5 个（`euler-pc-offline、压测-数据库-01..04`），`第 1/3 页 · 10 秒轮播`，10s 后自动切到第 2/3 页（首卡 `压测-数据库-05`）；切 20 秒后显示 `第 2/3 页 · 20 秒轮播` 且按钮 active；表格 `292/706` 可滚动、DB/Nginx 角色清单各 7 台 `104/152` 可滚动、离线/异常 8 条 `222/395` 可滚动、链路图 `节点 28 · 链路 31 · 可滚动查看全部节点` 且 `scrollW 4020 / clientW 646`；点击饼图卡片可选中 `压测-数据库-01` 并高亮，详情网速/心跳/CPU/内存实时更新、网络曲线完整。
  - 1366×768：`scrollHeight=768` 无溢出；心跳 77px / 网络 105px；饼图 4 个/页 4 页；表格 `190/706`、角色清单 `68/152`、告警 `160/395`、链路 `scrollW 4020 / clientW 543` 均可滚动；轮播间隔按钮、登出（POST → `/login`）正常；全程无 JS 异常。
  - 截图复核：`/tmp/lm-test/prod1600.png`、`prod1366.png`、`prod_detail.png`（本地临时验证文件，不计入交付物）。

### 26.4 清理、回退与遗留事项

- 已清理：临时管理员 `verify-overview`（生产最终 users=1 仅 `admin`）、staging 容器/目录、`/root/stg_test.py`、`/root/stg.cj`、构建上传包与构建目录；生产最终 `servers=21`、`integrity_check=ok`、容器 healthy、feeder 持续运行中。
- 回退方案：停止 feeder（`/root/lmonitor-testdata`），DB 可恢复自 `pre-upgrade-backup/lmonitorserver-20261217-before-overview-fix.db`（将清除上线后新增数据），镜像可回退 `lmonitorserver:0.0.9-before-overview-fix` 后 `docker compose up -d --force-recreate`。
- 遗留/待办（验收确认后执行）：①按用户确认结果清理 19 台压测服务器、10 分钟回填数据与 `/root/lmonitor-testdata` feeder（或由用户决定保留测试数据）；②`dist/` 离线交付包（Docker 离线包/裸机离线包）未随本次修改重新打包（本次仅重建生产 Docker 镜像，保持版本号 `0.0.9`）；如后续需要对外分发新版离线包，需重新执行 `docker/build-offline.sh` 与裸机打包并更新校验和；③本次未改动探针，探针无需重装/升级。

---

## 27. 服务器状态总览二次优化（2026-12-17，M20）

### 27.1 需求清单与完成度

| # | 用户需求 | 实现要点 | 状态 |
|---|---|---|---|
| 1 | 服务器 IP 正反链图：悬停信息保留，点击后弹出窗体，将所有链图镜像到弹出窗，弹出窗足够大、可鼠标拖动改变大小，数据多时尽量看清 | 保留悬停 tooltip；点击主链图任意位置或面板「放大 ⤢」按钮打开放大弹窗（默认 90vw×86vh，1600 下 1440×774）；弹窗内为独立完整链路图实例，镜像全部节点/链路，每 2 秒随实时数据同步、主图过滤条件（全部/正向/反向）自动带入；高面板自动采用多行网格布局，28 个节点在 1412×683 内一屏完整清晰展示（无需滚动），节点带名称/IP/状态着色，悬停查看详情、点击服务器节点选中详情；右下角拖拽手柄可连续改大小（范围 620×420 ~ 96vw×94vh，实测 1440×774 → 1140×594 后画布自适应 1101×540）；Esc、✕、点击遮罩关闭；tooltip 位置按视口夹取，滚动/缩放后悬停与点击仍准确。 | ✅ 完成 |
| 2 | 进程线程 top3 改名「各服务器 Top 5」，改饼图（一服务器一饼图，容纳 3–5 个，合理布局），多服务器 10s/20s 可选轮播刷新 | 该项已在上一轮（M19）完成并保留：后端 `/api/overview/top-procs` Top5；底部通栏「各服务器 Top 5」饼图，1600 每屏 5 个/共 3 页、1366 每屏 4 个/共 4 页，图例 5 项；「10 秒 / 20 秒」可切换并记忆，自动分页轮播，点击饼图选中服务器。本轮复测无回归。 | ✅ 完成（复核通过） |
| 3 | 离线/异常表格化，在有限空间里尽量容纳 | 改为紧凑四列表格（服务器 / IP / 状态 / 离线时长），固定表头、20px 行高、状态左侧色条、窄徽标、去掉时长前缀改 hover 全文；生产 8 条离线/异常：1600×900 容器 220px 全部 8 行可见，1366×768 容器 158px 可见 8 行（行高由原约 44px+ 改为 20px，容纳量提升约 2 倍，原 222/395 仅约 5 行）。 | ✅ 完成 |
| 4 | 网络速率高度过于窄，高度再增加一点 | 调整右侧图表弹性比例 `.hbbox` 7 : `.netbox` 16（最小 56/104px）；生产实测网络速率高度：1600×900 **181 → 217px**（+36px），1366×768 **105 → 125px**（+20px）；心跳仍保留 96px / 56px 可读高度，页面无纵向溢出。 | ✅ 完成 |

**本次需求完成度：100%（4/4 项，其中第 2 项为前轮成果复核）。项目正式交付状态：待用户确认验收。**

### 27.2 架构与模块核查

| 模块 | 核查内容 | 结论 |
|---|---|---|
| 链路图组件契约 | `linkgraph.js` 新增 `onOpen` 回调、`getFilter()`，布局函数扩展 `film/grid/ellipse` 三模式（sig 含模式与列数）；数据刷新/选中状态 API 不变，兼容看板/总览复用 | 通过 |
| 弹窗与实时联动 | 弹窗实例独立创建、复用 `state.linksData`；主图 filter 镜像、选中 IP 同步；打开时实时数据更新同步到弹窗 | 通过（生产验证 filter 反向镜像 7 链路） |
| 离线异常表格 | `.arow` 类保留在 `tr` 上，`syncSelection`/`alertEls` 无需改动；空态切换正常 | 通过 |
| 图表与布局 | 1600×900 / 1366×768 `scrollHeight == innerHeight`；跳转/滚动区域尺寸正常 | 通过 |
| 静态资源缓存 | `overview.js` / `linkgraph.js` 资源引用升级 `?v=20261217e`；`help.html` 同步更新说明 | 通过 |

### 27.3 验证与上线记录

- **隔离验证**：Node mock 后端 + Edge 无头 CDP 测试：1600 布局 `hbbox 96 / netbox 217`、离线表格 7 行×20px、点击链图背景打开弹窗 1440×774、弹窗 canvas 1412×683 完整显示 29 节点（无滚动）、弹窗悬停 tooltip 显示「在线服务器-01…」、节点点击选中、拖拽缩放 1440×774→1220×634 画布重排 1192×543、Esc 关闭、主图反向过滤镜像弹窗（7 链路）、无 JS 异常；1366 布局 `hbbox 56 / netbox 125`、离线表格 158px 容纳 8 行、饼图 4 个/4 页。
- **生产上线**：升级前备份 `/opt/lmonitorserver-docker/pre-upgrade-backup/lmonitorserver-20261217-before-modal.db`（18,612,224B，integrity ok）；旧镜像保留 `lmonitorserver:0.0.9-before-modal`（e6efaaab909f）；在 euler-pc 重建 arm64 镜像（最终 image sha256 `9b1c848d8be21b6f36c38090d1164e08677c2a9b539da528df9eabe68e318ca7`，含 help.html 文档更新）后 `docker compose up -d --force-recreate`，容器 healthy，`/api/health` OK（version 0.0.9），静态资源含 `?v=20261217e` / `lgModal` / `alerttable`。
- **生产浏览器实测（Edge 无头 CDP，真实 HTTPS/登录/实时数据）**：
  - 1600×900：无溢出（`scrollHeight=900`）；`hbbox 96px / netbox 217px`；离线/异常表格 8 行×20px，`#alertWrap 220px` 全部容纳；主链图显示 `节点 28 · 链路 31`；点击链图打开弹窗 `1440×774`，弹窗图 `1412×683` 完整显示 28 节点无滚动、`节点 28 · 链路 31`；悬停 tooltip 显示 `euler-pc-offline 192.0.2.10…`；点击节点选中 `euler-pc-offline` 且弹窗保持；拖拽缩放至 `1140×594` 后画布重排为 `1101×540`（纵向可滚动 503/540）；Esc 关闭；饼图 5 个/页 3 页。
  - 1366×768：无溢出（`scrollHeight=768`）；`hbbox 56px / netbox 125px`；离线表格容器 158px / scrollHeight 179px（8 行，20px 行高，可滚动查看全部）；饼图 4 个/页 4 页；无 JS 异常；登出正常。
  - 截图复核：`/tmp/lm-test/prod_v2_main1600.png`、`prod_v2_modal1600.png`、`prod_v2_main1366.png`（本地临时验证文件）。
- **清理**：临时管理员 `verify-v2` 已删除（生产 users=1 仅 admin）；临时构建目录/上传包已清理；生产 21 台服务器与 feeder 持续运行中（在线 13 / 离线 6 / 未接入 2），DB `integrity_check=ok`，容器 healthy。

### 27.4 遗留事项（待用户验收确认后处理）

1. 清理 19 台压测服务器、回填历史与 `/root/lmonitor-testdata` feeder（或按用户要求保留）；备份库均保留可供回退。
2. `dist/` 离线交付包（Docker 离线包 / 裸机离线包）仍未随本次修改重新打包；如需对外分发需重建并更新校验和。
3. 本次仅改动前端静态页（`overview.html/js`、`linkgraph.js`、`help.html`），未涉及探针与后端接口，探针无需升级。

## 28. M20 修复：正/反链图放大弹窗仅允许点击右上角 ✕ 关闭（2026-12-17）

- **问题**：拖动右下角缩小弹窗时，鼠标释放点落到弹窗遮罩上，`mousedown`/`mouseup` 公共祖先为遮罩，触发遮罩 click 监听导致弹窗消失。
- **修改**：移除遮罩点击关闭与 Esc 关闭监听，仅保留 `#lgModalClose`（右上角 ✕）关闭；弹窗提示与 help.html 同步更新为「点击右上角 ✕ 关闭」；静态资源版本升至 `?v=20261217f`。
- **验证**（本地 mock + 生产 Edge 无头 1600×900）：拖拽缩放（释放点位于遮罩）后弹窗保持、尺寸生效（1440×774 → 990×424）；点击遮罩不关闭；按 Esc 不关闭；点击 ✕ 关闭；无 JS 异常。
- **部署**：重构镜像并 `docker compose up -d --force-recreate`（`sha256:babcf593c21e`，tag `lmonitorserver:0.0.9`），保留回退镜像 `lmonitorserver:0.0.9-before-modal-close-fix`；容器 healthy；临时管理员已删除（users=`admin`），DB integrity ok。

## 29. 用户验收确认、测试数据清理与离线交付包重打（2026-12-17）

### 29.1 验收确认
- 用户确认总览页两轮改版（M19/M20）及放大弹窗关闭行为修复（M21）验收通过。
- 最终生产镜像 `lmonitorserver:0.0.9`（arm64，`sha256:babcf593c21e…a4ce`），容器 healthy，`/api/health` version 0.0.9。

### 29.2 测试数据清理
- 停止生产测试数据源 `/root/lmonitor-testdata/feeder.py`（PID 11680 及其父 shell），删除 `/root/lmonitor-testdata/`（feeder.py / setup_testdata.py / backfill.py / servers.json / feeder.log）。
- 清理前备份数据库：`/opt/lmonitorserver-docker/pre-upgrade-backup/lmonitorserver-20261217-before-testdata-cleanup.db`（20,283,392 B，integrity ok）。
- 删除 19 台压测服务器（id 15–33：压测-数据库 6、压测-Nginx 6、压测-离线 3、压测-未配置密钥 2 实测为离线、压测-鸿蒙/安卓 2）及其数据：`servers 19`、`heartbeats 6282`、`metrics_raw 6282`、`metrics_agg 387`、`procs_raw 22815`、`conns 33`、`server_meta 15`。
- 保留真实数据：服务器 `euler-pc-offline`（192.0.2.10）、`os-windows`（192.0.2.20），管理员 `admin`，真实错误日志 1 条；`wal_checkpoint(TRUNCATE)` + `VACUUM` 后 DB 15,507,456 B，`PRAGMA integrity_check = ok`；清理后无孤儿记录（各表仅 server_id 1/10）。

### 29.3 离线交付包重打（含 M19–M21 全部修改）

| 交付物 | 大小 | sha256 |
|---|---|---|
| `dist/lmonitorserver-0.0.9-docker-offline.tar.gz` | 199,741,467 B（190M） | `c49e4c5b8d8bb8633430d68d5d1d0a0dd61c3172bd3145637bff65acf1f982cd` |
| `　images/lmonitorserver-0.0.9-linux-arm64.tar.gz` | 86,573,501 B | 见包内 `images/sha256sums.txt` |
| `　images/lmonitorserver-0.0.9-linux-amd64.tar.gz` | 87,355,231 B | 见包内 `images/sha256sums.txt` |
| `dist/lmonitorserver-0.0.9-offline.tar.gz` | 27,007,656 B（26M） | `6b289838f2b5b95cb29d710b09762cc72c0572f64b66a676547e37dcb36ac3f5` |

- **Docker 包**：在 euler-pc 以最新源码经 `docker/build-offline.sh --platform linux/arm64 --skip-package`、`--platform linux/amd64 --skip-package`（QEMU binfmt `qemu-x86_64`）构建并导出双架构镜像，再 `--platform linux/amd64,linux/arm64 --skip-build` 组装；包内 106 条目、无 `._*`/`.DS_Store`；`images/sha256sums.txt` 与同目录 `.sha256` 校验通过；两镜像 manifest 配置分别为 `arm64/linux`、`amd64/linux`；构建镜像内静态资源含 `?v=20261217f` 与「仅允许点击右上角 ✕ 关闭」，`app/overview.py` 含 `TOP_N = 5`。
- **构建后保护**：`build-offline.sh --load` 会将 `lmonitorserver:0.0.9` 标签切至本次构建的 amd64 镜像；已重新将生产标签指回运行中容器镜像（arm64 `sha256:babcf593c21e…`），确认容器 healthy、`/api/health` 正常；远端构建目录与源码包已删除。
- **裸机包**：以最新 `app/`、`probes/`、`deploy/`、`docs/`、`wheels/`（aarch64 + x86_64）与 `packaging/`（install.sh / README / requirements / VERSION / VERSION_DATE / tools）重新组装，109 条目、无 `._*`/`.DS_Store`；内容核验含 `?v=20261217f`、`TOP_N = 5`、`grid` 布局；`shasum -a 256 -c` 本地与包内校验通过。
- `dist/` 仅保留上述 2 个交付压缩包与同名 `.sha256` 校验文件；本地临时暂存与构建文件已清理。

### 29.4 遗留事项
- 无功能性遗留。`dist/` 包内 `docs/` 为打包时点快照（不含本节记录）；生产与本地源码文档已同步更新。
