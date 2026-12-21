# LMonitorServer 待完成项与日程计划

建立日期 2026-12-17。状态仅用 `待办`/`进行中`/`已完成`/`已取消`；新增条目不删旧条目、续编号（A/B/C 前缀，新分类从 D 起）；状态变化同步追加到 `docs/memory.md` 变更记录。下表「§x」均指 `docs/acceptance.md` 章节。

## 1. 状态总览

| 状态 | 数量 | 条目 |
|---|---|---|
| 待办 | 13 | A1–A3、B5–B11、C12–C14 |
| 已完成 | 8 | A4、C15–C21 |
| 进行中 / 已取消 | 0 | — |

## 2. 待办与完成清单

| ID | 内容与验收标准 | 优先级 | 状态 / 阻塞原因 | 关联文档 |
|---|---|---|---|---|
| A1 | Windows 探针真机验证（Win7/10/11、Server 2016+）：装 `windows.ps1` 后先跑 `-Once -DryRun` 自检；看板 online、指标/Top5 正常、计划任务重启自启、命令行与日志不含密钥 | 高 | 待办（需 Windows 真机） | §9、`install-test-report.md` §7.4 |
| A2 | macOS launchd 自启演练：重启后 `sudo launchctl print system/com.lmonitorserver.probe` 正常、看板 10 秒内恢复 online | 中 | 待办（需重启目标机） | §6.1 |
| A3 | 已装探针重装补采扩展字段：重跑安装命令后 `cpu_arch/cpu_model/cpu_vendor` 由「—」变真实值 | 中 | 待办 | §10 |
| A4 | 离线 wheel 补齐：已随 v2.0 补齐 cp311/cp312/cp313/cp314 与 abi3/py3，支持 Python 3.11–3.14；每架构基础 41 文件 / 23 发行包，含 WinRM/Web SSH 可选依赖为 56 文件 / 38 发行包；3.9/3.10 不支持 | 低 | 已完成 | `packaging/README.md` §11、`install-test-report.md` §7.1 |
| B5 | 后台任务状态持久化（现 `runs`/`last_ok` 存内存、重启归零）：落 `settings` 表，重启后 `/api/jobs/status` 仍显示上次成功时间 | 中 | 待办 | §6.3 |
| B6 | `logs/jobs.log` 自动轮转：内置轮转或按 `deploy.md` §4 留档 + truncate，文件大小受控 | 中 | 待办 | §6.4、`docs/deploy.md` §4 |
| B7 | 手工备份前缀防误删：统一 `manual-*` 并在 `lmonitorserver-cli` 提供子命令或文档校验，避免被 `lmonitorserver-*.db` 7 份清理策略误删 | 低 | 待办 | §6.5 |
| B8 | 初始管理员密码交付后重置：`lmonitorserver-cli set-password` 改自有密码并确认可登录（不落文档） | 中 | 待办 | §6.6、`docs/memory.md` |
| B9 | 鸿蒙/Android 探针与指标采集：PRD 范围外，如需支持先补需求再立项 | 低 | 待办（需补需求） | `docs/prd.md` §7、`docs/usage.md` |
| B10 | OpenAPI 文档内网/登录后可见（NFR-8 权衡）：评估登录会话下开放 `/docs`，保持未登录不可访问 | 低 | 待办 | `docs/prd.md` NFR-8、§8 |
| B11 | 告警能力（邮件/短信/Webhook，范围外）：先补 PRD 与架构契约再实施 | 低 | 待办（范围外） | `docs/prd.md` §7、`docs/architecture.md` |
| C12 | 干净重打 v1.3.0 离线包：打包设 `COPYFILE_DISABLE=1` 去除 88 个 `._*` AppleDouble、更新 `.sha256`、校准报告条目数（101 vs 100） | 低 | 待办 | `dist/lmonitorserver-1.3.0-offline.tar.gz`、`install-test-report.md` |
| C13 | 文档同步滞后：acceptance 补 v1.3.0 章节、milestones 总览补离线打包行、agents §9/§10 补 M5.3 门禁、install-test-report 写最终包 sha256 `227f7dcf…06c2e6` | 低 | 待办 | `docs/acceptance.md`、`docs/milestones.md`、`docs/agents.md`、`install-test-report.md` |
| C14 | 自动化冒烟脚本：覆盖登录/鉴权/上报/看板/CRUD/历史/后台任务 | 低 | 待办 | `docs/agents.md` §5、§10 |
| C15 | Docker 离线镜像构建与实测：`bash docker/build-offline.sh --platform linux/<arch>` 出包，干净机 `install.sh --ip <IP>` 验 load/健康/登录/上报/历史/备份/自恢复/`--migrate-db` | 高 | 已完成（修复非 443 端口 301 端口错误） | `docker/README.md`、§11 |
| C16 | amd64 镜像构建与验证：QEMU binfmt 交叉构建 `lmonitorserver:1.4.0` amd64，`install.sh --image-tar` 全新安装 + 冒烟 35/35 | 低 | 已完成 | §13、`docker/README.md` §11.2 |
| C17 | Docker 生产切换与默认 443/80 上线验收：停旧 systemd、`--migrate-db` 迁移、登录/上报/看板/总览/历史/自恢复 | 低 | 已完成（生产运行 Docker v1.4.0） | §14 |
| C18 | v0.0.9 交付收尾：双架构镜像与 Docker 离线包、裸机包 9443 direct 实测、远端临时目录清理、根目录更名 | 中 | 已完成 | §24 |
| C19 | 生产统一升级到 `lmonitorserver:0.0.9`：升级前备份、迁状态、旧探针零改动续报、临时资源清理 | 高 | 已完成 | §25 |
| C20 | 总览页改版与实时刷新修复验收（4 项需求上线、压测数据清理、dist 重打） | 高 | 已完成 | §26、§29 |
| C21 | 总览页二次优化验收（链路放大弹窗 / Top5 复核 / 离线异常表格化 / 网络速率加高） | 高 | 已完成 | §27、§29 |

## 3. 日程排期建议（不含时间估算）

1. 第一轮（交付验收收口）：A1 → A2 → A3 → B8。
2. 第二轮（稳定性）：B5 → B6 → B7 → C13。
3. 第三轮（可选）：C12 → C14 → A4 → B10 → B11 → B9。
