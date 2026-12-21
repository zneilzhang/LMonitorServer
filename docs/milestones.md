# LMonitorServer 里程碑

文档版本 v1.0（2026-12-11）；配套 prd/architecture/agents。

| 里程碑 | 目标 | 关键交付与结论 |
|---|---|---|
| M0 | 清理与准备 | 旧系统备份 `/opt/lmonitorserver/backup/legacy-YYYYMMDD.tar.gz`、建目录/venv；旧 `euler-stats-api`、`euler-probe`、静态页全部 inactive+disabled，443 空闲；依赖用户授权（不可逆） |
| M1 | 基础平台 | `app/{main,db,auth,cli}.py`、users/servers/settings 表、`/login`、会话与登录限流；未登录访问 `/`、`/servers`、`/history` 均 401/跳转、错误密码 5 次锁定 10 分钟、Cookie `HttpOnly/Secure/SameSite=Lax` |
| M2 | 服务器管理 | `app/servers.py`、`static/servers.html`、`js/servers.js`；密钥生成/哈希/轮换、安装命令、搜索筛选分页；IP 重复 409、密钥仅展示一次、轮换后旧密钥 401 |
| M3 | 探针与实时看板 | `POST /api/ingest`、`probes/linux`（systemd）、`probes/macos`（launchd）、`index.html` + `dashboard.js`；无/错密钥 401 不落库、探针重启恢复、看板 2s 刷新 1366×768 一屏 |
| M4 | 历史与数据治理 | `app/history.py`、`app/jobs.py`（离线检测/分钟聚合/保留清理/备份）、健康检查；1h/24h/7d 曲线、>7 天读 agg、进程 Top5、离线 15s、鸿蒙不判离线 |
| M5 | 上线与验收 | `lmonitorserver.service`、nginx 443 站点、自签证书、`docs/{usage,deploy,acceptance}.md`；重启自恢复、备份可还原、旧系统零残留 |
| M5.1 | 界面改版与类型扩展 | 单列卡片/心跳灯/可拖拽分栏、7 类服务器、Windows 探针、`/help`；Windows/CentOS/Android 可用 |
| M5.2 | 详情区增强 | 网络双折线、CPU 扩展信息、心跳间隔动态化、缓存策略；详情一屏展示 Top5 全 5 行 |
| M5.3 | 离线交付打包 | `dist/lmonitorserver-1.3.0-offline.tar.gz`（双架构 wheels + `install.sh` + README）；仅需系统 python3 完全离线安装，TLS 直连与 nginx 两模式通过 |
| M5.4 | Docker 容器化交付（v1.3.0-docker） | 单容器直连 TLS 443、Dockerfile/compose/entrypoint/install.sh/build-offline.sh/README、arm64 离线镜像与 amd64 构建文档；安装/登录/上报/升级/自恢复/旧库迁移全通过，镜像可 `docker load` |
| M6 | 服务器状态总览（v1.4.0） | 独立 `/overview`（KPI、分布、异常清单、卡片网格、选中详情）；1366×768 一屏无滚动，双架构与裸机包重建，回归 35/35 PASS |
| M7 | 生产切换 Docker（C17） | 生产 443/80 由裸机 v1.3.0 切 Docker v1.4.0，旧库迁移、旧探针零改动、保留回退备份；HTTPS 200 / HTTP 301、healthy、重启自恢复 |
| M8 | 总览改版与角色标签（v1.5.0） | 行式清单、心跳折线、Top3 CPU 柱状图、离线时长、KPI 调整、`servers.roles`；8 台全量验证，生产升 1.5.0 |
| M9 | 服务器 IP 正/反链图（v1.6.0） | 三平台 `connections` 采集、`conns` 表、`/api/overview/links`、`linkgraph.js`；接口用例全过、布局无溢出、升 1.6.0 |
| M10 | Windows 命令 TLS1.2 修复（v1.6.1） | 显式 TLS1.2 + 错误即停 + `-ExecutionPolicy Bypass -File`；根因 Nginx 仅 TLS1.2/1.3 |
| M11 | Windows 命令可直接粘贴（v1.6.2） | 移除外层 `powershell -Command "..."`，改语句链；`install_cmd` 以 `$ErrorActionPreference` 开头、含 TLS1.2/Bypass |
| M12 | 证书回调无 Runspace 修复（v1.6.3） | 改 Add-Type 纯 .NET `ICertificatePolicy`、`& { }` 包裹；`LMonitorServerTrustAllCerts`/`CertificatePolicy` 生效，实机复测由用户执行 |
| M13 | 全局错误日志采集框（v1.7.0） | 登录页顶部折叠浮层、`error_logs` 表、`/api/error-logs` GET/POST/DELETE；接口与五页注入/复制/删除/Esc 通过，升 1.7.0 |
| M14 | 错误日志增强（v1.7.1） | 只读错误时间（服务端 `created_at`）、文本域 320px/20000 字、「复制全部信息」四字段；生产升 1.7.1 |
| M15 | 旧会话证书回调残留修复（v0.0.9） | 设 `CertificatePolicy` 前清空 `ServerCertificateValidationCallback`，4 处副本同步；生产升 0.0.9 |
| M16 | 更名 LMonitorServer / 版本冻结 0.0.9 | 全局更名、版本 0.0.9、冻结 2026-12-17 22:36:16 +0800、裸机包适配全新 openEuler（runuser 回退、Python 3.11） |
| M19 | 总览改版与实时刷新修复（v0.0.9） | 详情紧凑化、各服务器 Top5 饼图轮播、断联 stale 修复、多服务器滚动；生产 21 台压测验收 |
| M20 | 总览二次优化（v0.0.9） | 链路放大弹窗可拖拽缩放、离线异常紧凑表格化、网络速率加高；`?v=20261217e` |
| M21 | 链路放大弹窗修复 | 仅右上角 ✕ 关闭，拖拽松手不误关；`?v=20261217f` |
| M22 | 验收确认与交付包重打 | 清理压测数据（VACUUM 后 15.5MB、integrity ok，留 2 台与 admin）、重打双架构与裸机包、恢复生产镜像标签 |

## 关键依赖与排序

```
M0 → M1 → M2 → M3 → M4 → M5
              ↘ 前端骨架可并行（M2/M3 共用样式与 api.js）
探针开发可与 M1 并行（仅依赖 ingest 契约，不依赖实现）
历史页可在 M3 后半段并行开发（依赖 raw 表结构定稿）
```
