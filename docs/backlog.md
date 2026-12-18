# LMonitorServer 待完成项与日程计划

版本：v1.0　建立日期：2026-12-17　维护人：架构负责人
用途：集中记录当前版本的遗留/待办事项，供随时读取、按项标记、追踪进展。
维护规则：
- 状态仅使用：`待办` / `进行中` / `已完成` / `已取消`；完成后在「完成记录」表追加日期、证据与操作人，不改写原条目描述。
- 新增条目不删旧条目，继续编号（A/B/C 为分类前缀，新分类从 D 起）。
- 任何条目状态变化同步追加到 `docs/memory.md` 第 8 节变更记录。

## 1. 状态总览

| 状态 | 数量 | 条目 |
|---|---|---|
| 待办 | 14 | A1–A4、B5–B11、C12–C14 |
| 进行中 | 0 | — |
| 已完成 | 5 | C15、C16、C17、C18、C19 |
| 已取消 | 0 | — |

## 2. 待完成项清单

### A. 验证缺口（交付前优先补齐）

| ID | 待办项 | 验收标准 / 验证方式 | 优先级 | 状态 | 关联文档 |
|---|---|---|---|---|---|
| A1 | Windows 探针真机验证（Win7/10/11、Server 2016+） | 在真实 Windows 主机安装 `windows.ps1`，先跑 `-Once -DryRun` 自检；接入后看板 online、指标/Top5 正常、计划任务重启自启；确认计划任务命令行与日志不含密钥 | 高 | 待办 | `docs/acceptance.md` §9、`docs/install-test-report.md` §7.4 |
| A2 | macOS 探针开机自启（launchd）重启演练 | 重启 MacBook Pro 后 `sudo launchctl print system/com.lmonitorserver.probe` 正常、看板 10 秒内恢复 online | 中 | 待办 | `docs/acceptance.md` §6.1 |
| A3 | 已装探针重装补采扩展字段 | 在 macOS（及后续 Windows）目标机重跑一次安装命令，看板扩展信息 `cpu_arch/cpu_model/cpu_vendor` 由「—」变为真实值 | 中 | 待办 | `docs/acceptance.md` §10 |
| A4 | 非 Python 3.11 目标的离线 wheel 补齐 | 目标机为 3.9/3.10/3.12 时，按 `packaging/README.md` §11 补对应 abi wheel 并实测安装；或明确限定支持 cp311 写入文档 | 低 | 待办 | `packaging/README.md` §11、`docs/install-test-report.md` §7.1 |

### B. 功能 / 运维遗留（可选增强，v1.1+ 范围）

| ID | 待办项 | 验收标准 / 验证方式 | 优先级 | 状态 | 关联文档 |
|---|---|---|---|---|---|
| B5 | 后台任务状态持久化（`runs`/`last_ok` 存内存，重启归零） | 将任务状态落入 `settings` 表，重启后 `/api/jobs/status` 仍显示上次成功时间 | 中 | 待办 | `docs/acceptance.md` §6.3 |
| B6 | `logs/jobs.log` 自动轮转 | 内置轮转或按 `deploy.md` §4 配置留档+truncate，长期运行文件大小受控 | 中 | 待办 | `docs/acceptance.md` §6.4、`docs/deploy.md` §4 |
| B7 | 手工备份前缀防误删约定固化 | 手工备份统一 `manual-*` 并在 `lmonitorserver-cli` 提供子命令或文档校验，避免被 `lmonitorserver-*.db` 7 份清理策略误删 | 低 | 待办 | `docs/acceptance.md` §6.5 |
| B8 | 初始管理员密码交付后重置流程确认 | 交付对象执行 `lmonitorserver-cli set-password` 改为自有密码并确认可登录（不落文档） | 中 | 待办 | `docs/acceptance.md` §6.6、`docs/memory.md` §1.1 |
| B9 | 鸿蒙/Android 探针与指标采集 | 属 PRD 明确范围外；如需支持 Android 探针，先补需求再立项 | 低 | 待办 | `docs/prd.md` §7、`docs/usage.md` §L463 |
| B10 | OpenAPI 文档内网/登录后可见（NFR-8 权衡项） | 评估是否在登录会话下开放 `/docs`，保持未登录不可访问、不泄露敏感信息 | 低 | 待办 | `docs/prd.md` NFR-8、`docs/acceptance.md` §8 |
| B11 | 告警能力（邮件/短信/Webhook，PRD 范围外） | 若后续需要，先补 PRD 需求与架构契约后再实施 | 低 | 待办 | `docs/prd.md` §7、`docs/architecture.md` |

### C. 打包与文档收尾（低优先级）

| ID | 待办项 | 验收标准 / 验证方式 | 优先级 | 状态 | 关联文档 |
|---|---|---|---|---|---|
| C12 | 干净重打 v1.3.0 离线包 | 打包时设 `COPYFILE_DISABLE=1` 去除 88 个 `._*` AppleDouble 文件；更新 `.sha256`；校准测试报告条目数（现行 101 个正常文件 vs 报告写 100） | 低 | 待办 | `dist/lmonitorserver-1.3.0-offline.tar.gz`、`docs/install-test-report.md` |
| C13 | 文档同步滞后 | ①`docs/acceptance.md` 补 v1.3.0 离线交付验收章节；②`docs/milestones.md` 总览表补离线打包行（现仅正文 M5.3 且排版错位在第 96 行）；③`docs/agents.md` §9 状态更新、§10 核查记录补 M5.3 门禁条目；④`docs/install-test-report.md` 写明最终包 sha256 `227f7dcf…06c2e6` 以消除与测试包 sha 的歧义 | 低 | 待办 | `docs/acceptance.md`、`docs/milestones.md`、`docs/agents.md`、`docs/install-test-report.md` |
| C14 | 自动化冒烟测试脚本 | 沉淀覆盖登录/鉴权/上报/看板/CRUD/历史/后台任务的冒烟脚本（可在 clean 或测试库运行），替代纯人工核查 | 低 | 待办 | `docs/agents.md` §5、`docs/agents.md` §10 |
| C15 | Docker 离线镜像实际构建与实测（2026-12-17 新增） | 在带 Docker 的构建机（amd64/arm64，euler-pc 为 aarch64）执行 `bash docker/build-offline.sh --platform linux/<arch>` 产出 `dist/lmonitorserver-1.3.0-docker-offline.tar.gz` 与镜像 tar；在干净目标机实测 `install.sh --ip <IP>`：镜像 load、容器健康、登录、新增服务器、探针上报、看板指标、重启自恢复、备份落盘、旧裸机库 `--migrate-db` 迁移；将结果补入 `docs/acceptance.md`。当前受限：开发机无 Docker 且无外网、euler-pc SSH 不可达，仅完成静态校验（`sh -n`/`bash -n`、构建路径与 env 契约核对） | 高 | 已完成 | `docker/README.md`、`docker/build-offline.sh`、`docs/memory.md` §8 |
| C16 | Docker 交付收尾：amd64 镜像构建与验证（2026-12-17 新增） | 在 x86_64 构建机执行 `bash docker/build-offline.sh --platform linux/amd64` 产出 `lmonitorserver-1.3.0-linux-amd64.tar.gz` 并纳入交付包（步骤见 `docker/README.md` §11.2，亦支持 arm64 主机 QEMU binfmt 交叉构建）；若决定将生产从裸机切换为 Docker，停旧 `lmonitorserver`/探针后按 `docker/README.md` §7 迁移并用默认 443/80 完成上线验收 | 低 | 已完成 | `docs/acceptance.md` §13、`docker/README.md` §11.2 |
| C17 | Docker 生产切换与默认 443/80 端口上线验收（2026-12-17 新增） | 决定将生产从裸机 systemd 切换为 Docker 后：停止旧 `lmonitorserver` 服务、按 `docker/README.md` §7 用 `--migrate-db` 迁移数据、以默认 443/80 端口上线并完成登录/上报/看板/总览/历史/重启自恢复验收；若保持裸机形态则本条取消 | 低 | 已完成 | `docs/acceptance.md` §14 |
| C18 | v0.0.9 交付收尾（2026-12-17 新增） | euler-pc 构建 `lmonitorserver:0.0.9` arm64+amd64 双架构镜像与 Docker 离线包及校验和；裸机离线包在独立路径/端口 9443 direct 模式全新安装实测并清理；清理远端旧临时构建目录与验证文件；本地项目根目录更名为 `LMonitorServer`，补充验收记录与最终校验和 | 中 | 已完成 | `docs/acceptance.md` §24 |
| C21 | 总览页二次优化验收（2026-12-17 新增） | 需求 4 项（正反链图放大弹窗/各服务器 Top5 饼图复核/离线异常表格化/网络速率高度继续增加）已完成并上线生产；用户已确认验收；已清理 19 台压测服务器与 feeder 并重打 dist 双架构 Docker/裸机离线包及校验和（详见验收 §29） | 高 | 已完成 | `docs/acceptance.md` §27、§29 |
| C20 | 总览页改版与实时刷新修复验收（2026-12-17 新增） | 需求 4 项（右侧布局/各服务器 Top5 饼图轮播/断联实时刷新修复/多服务器滚动与测试数据）已完成并部署生产；用户已确认验收；测试数据/feeder 已清理，dist 离线交付包已重打（详见验收 §29） | 高 | 已完成 | `docs/acceptance.md` §26、§29 |
| C19 | 生产环境统一升级到 lmonitorserver:0.0.9（2026-12-17 新增） | 针对 euler-pc 实际仍运行 `msmon:1.7.2` 的偏差，升级前备份数据库（记录 sha256 与 integrity），停止旧容器并将数据/密钥/证书迁移至 `/opt/lmonitorserver-docker/state`，以 0.0.9 Docker 包 `install.sh` 上线，验证数据完整、旧探针续报与页面/接口/Windows 命令内容后清理临时资源 | 高 | 已完成 | `docs/acceptance.md` §25 |

## 3. 完成记录

| ID | 完成日期 | 证据 / 验证摘要 | 操作人 |
|---|---|---|---|
| C17 | 2026-12-17 | euler-pc 生产由裸机 systemd v1.3.0 切换为 Docker v1.4.0（默认 443/80）：切换前 SQLite 在线快照（sha256 `62c69bf2…b0acc638`，integrity ok）与裸机全量 tar（sha256 `d182a2e5…c2a7d`）留存 `/root/lmonitorserver-prod-backup`；停并禁用旧 `lmonitorserver.service`，以双架构交付包执行 `install.sh --ip 192.0.2.10 --state-dir /opt/lmonitorserver-docker/state --migrate-db …`；容器 `healthy`、旧探针无需重装恢复上报（last_seen 0–4s）、对外 HTTPS 200/HTTP 301 正确、/overview 等页面与接口正常、临时管理员验证后已删除、自动备份生成 `lmonitorserver-20261217.db`、`docker restart` 自恢复。详见 `docs/acceptance.md` §14 | 架构负责人 |
| C16 | 2026-12-17 | euler-pc 经 QEMU binfmt（tonistiigi/binfmt）交叉构建 `lmonitorserver:1.4.0` amd64 镜像并导出 tar（sha256 `d309cdc4…afd9075d`，84MB）；`docker inspect` 架构 amd64/os linux；以 `install.sh --image-tar` 在 QEMU 下全新安装健康通过，模拟 amd64 容器运行完整冒烟 35/35 PASS；合并双架构交付包 `dist/lmonitorserver-1.4.0-docker-offline.tar.gz`（sha256 `f0102ab7…59bf9add`，含 amd64+arm64）；健康检查超时放宽至 12s、安装等待上限 90s。原生 x86_64 主机实测与生产 443/80 上线验收转 C17。详见 `docs/acceptance.md` §13 | 架构负责人 |
| C15 | 2026-12-17 | euler-pc（openEuler 24.03 aarch64）安装 Docker 28.5.2 + compose v5.8.1 + buildx 0.39.1；`docker/build-offline.sh --platform linux/arm64` 产出 `dist/lmonitorserver-1.3.0-docker-offline.tar.gz`（最终包 sha256 `21b2c693…c8c325`）与镜像 tar（`e311411d…be6806`）；8443/8080 独立数据目录实测首次安装、健康检查、登录、鉴权、建服务器与安装命令、探针上报、实时扩展信息、历史、任务、备份、降权、升级保留数据、容器重启自恢复、`--migrate-db` 生产快照迁移全部通过；并修复非 443 端口 HTTP 跳转端口错误。详见 `docs/acceptance.md` §11 | 架构负责人 |
| C18 | 2026-12-17 | 双架构 Docker 包 `dist/lmonitorserver-0.0.9-docker-offline.tar.gz`（sha256 `daa17994…a341e0`，arm64 `39312ad5…5a82` + amd64 `cd769aed…9138`，两架构 `docker run` 导入验证通过）；裸机包 `dist/lmonitorserver-0.0.9-offline.tar.gz`（sha256 `fd56176d…5b5c1f43`）在 euler-pc `/opt/lmonitorserver` + 端口 9443 direct 模式全新安装、健康 0.0.9、23 项冒烟 ALL PASS 并已完整清理；远端旧构建目录与临时文件清除约 6.8GB；本地根目录更名 `LMonitorServer`。详见 `docs/acceptance.md` §24 | 架构负责人 |
| C19 | 2026-12-17 | 生产升级前线上备份 `/opt/lmonitorserver-docker/pre-upgrade-backup/msmon-20261217-before-0.0.9.db`（16,531,456 B，sha256 `3d181744…4362979`，integrity ok）；迁移状态至 `/opt/lmonitorserver-docker/state`（db/secret.key/证书更名沿用），0.0.9 包 `install.sh` 上线 `lmonitorserver:0.0.9` healthy、`/api/health` 0.0.9；数据完整（users=1/servers=2 均 online/error_logs=1 保留/历史与 conns 增长）、旧探针零改动续报 200、临时管理员回归全部通过并已删除；旧容器与临时上传包已清理，旧目录与镜像保留回退。详见 `docs/acceptance.md` §25 | 架构负责人 |

## 4. 日程排期建议（不含时间估算）

1. 第一轮（交付验收收口）：A1 → A2 → A3 → B8。
2. 第二轮（稳定性）：B5 → B6 → B7 → C13。
3. 第三轮（可选）：C12 → C14 → A4 → B10 → B11 → B9。
