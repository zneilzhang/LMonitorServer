# LMonitorServer 智能体调度方案

版本：v1.0　日期：2026-12-11　适用范围：本项目全部开发里程碑

## 1. 角色与边界

| 角色 | 智能体类型 | 职责边界 | 不负责 |
|---|---|---|---|
| 架构负责人（调度者） | 主智能体 | 架构定稿、任务拆分、接口契约、里程碑门禁、冲突裁决、最终验收 | 不直接写业务代码（必要时修缺陷） |
| 后端开发 | full-stack-dev-engineer | FastAPI 路由、鉴权、SQLite 模型、上报接口、后台任务 | 不改探针协议、不改页面视觉规范 |
| 前端开发 | full-stack-dev-engineer | 登录页、实时看板、服务器管理页、历史页、Canvas 图表 | 不改数据库结构、不改 API 路径 |
| 探针开发 | full-stack-dev-engineer | Linux/macOS 探针、安装脚本、systemd/launchd 单元 | 不改服务端表结构、不改前端 |
| 数据与运维 | full-stack-dev-engineer | 建库脚本、备份恢复、nginx/systemd、清理部署、健康检查 | 不改业务逻辑 |
| 测试验收 | general-purpose | 按 PRD 第 6 节执行验收、安全用例、回归清单 | 不直接改代码，只提缺陷单 |
| 调研/探索 | Explore | 代码检索、依赖确认、旧系统残留检查 | 不做实现决策 |

## 2. 接口契约（跨角色唯一事实来源）

| 契约 | 文档位置 | 冻结时点 | 变更流程 |
|---|---|---|---|
| 数据库 DDL | architecture.md 第 3 节 | M1 开始前 | 提出方提交变更说明，架构负责人批准后同步三方 |
| HTTP API | architecture.md 第 4 节 | M1 开始前 | 同上；未批准不得私自加字段 |
| 上报 payload | architecture.md 4.4 | M2 结束前 | 探针与服务端同时改，联调验证 |
| 页面路由 | prd.md 第 5 节 | M2 开始前 | 前端提需求，架构负责人确认 |
| 错误码 | architecture.md 第 6 节 | M1 开始前 | 只增不改语义 |

任何实现与契约不一致即为架构偏差，必须在当轮修复，不接受"下个版本再说"。

## 3. 调度矩阵（按里程碑）

| 里程碑 | 后端开发 | 前端开发 | 探针开发 | 数据运维 | 并行说明 |
|---|---|---|---|---|---|
| M0 | - | - | 备份旧探针文件 | 停止旧服务、打包备份、清理目录、建目录与 venv | 串行，仅运维 |
| M1 | 骨架/DB/登录/会话 | 登录页 + api.js + 全局样式 | 定义 payload 样例（不实现） | 建库、服务单元草案 | 前后端可并行；探针只出样例 |
| M2 | 服务器 CRUD + 密钥 | 管理页列表/表单/密钥弹窗 | 产出安装脚本骨架（读取参数） | 无 | 后端先行 1 个接口后前端接入 |
| M3 | ingest + 实时接口 | 看板卡片 + 心跳曲线 | Linux/macOS 探针实现与安装 | systemd/launchd 验证 | 探针可提前联调，用 curl 模拟上报 |
| M4 | 历史接口 + 后台任务 | 历史页 + 进程明细 + 健康提示 | 补充进程/网速字段校对 | 任务监控、备份脚本 | 后端先冻结查询响应结构 |
| M5 | 修复验收缺陷 | 修复视觉/交互缺陷 | 修复上报兼容问题 | nginx 切换、上线、回滚演练 | 串行收敛，统一验收 |

## 4. 任务下发模板（调度者使用时必须填全）

```
【任务】<一句话目标>
【里程碑】M?
【背景】为什么要做，已完成什么（引用文档章节）
【契约】必须遵守的接口/表结构/路由（文件路径 + 章节）
【交付物】具体文件路径与页面/接口清单
【验收】可执行的验证命令或操作步骤（curl、页面操作、日志检查）
【边界】禁止改动的内容
【依赖】需要其他角色先完成的事项
```

缺少"契约、交付物、验收"三项的任务不得下发。

## 5. 交接与门禁

1. 每个里程碑完成后，责任人提交：变更文件清单、验证记录（命令与输出摘要）、遗留问题。
2. 架构负责人执行门禁检查：
   - 契约一致性（表结构、API 字段、错误码）
   - 安全项（密钥不出现在日志/URL/前端响应；Cookie 属性；401 覆盖）
   - 回归项（登录、看板、CRUD、历史四条主链路）
3. 门禁不通过 → 生成整改任务卡（含文件路径与期望结果），退回责任人；同一问题两次不通过升级给用户裁决。
4. 门禁通过 → 更新 memory.md 变更记录与里程碑状态。

## 6. 冲突处理

| 冲突 | 裁决规则 |
|---|---|
| 前端需要字段，后端不愿加 | 以 PRD 是否要求为准；PRD 未写则该迭代不加 |
| 探针字段与服务端不一致 | 以 architecture.md 4.4 为唯一标准，双方同时改 |
| 历史查询慢 | 先优化索引/聚合；仍不达标再讨论 PostgreSQL 迁移 |
| 删除旧系统引发争议 | 仅在用户明确授权后执行，且必须先备份 |
| 时间/范围冲突 | 保交付质量，裁剪非核心功能（如进程历史降级），不影响核心验收 |

## 7. 并行与串行约束

- 可并行：后端 API 与前端页面（按契约）、探针开发与 M1 服务端、历史页与 M4 后端（先冻结响应结构）。
- 必须串行：M0 清理 → M1 建库；M2 密钥生成 → M3 探针联调；M4 聚合任务 → M5 历史验收。
- 共享文件（`app/main.py`、`static/js/api.js`、`app/db.py`）同一时刻只允许一个角色修改，改前需在任务卡声明。

## 8. 验收清单（调度者执行）

| 类别 | 检查项 |
|---|---|
| 功能 | PRD 第 3 节 FR 逐条勾选 |
| 安全 | 无密钥上报 401；错误密钥 401；密钥不回显；Cookie 属性；未登录全拦截 |
| 数据 | 原始 7 天/聚合 90 天策略生效；删除服务器级联清理 |
| 性能 | 5s 采样下写库正常，历史 24h 查询 < 1s |
| 可用性 | 重启自恢复；离线 15s 判定；健康检查可见 |
| 一致性 | 文档与实现一致，旧系统无残留 |
| 交付 | 部署手册、备份还原步骤、验收报告齐全 |

## 9. 当前状态

- 文档阶段完成：memory / prd / architecture / milestones / agents 已产出。
- 项目状态：M0～M5 全部完成并通过门禁；PRD 验收 8/8；结论「可交付」，详见 `docs/acceptance.md`。
- 上线实况：euler-pc 已装 Linux 探针（systemd，5s 上报）；后台任务（分钟聚合/保留清理/每日备份）随服务运行；nginx 已完成限流、gzip、缓存与安全头加固。
- 后续可选项：macOS 真机安装验证、任务状态持久化、`jobs.log` 轮转、告警能力（均属 v1.1 范围）。

## 10. 模块核查记录（审计留痕）

> 每个模块由全栈开发工程师提交后，架构负责人按本表记录核查结论；不通过则记录问题与返工次数。

| 里程碑 | 模块 | 提交内容 | 核查项 | 结论 | 问题/返工 | 日期 |
|---|---|---|---|---|---|---|
| M0 | 环境清理 | 旧系统备份包、旧服务停用、目录删除 | 备份完整性（14 条目）、服务 inactive/disabled、端口释放、残留检查 | 通过 | 无 | 2026-12-11 |
| M1 | 基础平台 | app/db.py、security.py、auth.py、main.py、cli.py、login.html、index.html、systemd 单元、nginx 站点 | 未登录拦截、错误密码、5 次锁定、Cookie 属性、登录后 /login 跳转、7 张表、静态资源可达 | 通过 | 首轮发现两点：`python -m app.cli` 工作目录问题（改为 `cd /opt/lmonitorserver` 后执行）；静态资源挂载路径 `/assets` 映射到 static 根，CSS 误放 `static/assets/` 导致 404（已修正并记录约定） | 2026-12-11 |
| M2 | 服务器管理 | app/servers.py、static/servers.html | 22 项接口用例（登录、非法 IP/类型/端口 400、新增、密钥 48 位 hex、指纹 6 位、Linux/macOS 安装命令、重复 IP 409、鸿蒙无密钥且状态 not_instrumented、鸿蒙轮换 400、列表不含 key_hash、分页 total、类型/状态筛选、编辑、改 IP 冲突 409、删除、级联清理后四表 0 行）；视觉 1366×768 截图（状态徽标/指纹/分页/弹窗） | 通过（22/22 PASS） | 首轮问题：服务器页底部出现白色条 → 已在 `servers.html` 补 `html{background:#070b12}` 并重新部署。遗留（已评估接受）：①PUT 将类型改为 harmonyos 不清空旧 key_hash；②搜索 `q` 未转义 LIKE 通配符；③删除为同事务立即清理而非异步 | 2026-12-11 |
| M3 | 探针与实时看板 | app/ingest.py、app/live.py、db.py(server_meta)、main.py、probes/linux/*、probes/macos/*、static/index.html、static/dashboard.js | 26 项：server_meta 建表、health 200、四个 `/install/*` 均 200 且未登录可下、非法文件名 404、未登录 `/api/live` 401、无密钥/错密钥上报 401、正确密钥 200、1s 重复 429、非法 JSON 400、缺字段 400、错误上报零落库、metrics/procs/hb/meta 落库正确、`/api/live` 结构与 status、`/api/live/{id}` 含 Top5、`/api/live/{id}/pulse`、不存在 id 404、响应无 key_hash/key_prefix、真实 Linux 探针安装后 5s 上报、停探针 17s 转 offline 恢复转 online、页面与静态资源 200、1366×768 单屏视觉（卡片/三类徽标/四项指标/心跳 Canvas/Top5 表） | 通过（26/26 PASS） | 修复 3 处：①`probes/linux/lmonitorserver-probe.py` 引用未定义 `PROC_NET` 导致服务启动即崩（NameError）→ 改为 `PROC_FILE_NET`；②删除服务器未清理新增的 `server_meta` → 加入级联清理列表并复测四表归零；③`servers.py` 安装命令 `curl -fsSL` → `curl -fsSk`（自签证书不加 -k 必然下载失败）。遗留：macOS 探针仅完成语法与本机采集自检，未在真实 macOS 主机执行 launchd 安装（需用户授权在本机装守护进程） | 2026-12-11 |
| M4 | 历史与数据治理 | app/history.py、app/jobs.py、main.py(lifespan/路由)、static/history.html、static/history.js | 20 项：`/api/history` cpu raw 真实点、mem/rx/hb 单位与值、mem 除零跳过、8 天前自动切 agg 且值正确(37.5/55.5)、hb 超 7 天空点、procs 最近快照 5 条、procs 30 分钟前返回 ts:null、from>=to 400、metric 非法 400、跨度>90 天 400、服务器不存在 404、未登录 401、agg 任务写入(samples=12,cpu_avg=0.23)、cleanup 执行无过期数据、backup 生成 118KB、`/api/jobs/status` 三任务结构、/history 与 /assets/history.js 200、视觉 CPU 视图(筛选条/折线/网格/坐标轴/摘要/Top5/任务卡 1366×768 无滚动)、心跳视图(柱状+0 桶标红+整数刻度)、任务异常标红 | 通过（20/20 PASS） | 修复 1 处：进程表 PID 列宽 46px 导致 5 位 PID 截断为 `300…` → 调整为 58px。实现判断 2 项（已接受）：①`DELETE ... LIMIT` 在不支持 SQLITE_ENABLE_UPDATE_DELETE_LIMIT 的环境自动回退主键元组子查询（同样分批 5000）；②离线检测不设独立任务，由读接口实时计算以避免两套判定不一致 | 2026-12-11 |
| M5 | 上线与验收 | deploy/nginx.conf（定稿）、docs/usage.md、docs/deploy.md、docs/acceptance.md | 18 项：nginx -t 与 reload、200 并发限流（131×503，探针不受影响）、gzip 35KB→9KB、assets 缓存头、三项安全头、备份 integrity_check=ok、还原演练行数一致、三单元 enabled+active、重启后数据连续、PRD 8 条逐条实测（含新增服务器到上线 6 秒、错误密钥零落库、删除后 404、24h 五指标、1366×768 单屏、重启自恢复、旧系统零残留） | 通过（18/18 PASS，PRD 8/8） | 无返工。交付前补测：macOS 探针在 MacBook Pro（macOS 26.7.3）真机安装成功并连续上报，看板 online 且指标实时变化（详见 acceptance.md 第 4 节）。遗留 8 项见 acceptance.md 第 6 节 | 2026-12-12 |
| M5.2 | 详情区增强（v1.2） | app/db.py（server_meta 扩展迁移）、ingest.py、live.py、main.py（no-cache）、static/index.html、dashboard.js、help/history/login.html（版本号）、probes/{linux,macos,windows} 探针 | 12 项：server_meta 三列幂等迁移、上报 COALESCE 保留旧值、`/api/live` 返回 `cpu_arch/model/vendor`、Linux 实机 `Cortex-A53/ARM/aarch64`、macOS `i5-1038NG7/Intel/x86_64`、网络双折线（rx 青/tx 紫两条线渲染）、扩展信息六项、缺失显示 `—`、心跳灯按实测间隔翻转、详情区 `scrollHeight=clientHeight=689`（Top5 五行完整可见）、HTML `no-cache` + assets 300s + `?v=20261212c`、页面与下载全 200 | 通过（12/12 PASS） | 修复 3 处：①两探针同名导致 `/tmp` 覆盖，macOS 探针一度装到 euler-pc（已改按不同文件名分发并复测）；②ARM 平台 CPU 型号退化为 `0xd03`（新增 CPU part→内核名映射，恢复 `Cortex-A53`）；③详情区内容超出一屏 138px 导致 Top5 只露 1 行（压缩图表高度与表格行距，现刚好一屏）。已知限制：Windows 探针仍未在真实 Windows 验证；macOS/Windows 的新字段需在目标机重跑一次安装命令才会生效 | 2026-12-12 |
| M5.4 | Docker 容器化交付（v1.3.0-docker，2026-12-17） | `Dockerfile`、`docker-compose.yml`、`docker/entrypoint.sh`、`docker/install.sh`、`docker/build-offline.sh`、`docker/README.md`；`app/main.py` 与 `packaging/install.sh` 非 443 端口跳转修复 | 容器形态（单容器直连 TLS 443/80 跳转）、基础镜像 `python:3.11-slim-bookworm`、离线依赖解包、降权 uid 10001、数据宿主机目录挂载；euler-pc（Docker 28.5.2 + compose v5.8.1）实测：离线镜像构建（arm64）、首次安装与健康、未登录 401/登录、建服务器与安装命令、上报 200/错密钥 401、实时详情与扩展信息、历史、任务、自动备份、升级保留数据、重启自恢复、`--migrate-db` 迁移生产库快照；交付文档补充 amd64 构建说明（§11.2） | 通过 | 测试发现并修复：非 443 端口 HTTP 301 Location 误带 HTTP 端口 → 新增 `LMONITORSERVER_PUBLIC_HTTPS_PORT`；同步重打裸机离线包（新 sha256 `2717e914…eea374`）与 Docker 交付包（最终 sha256 `21b2c693…c8c325`） | 2026-12-17 |
| M20 | 总览页二次优化（v0.0.9，2026-12-17） | app/static/overview.html、overview.js、linkgraph.js、help.html | 正反链图点击/「放大」弹窗（1440×774、网格一屏 28 节点、拖拽缩放、filter/选中/实时同步、Esc 关闭、hover 保留）；离线/异常紧凑四列表格（20px 行高，8 行 1366 全可见）；网络速率高度 181→217px / 105→125px；Top5 饼图轮播复核 | 通过（4/4，第 2 项复核） | 无返工；遗留：dist 离线包未重打、压测数据待验收后清理 | 2026-12-17 |
| M19 | 总览页改版与实时刷新修复（v0.0.9，2026-12-17） | app/static/overview.html、overview.js、linkgraph.js、help.html、app/overview.py | 接口 Top5 契约、三栏+底部通栏 grid 无溢出（1600/1366）、右侧图表高度 132/181 与 77/105px、Top5 饼图 5/4 个每页与 10s/20s 轮播、断联 0.5s 全量联动与 stale/恢复、表格/角色/离线/链路（胶片 4020px）滚动、生产升级与 21 台压测数据验收、登出 POST | 通过（4/4 需求） | 无返工；遗留：dist 离线包未重打、压测数据待用户验收后清理 | 2026-12-17 |
| M5.1 | 界面改版与 Windows 探针（v1.1） | app/db.py（类型迁移）、servers.py、ingest.py、live.py、main.py（/help）、static/index.html、dashboard.js、help.html、help.js、servers.html、probes/windows/* | 16 项：7 类类型枚举（CHECK 迁移后旧库 2 台数据逐字段一致、ip UNIQUE 保留、非法类型被拒、幂等）、windows 安装命令原文可粘贴、android 无密钥且 not_instrumented、centos 复用 linux.sh、/install/windows.ps1 与 probe-windows.ps1 均 200、PowerShell 文件 UTF-8 BOM、计划任务命令行不含密钥、卡片单列无 CPU/MEM/网速、心跳灯绿→白双帧对比、拖拽 340→460px 且 localStorage 记忆、窄屏降级、/help 登录后可访问且未登录 303、帮助页 7 类 10 个下载链接、管理页下拉 7 类且鸿蒙/Android 隐藏轮换 | 通过（16/16 PASS） | 修复 1 处安全问题：Windows 计划任务 `/TR` 原含明文密钥（`schtasks /Query /V` 可见）→ 改为探针从 `C:\ProgramData\LMonitorServer\probe.conf`（icacls 限 SYSTEM+Administrators）读取。已知限制：Windows 探针未在真实 Windows 真机验证（本机无 PowerShell），`cpu.load` 与 Top5 CPU% 为近似值 | 2026-12-12 |

### 核查执行方式（可复现）

1. 代码层：`python3 -m py_compile`、契约字段 grep（如禁止返回 `key_hash`）、路由与文档一致性。
2. 运行层：部署到 `/opt/lmonitorserver` 后，用 curl 走 `https://127.0.0.1`（经 nginx）验证状态码与响应体，不用内网直连 8080。
3. 数据层：核对表结构、索引、关键字段与保留策略是否与 architecture.md 第 3 节一致。
4. 安全层：未登录 401/303、密钥不出现在响应与日志、Cookie 属性、错误信息不泄露账号是否存在。
5. 视觉层：1366×768 无头浏览器截图确认一屏可用、无空白/错位。

