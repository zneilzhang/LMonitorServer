# LMonitorServer 里程碑计划

版本：v1.0　日期：2026-12-11　配套文档：prd.md、architecture.md、agents.md

## 总览

| 里程碑 | 主题 | 交付物 | 出口条件 | 状态 |
|---|---|---|---|---|
| M0 | 清理与准备 | 旧系统备份、环境清理、项目骨架 | 旧服务全部停止并备份，新目录权限就绪 | 已完成 |
| M1 | 基础平台 | FastAPI 骨架、SQLite、登录与会话 | 登录/退出/改密可用，未登录拦截生效 | 已完成 |
| M2 | 服务器管理 | CRUD 页面、密钥生成、安装命令 | 新增服务器可拿到一次性密钥与安装命令 | 已完成 |
| M3 | 探针与实时看板 | Linux/macOS 探针、实时页、心跳曲线 | 部署探针后 10 秒内在看板看到真实指标 | 已完成 |
| M4 | 历史与数据治理 | 落库、聚合、清理、历史页、进程历史 | 24h 曲线与进程回溯可查，任务健康可见 | 已完成 |
| M5 | 上线与验收 | nginx HTTPS 站点、systemd、验收报告 | PRD 验收标准全部通过 | 已完成 |
| M5.1 | 界面改版与类型扩展 | 看板单列卡片/心跳灯/可拖拽分栏、7 类服务器、Windows 探针、帮助页 | 界面按反馈改版，Windows/CentOS/Android 类型可用 | 已完成 |
| M5.2 | 详情区增强 | 网络双折线、CPU 扩展信息、心跳间隔动态化、缓存策略 | 详情区一屏展示 Top5 全 5 行，扩展信息完整 | 已完成 |
| M5.3 | 离线交付打包 | `dist/lmonitorserver-1.3.0-offline.tar.gz`（双架构 wheels + install.sh + README） | 仅需系统 python3 即可完全离线安装；直连 TLS 与 nginx 两种模式实测通过 | 已完成 |
| M5.4 | Docker 容器化交付（v1.3.0-docker） | 单容器直连 TLS 443、Dockerfile/compose/entrypoint/install.sh/build-offline.sh/README、arm64 离线镜像包、amd64 构建文档 | euler-pc 实测安装/登录/上报/看板/历史/升级/自恢复/旧库迁移全部通过；离线镜像 tar 可 `docker load` | 已完成 |
| M6 | 服务器状态总览（v1.4.0） | 独立页面 `/overview`（一屏大屏式：KPI + 状态/类型分布 + 异常清单 + 全量服务器卡片网格 + 选中详情/心跳与网络趋势/Top5）+ 各页右上角入口 | 1366×768 一屏无整页滚动，9 台四类状态服务器实测全部展示、卡片与详情数据正确；Docker 1.4.0 镜像与双架构（arm64+amd64）交付包、裸机 1.4.0 离线包已重建；回归与 amd64 模拟运行均 35/35 PASS | 已完成 |
| M7 | 生产环境切换 Docker（C17） | euler-pc 生产 443/80 由裸机 systemd v1.3.0 切换为 Docker v1.4.0（默认 443/80），旧库迁移、旧探针零改动，保留完整回退备份 | 容器 healthy，外网 HTTPS 200 / HTTP 301 正确，旧探针恢复上报，看板/总览/历史/接口验证通过，自动备份与容器重启自恢复通过；旧 `lmonitorserver.service` 已停用并禁用，备份留存 `/root/lmonitorserver-prod-backup` | 已完成 |
| M8 | 总览页改版与角色标签（v1.5.0） | 服务器清单行式表格、详情选中标题、心跳折线、右下在线服务器 Top3 CPU 柱状图、离线时长、KPI 调整（平均上下行 + 最高占用进程）、数据库/Nginx 角色服务器清单与服务器管理角色标签 | 独立测试容器 5 台在线 + 离线/未配置密钥/未接入探针共 8 台全量验证通过（API/页面/布局 1366×768 无滚动）；生产已升级 1.5.0（旧库自动补 roles、原服务器与探针保留、临时校验账号已删）；双架构 Docker 与裸机 1.5.0 离线包重建 | 已完成 |
| M9 | 服务器 IP 正/反链图（v1.6.0） | 三平台探针采集 ESTABLISHED TCP 连接并上报 connections；新增 conns 快照表与 `/api/overview/links`；共享 linkgraph.js 在总览中间下部与看板底部展示正/反链图，支持筛选/悬停/点击选中，每 2 秒实时刷新 | 后端接口用例全部通过（方向/双向合并/旧探针兼容/非法 400/环回过滤/Top16 截断/删除清理）；Linux/macOS 探针 dry-run 实测上报 connections；真实 Linux 探针上报入库并生成链路；Edge 无头浏览器实测总览与看板（1600/1366 布局无溢出、筛选 4/3/2、tooltip、点击节点切换详情）；生产升级 1.6.0 并更新探针；双架构 Docker 与裸机 1.6.0 包重建 | 已完成 |
| M10 | Windows 探针安装命令 TLS1.2 修复（v1.6.1） | 修复旧版 Windows PowerShell 默认 TLS1.0 导致 `iwr` 下载 `windows.ps1` 握手失败（基础连接已经关闭）；服务器管理生成命令与帮助页命令显式启用 TLS1.2、错误即停并使用 `-ExecutionPolicy Bypass -File` 执行安装脚本 | 根因确认：生产 Nginx 仅允许 TLS1.2/1.3（openssl 实测 TLS1.2/1.3 成功）；安装脚本内部下载探针与探针上报本就显式 TLS1.2，缺口仅在下载安装脚本的命令；修复后 API 生成命令/帮助页均含 TLS1.2 与 Bypass，语法与接口校验通过；生产升级 1.6.1；双架构 Docker 与裸机 1.6.1 包重建 | 已完成 |
| M11 | 「增加服务器」Windows 命令可直接粘贴修正（v1.6.2） | 移除服务器管理生成命令外层的 `powershell -Command "..."`，避免外层 PowerShell 提前展开 `$ErrorActionPreference`/`$env:TEMP`；改为直接可粘贴进管理员 PowerShell 的语句链，与帮助页一致 | 生产升级 1.6.2 后新建临时 Windows 服务器核验 `install_cmd` 以 `$ErrorActionPreference='Stop'` 开头、无外层 `powershell -Command` 包装、含 TLS1.2/Bypass/下载执行语句，随后删除临时服务器与临时管理员；双架构 Docker 与裸机 1.6.2 包重建 | 已完成 |
| M12 | Windows 自签证书回调无 Runspace 修复（v1.6.3） | 用户实测 Windows 10 Enterprise / PS 5.1：TLS1.2 设置成功、TCP 443 可达，但 `iwr` 报基础连接关闭，内层异常为 PowerShell 回调脚本块 `{$true}` 在 TLS 线程无 Runspace；全部 Windows 侧证书信任改为 Add-Type 纯 .NET `ICertificatePolicy`（服务器管理生成命令、帮助页、install.ps1、lmonitorserver-probe.ps1），命令包入 `& { }` 防会话污染 | 生产升级 1.6.3 后验证服务器管理 `install_cmd` 含 `LMonitorServerTrustAllCerts`/`ICertificatePolicy`/`CertificatePolicy`、无脚本块回调、无外层包装；保留用户两台服务器与 admin；双架构 Docker 与裸机 1.6.3 包重建；Windows 实机复测由用户执行 | 已完成 |

## M0 清理与准备

交付物：
- 旧系统备份包：`/opt/lmonitorserver/backup/legacy-YYYYMMDD.tar.gz`（含 nginx 配置、旧页面、旧探针、targets.json）
- 清理记录（memory.md 第 6 节逐项打勾）
- `/opt/lmonitorserver` 目录与 venv、时区、防火墙状态确认

验收：
- 旧 `euler-stats-api`、`euler-probe`、静态页服务全部 inactive 且已禁用
- `/opt/euler-probe`、旧页面文件不存在
- 443 端口空闲或 nginx 旧配置已备份

依赖：用户明确授权删除（不可逆操作）。

## M1 基础平台

交付物：
- `app/main.py`、`app/db.py`、`app/auth.py`、`app/cli.py`
- 数据表：users、servers、settings
- 登录页 `/login`，会话中间件，登录限流与锁定

验收：
- 未登录访问 `/`、`/servers`、`/history`、业务 API 全部 401 或跳转
- 错误密码 5 次锁定 10 分钟
- Cookie 属性 `HttpOnly/Secure/SameSite=Lax` 验证通过

## M2 服务器管理

交付物：
- `app/servers.py`、`static/servers.html`、`js/servers.js`
- 密钥生成/哈希存储/轮换，安装命令生成
- 列表搜索、筛选、分页

验收：
- 增删改查全部可用，IP 重复返回 409
- 新增后密钥仅展示一次，刷新页面不可再见
- 轮换密钥后旧密钥上报立即 401

## M3 探针与实时看板

交付物：
- `app/ingest.py`：`POST /api/ingest`，密钥校验、写 raw/procs/heartbeats
- `probes/linux/`：探针 + systemd 安装脚本
- `probes/macos/`：探针 + launchd 安装脚本
- `static/index.html` + `js/dashboard.js`：实时卡片、心跳曲线、Top5

验收：
- 无密钥/错密钥上报 401 且不落库；正确密钥 200
- 探针守护进程重启后自动恢复上报
- 看板 2s 刷新、心跳 1s 探测，1366×768 一屏展示

## M4 历史与数据治理

交付物：
- `app/history.py` + `static/history.html` + `js/history.js`
- `app/jobs.py`：离线检测、分钟聚合、保留清理、备份
- 健康检查接口与页面提示

验收：
- 1h/24h/7d 查询返回曲线；>7 天自动读聚合表
- 进程历史可按时间点查看 Top5
- 离线 15s 判定生效，鸿蒙类型不判离线
- 清理任务可手动触发并验证删除量

## M5 上线与验收

交付物：
- `lmonitorserver.service`、nginx 443 站点、自签证书部署
- 部署手册（含备份/回滚步骤）
- 使用帮助手册（`docs/usage.md`）：账号登录/改密、看板与心跳曲线操作、服务器增删改查与密钥轮换、探针安装命令使用与常见排错（401/证书告警）、初始账号获取与重置方式
- 验收报告：逐条对照 PRD 第 6 节

验收：
- 重启主机后服务与探针自动恢复
- 备份可还原到新库并验证数据完整
- 旧系统无残留，文档与实现一致

| M5.2 | 详情区增强与数据看板定稿 | 网络双折线、CPU 扩展信息、心跳间隔动态化、缓存策略 | 详情区一屏展示 Top5 全 5 行，扩展信息完整 | 已完成 |

## 关键依赖与排序

```
M0 → M1 → M2 → M3 → M4 → M5
              ↘ 前端骨架可并行（M2/M3 共用样式与 api.js）
探针开发可与 M1 并行（仅依赖 ingest 契约，不依赖实现）
历史页可在 M3 后半段并行开发（依赖 raw 表结构定稿）
```

## 风险缓冲

| 风险 | 影响里程碑 | 缓解 |
|---|---|---|
| 旧系统删除不可逆 | M0 | 先打包备份并校验 tar 完整性 |
| 探针在 macOS 权限/防火墙弹窗 | M3 | 安装脚本检测并给出明确提示 |
| SQLite 写入瓶颈 | M4 | 批量提交 + WAL + 聚合；预留迁移 PostgreSQL |
| 自签证书浏览器告警 | M5 | 提供证书导入说明 |
| 鸿蒙指标缺失 | M3 | 明确"未接入探针"状态，不纳入离线判定 |
| M13 | 全局顶部错误日志采集框（v1.7.0） | 所有登录页面顶部可折叠错误日志采集条（默认折叠/展开浮层不挤压布局）；操作系统下拉（Windows/OpenEuler/Ubuntu/CentOS/macOS/其他）、阶段描述、错误信息手动填入；保存到服务器 `error_logs` 表并展示历史记录（复制错误信息仅复制错误信息文本、支持删除）；新增 `/api/error-logs` GET/POST/DELETE 登录鉴权接口 | 隔离容器 1.7.0 接口测试全部通过（未登录 401、非法 OS/空阶段/空信息/超长 400、保存/列表排序/删除/重复删除 404、表自动创建）；Edge 无头浏览器 5 个页面均注入在顶部导航后且默认折叠；展开/校验/保存/清空/历史列表/复制原文精确校验/刷新持久化/删除/Esc 关闭通过；1366×768 实时看板与状态总览无溢出，展开浮层不破坏布局；生产升级 1.7.0 并验证，双架构 Docker 与裸机 1.7.0 包重建 | 已完成 |
| M14 | 错误日志采集框增强（v1.7.1） | 新增只读错误时间（保存时自动记录服务端时间、展开时每秒显示当前时间）；错误信息文本域增大（min-height 320px、支持 20000 字）；复制按钮更正为「复制全部信息」（错误时间+操作系统类型+执行阶段描述+错误信息），表单与历史记录均生效 | 隔离容器接口回归通过；Edge 无头浏览器实测：错误时间只读显示且随展开刷新、文本域高度 320px、复制表单全部信息与历史全部信息格式及内容精确一致（含四字段）、历史显示错误时间、刷新/删除/1366 布局无溢出通过；生产升级 1.7.1 并验证；双架构 Docker 与裸机 1.7.1 包重建 | 已完成 |
| M15 | Windows 旧会话证书回调残留修复（v0.0.9） | 在服务器管理生成命令、help.js、install.ps1、lmonitorserver-probe.ps1 中设置 CertificatePolicy 前显式清空 `ServerCertificateValidationCallback=$null`，避免同一 PowerShell 会话残留的旧脚本块回调（优先级更高）再次触发无 Runspace 错误导致 iwr 失败；帮助页提示可新开 PowerShell 窗口；版本 0.0.9 | 检查 4 处副本均已清空回调；生产升级 0.0.9 后核验新建/轮换命令含 `ServerCertificateValidationCallback=$null` 且位于 `CertificatePolicy` 之前，help.js/install.ps1/probe-windows.ps1 同步；双架构 Docker 与裸机 0.0.9 包重建；Windows 实机复测由用户确认 | 已完成 |
| M16 | 项目更名 LMonitorServer / 版本冻结 0.0.9 / 离线交付重打包（2026-12-17） | 全部标识与文件/目录统一更名为 LMonitorServer（技术标识小写 lmonitorserver，根目录最后改名）；版本号 0.0.9、冻结日期 2026-12-17 22:36:16 +0800；清理交付目录与临时文件；裸机离线包适配全新 OpenEuler（runuser 回退、无需 nginx/pip/venv/sudo、Python 3.11 标注准确）；重建交付包 | 全仓库旧标识清零、语法检查通过；裸机离线包校验和解包/内容/无旧名称通过；交付目录仅保留 0.0.9 两个离线交付包（Docker/裸机）及校验和；项目目录最终更名为 LMonitorServer | 见验收 §24 |
| M19 | 总览页改版与实时刷新修复（v0.0.9，2026-12-17） | 右侧详情紧凑化并放大心跳/网络图表；进程线程 Top3 改为「各服务器 Top 5」饼图（3–5 个/屏，10s/20s 可切换轮播）；修复断联后在线标识/详情/网速/正反链/进程/顶部 KPI 不刷新与连接中断 stale 处理；多服务器清单/角色/离线/正反链胶片布局均可滚动；生产填充 21 台压测数据验证并待用户确认验收 |
| M20 | 总览页二次优化（v0.0.9，2026-12-17） | 正反链图点击弹出可拖拽缩放的完整链路弹窗（网格一屏显示全部节点、悬停/筛选/选节点保留）；离线/异常紧凑表格化；网络速率高度再增加（1600 217px、1366 125px）；Top5 饼图轮播复核 |
| M21 | 正/反链图放大弹窗修复 | 移除遮罩/Esc 关闭，仅右上角 ✕ 关闭；拖拽缩放松手不再误关 | `?v=20261217f`，image babcf593c21e，生产 healthy |
| M22 | 验收确认、测试数据清理与离线交付包重打（2026-12-17） | 用户确认验收；停止 feeder 并删除 `/root/lmonitor-testdata`；删除 19 台压测服务器及其心跳/指标/进程/链路历史（清理前备份，VACUUM 后 DB 15.5MB integrity ok，保留 2 台真实服务器与 admin）；重打 Docker 双架构离线包（sha256 `c49e4c5b…f982cd`，199,741,467 B）与裸机离线包（sha256 `6b289838…ac3f5`，27,007,656 B）并恢复生产镜像标签 | 见验收 §29 | 已完成 |
