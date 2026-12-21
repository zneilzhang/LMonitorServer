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
| M23 | v2.1.0 完整交付（2026-12-22） | **版本号 v2.1.0、tag `v2.1.0` 冻结于 commit `98fbbbb`、2026-12-22 03:03 +0800**。euler-pc（OpenEuler 24.03 / aarch64 / Python 3.11）裸机 systemd 部署，生产长期运行。<br><br>**后端新增 10 个模块**：<br>① `app/credentials.py` — SSH/WinRM 运维凭据 CRUD + AES-GCM 加密（key=SHA-256(secret.key ‖ \|lmonitorserver/credential/v1\|)，魔数 LMCRED1）+ GET 永不回显密码 + 测试连接 + 自动审计<br>② `app/remote.py` — SSH/WinRM 连接封装；含 `_parse_private_key` 容错 **paramiko 3.5.1 `PKey.from_private_key` bug**（dispatch 到子类不认 file_obj 关键字）<br>③ `app/ops_ssh.py` — Web SSH 会话：POST `/api/ops/ssh/sessions` 校验 + `/ws/ssh/{session_id}` 审计，一次性 token + 并发上限<br>④ `app/probe_ops.py` — SSH/WinRM 远程安装预检查、`/api/ops/probe/winrm-guide` 引导<br>⑤ `app/ferry.py` + `app/external.py` — 跨物理隔离数据摆渡：Ed25519 签名 `.lmsnap` 单包，`site_mode=external` 打包 / `site_mode=internal` 导入，严格对称<br>⑥ `app/audit.py` — 统一审计：SSH/RDP/凭据变更/摆渡/密钥轮换<br>⑦ `app/config.py` + `app/http_util.py`<br>⑧ `servers.py` SQL 加 LEFT JOIN `server_credentials` 返回 `credential_configured/auth_type/username` 白名单（供前端渲染，不回显密码）<br>⑨ `main.py` ferry pack/import site_mode 不匹配从裸 403 JSON 改成 **200 HTML 蓝调卡片引导页**<br><br>**前端新增 / 改动**：<br>① `servers.html` 表格加「凭据」操作列（按钮 + badge）、完整凭据维护弹窗（认证方式下拉 / SSH 私钥 textarea / 私钥口令 / Host Key / 测试连接 / 清除凭据）、`resolveDeepLink` 解析 `/servers?cred={id}` 深度链接<br>② `dashboard.js` btnCred 从 `window.open('/servers')` 改为 `window.open('/servers?cred='+id)`<br>③ `help.html` 新增「运维与摆渡」章节<br>④ `v2.css` + `v2-common.js` + 四个 ops-*.html/js<br>⑤ auth_type 统一：`password` / `ssh_key`（DB CHECK 约束）<br><br>**打包与依赖**：wheels/x86_64 + aarch64 各 41 → 53：补齐 paramiko 3.5.1 / bcrypt 4.2.1 / pynacl 1.5.0 / pywinrm 0.5.0 / requests 全系；bcrypt + pynacl 走 PyPI JSON API 直链下载（清华源 `pip download --platform` 对 abi3 wheel 匹配有 bug）。裸机包 77MB，sha256 `a79fe8e6`；Docker 包 77MB，sha256 `5bbea0ec`。<br><br>**性能**：24 项平均改善 56.2%、110 条回归全过（详见 `docs/perf-backend.md` / `docs/perf-loading.md` / `docs/perf-regress-110.md`）。<br><br>**三次上线 hotfix**：<br>① 前端 `it.credential_configured` undefined → 后端漏 JOIN server_credentials<br>② 前端 auth_type 写成 `ssh_private_key` → DB CHECK 是 `ssh_key`<br>③ `updateCredForm` 里 `$('credPass').parentElement.style.display` 隐藏了整个 modal → 包容器 div 用 `hidden` 属性<br>④ paramiko 3.5.1 `PKey.from_private_key` dispatch 时 file_obj TypeError → `_parse_private_key` 按 BEGIN 行选具体子类（Ed25519Key/RSAKey/ECDSAKey/DSSKey）<br><br>**Git 仓库清理**：main 分支保留、16 个废分支全删（trae/agent-* 6 + trae/blue-* 2 + trae/phase1-* 2 + trae/redteam-* 1 + deploy-test + perf-* 2 + phase1-final + release/v2.1.0）、旧 tag v0.0.9 / v2.0.0 删除、v2.1.0 重打指向 `98fbbbb`（main HEAD）。GitHub refs 最终仅 main + v2.1.0。

## 关键依赖与排序

```
M0 → M1 → M2 → M3 → M4 → M5
              ↘ 前端骨架可并行（M2/M3 共用样式与 api.js）
探针开发可与 M1 并行（仅依赖 ingest 契约，不依赖实现）
历史页可在 M3 后半段并行开发（依赖 raw 表结构定稿）
```
