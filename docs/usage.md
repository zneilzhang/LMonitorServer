# LMonitorServer 使用帮助手册

适用版本：LMonitorServer v2.1.0　冻结日期：2026-12-22 00:42:01 +0800

探针每 5 秒上报 CPU、内存、网速、开机时长、Top5 进程。文中 `<...>`（如 `<PROBE_KEY>`）为占位符，执行时替换。

## 1. 页面清单与访问

地址前缀 `https://192.0.2.10`。

| 页面 | 路径 | 用途 | 登录 |
|---|---|---|---|
| 登录页 | `/login` | 账号密码登录 | 否 |
| 实时看板 | `/` | 实时状态、单机详情、心跳、Top5 | 是 |
| 服务器管理 | `/servers` | 增删改、密钥轮换（新窗口） | 是 |
| 历史查询 | `/history` | 时段曲线、进程回溯、任务健康 | 是 |
| 状态总览 | `/overview` | 一屏总览（KPI、正反链图、Top3 进程） | 是 |
| 帮助 | `/help` | 安装说明、操作指引、常见问题 | 是 |
| 摆渡打包 | `/ferry/pack` | 导出签名包，仅 `site_mode=external` | 是 |
| 摆渡导入 | `/ferry/import` | 导入签名包，仅内网（非 external） | 是 |
| 探针任务 | `/ops/probe` | 探针版本、预检查、WinRM 引导 | 是 |
| 操作审计 | `/ops/audit` | Web SSH / RDP / 凭据 / 公钥等远程操作审计 | 是 |

未登录访问页面重定向 `/login`，接口返回 `401`；需可访问 `443`，浏览器用 Chrome / Edge / Safari 最新两个大版本。权限：admin 读写；viewer 只读，写操作（服务器 CRUD、密钥轮换、凭据、摆渡、探针任务、SSH/RDP、错误日志）返回 `403`。

所有登录页顶栏下方有可折叠「错误日志采集」条：操作系统类型（必选）、执行阶段描述（必填，≤300 字）、错误时间（只读）、错误信息；「保存」「复制全部信息」，历史可复制/删除，接口 `GET/POST/DELETE /api/error-logs`。

### 1.1 自签证书

首次访问提示「连接不是私密连接」属预期（探针命令固定带 `-k`），点「高级」→「继续前往」即可；如需免提示，可导证书 `openssl s_client -connect 192.0.2.10:443 </dev/null 2>/dev/null | openssl x509 -outform PEM > lmonitorserver.crt` 后导入系统信任库。

## 2. 登录与账号

用户 `admin`，初始密码由 `create-admin` 随机生成，只在命令输出中显示一次。连续 5 次密码错误锁定 10 分钟；会话默认 12 小时；账号不存在与密码错误统一提示「账号或密码错误」。改密用接口（需已登录 Cookie，新密码至少 8 位，成功 `{"ok":true}`，原密码错 `400`「原密码不正确」）：

```bash
curl -sk -c /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' -d '{"username":"admin","password":"<当前密码>"}' https://192.0.2.10/api/auth/login
curl -sk -b /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' -d '{"old_password":"<当前密码>","new_password":"<新密码>"}' https://192.0.2.10/api/auth/password
```

遗忘重置：`sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli set-password --username admin --password <新密码>'`（清零失败次数并解锁）。顶栏「退出登录」清除 Cookie 并跳回登录页。

## 3. 实时看板

顶栏：当前账号、帮助、历史查询、服务器管理、退出登录；左侧单列卡片按 id 升序（区头「共 N 台 · 在线 M」），分隔条可拖动调宽（左栏 200–480px，双击复位）；右侧详情区。

卡片：名称与状态徽标、IP 与类型（OpenEuler、Ubuntu、CentOS、macOS、Windows、Android、鸿蒙）、心跳灯（在线每 1 秒绿/白交替，其余常亮灰）。卡片不显示 CPU / 内存 / 速率；点卡片选中，`Esc` 取消。

状态服务端实时计算、不落库，按序判定：`not_instrumented`（`harmonyos`/`android`）→ `no_key`（从未生成密钥）→ `online`（最近成功上报 ≤ 15 秒）→ `offline`（其余，含从未上报）。无样本显示「等待数据…」。

详情区：名称 / IP / 类型 / 状态 / 关闭；主机信息（hostname、操作系统、内核，未上报时「探针静态信息尚未上报」）；CPU%、内存 used / total、接收 ↓、发送 ↑（CPU ≥85% 变黄）；心跳曲线；网络双折线（下行青、上行紫）；扩展信息（主机名、系统、内核、CPU 架构/型号/厂家，取不到 `—`）；Top5 进程（PID、名称、CPU%、MEM%、用户）。1366×768 免滚动。

刷新：`GET /api/live`、`GET /api/live/{id}` 每 2 秒；心跳 `GET /api/live/{id}/pulse` 每 1 秒；`GET /api/jobs/status` 每 60 秒；历史 `GET /api/history/{id}` 手动。异常提示为顶部红条，如「实时数据获取失败：…，正在重试…」。

## 4. 服务器管理

列表按登记倒序：名称、IP、类型、功能描述（过长省略）、探针状态、最后上报（相对时间，悬停看绝对值，从未上报 `—`）、密钥指纹（前 6 位 + `…`）、操作（编辑 / 轮换密钥（鸿蒙无）/ 删除）。

新增：名称（必填，≤ 50 字）；IP（必填，四段式 IPv4、0-255、不允许前导 0/简写/带端口、全局唯一）；类型（`openeuler` / `ubuntu` / `macos` / `harmonyos`）；描述（≤ 500 字）；上报端口（1-65535，默认 443）。非鸿蒙保存后弹「密钥仅显示一次」窗口并给安装命令；鸿蒙提示「鸿蒙服务器已登记（本期不接入探针，无密钥）」。报错：`409`「该 IP 已存在，请勿重复登记」、「IP 格式不正确，请填写 0-255 四段式 IPv4 地址」。

编辑可改名称、IP、类型、描述、上报端口；改 IP 或类型后探针 `/etc/lmonitorserver-probe.conf` 不自动更新，需重装。删除二次确认后同一事务清除 `servers`、`metrics_raw`、`metrics_agg`、`procs_raw`、`heartbeats`、`server_meta`，不可恢复。筛选：名称/IP 搜索、类型、状态，每页 20 条。

## 5. 密钥与安装

密钥 48 位十六进制（24 字节随机），服务端只存 `SHA-256(密钥)` 与 6 位指纹；只在新增/轮换弹窗显示一次；探针用请求头 `X-Probe-Key` 携带。

```bash
# Linux（OpenEuler / Ubuntu）
curl -fsSk https://192.0.2.10/install/linux.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://192.0.2.10 --key <PROBE_KEY>

# macOS
curl -fsSk https://192.0.2.10/install/macos.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://192.0.2.10 --key <PROBE_KEY>

# Windows：管理员 PowerShell 执行页面生成的 powershell -NoProfile -ExecutionPolicy Bypass -Command ...
```

### 5.1 Linux

须 `sudo`（脚本检查 root），幂等：停旧服务；装 `/opt/lmonitorserver-probe/lmonitorserver-probe.py`（0755）；写 `/etc/lmonitorserver-probe.conf`（`600`、`root:root`）；注册 `/etc/systemd/system/lmonitorserver-probe.service`（`Restart=always`、`RestartSec=5`）；`systemctl daemon-reload && systemctl enable lmonitorserver-probe && systemctl start lmonitorserver-probe`。查状态与日志 `systemctl status lmonitorserver-probe`、`journalctl -u lmonitorserver-probe -f`。

### 5.2 macOS

先 `xcode-select --install`（提供 `/usr/bin/python3`），再 `sudo` 执行 §5 命令。探针 `/usr/local/bin/lmonitorserver-probe/lmonitorserver-probe.py`；配置 `/etc/lmonitorserver-probe.conf`（600，`root:wheel`）；守护 `/Library/LaunchDaemons/com.lmonitorserver.probe.plist`（`RunAtLoad`、`KeepAlive`）；日志 `/var/log/lmonitorserver-probe.log`。

### 5.3 Windows（Win7 / 10 / 11、Server 2016+）

探针 `C:\ProgramData\LMonitorServer\lmonitorserver-probe.ps1`；配置 `C:\ProgramData\LMonitorServer\probe.conf`（仅 SYSTEM 与 Administrators 可读）；日志 `C:\ProgramData\LMonitorServer\probe.log`；守护任务 `LMonitorServerProbe`（`/SC ONSTART`、SYSTEM 最高权限、常驻循环，命令行不含密钥）。Windows 无 loadavg，load 为队列长度与 CPU% 估算。查状态 `schtasks /Query /TN LMonitorServerProbe /V /FO LIST`。

### 5.4 改配置与轮换

配置为 `SERVER='https://192.0.2.10'` / `KEY='<PROBE_KEY>'` / `INTERVAL='5'`（`sudo cat /etc/lmonitorserver-probe.conf`，权限保持 `600`），改后重启：Linux `sudo systemctl restart lmonitorserver-probe`；macOS `sudo launchctl kickstart -k system/com.lmonitorserver.probe`；Windows `schtasks /End /TN LMonitorServerProbe; schtasks /Run /TN LMonitorServerProbe`。轮换后旧密钥**立即失效**（旧探针收 `401`，15 秒后离线），需重装或改 `KEY` 后重启。

卸载：Linux `sudo systemctl disable --now lmonitorserver-probe`、macOS `sudo launchctl bootout system/com.lmonitorserver.probe`、Windows `schtasks /Delete /TN LMonitorServerProbe /F`，再删安装目录与 `lmonitorserver-probe.conf`。

Android 与鸿蒙只登记：无密钥、无安装命令、无轮换，状态固定「未接入探针」，不参与离线判定。

## 6. 历史查询

默认最近 1 小时、CPU%、自动选第一台并查询、进程回溯取结束时刻。条件：服务器（「名称（IP）」，倒序最多 100 台）、指标（CPU% / 内存% / 下行 kb/s / 上行 kb/s / 心跳）、快捷范围（1 小时 / 6 小时 / 24 小时 / 7 天）、自定义「开始」「结束」（`datetime-local`、浏览器本地时区）；切换即重查。校验：「请填写完整的开始与结束时间」「时间格式不正确」「开始时间必须早于结束时间」「查询跨度不能超过 90 天」。

| 数据源 | 使用条件 | 粒度 | 保留 |
|---|---|---|---|
| 原始（`原始数据` 徽标） | 结束时间在 7 天内 | 5 秒采样，按桶均值 | 7 天 |
| 聚合（`聚合数据` 徽标） | 结束时间早于 7 天前 | 分钟级均值/极值 | 90 天 |

降采样：桶宽 = `max(5 秒, 向上取整(查询跨度 / 600))`（约 600 点），超 1200 点加倍重算。心跳无聚合，早于 7 天提示「心跳仅保留最近 7 天原始数据且无聚合，该时间段无数据」。单位：CPU / 内存 `%`；上下行 `kb/s`（换算 Mb/s、Gb/s）；心跳 `次/桶`（0 = 无上报）。

进程回溯：取该时刻之前（含）最近一批快照，超 60 秒视为无数据，Top5 按 CPU 降序，留 7 天。任务健康：分钟聚合每 60 秒、清理每 1 小时（删 7 天前原始/进程/心跳与 90 天前聚合，每批 5000 行）、备份每 24 小时到 `/opt/lmonitorserver/backup/` 留 7 份；状态存内存，重启归零。限制：下拉最多 100 台；心跳超 7 天不可查；跨度 ≤ 90 天。

## 7. 常见问题排查

401：`X-Probe-Key` 缺失或不匹配；查 `journalctl -u lmonitorserver-probe -n 20 --no-pager`（macOS `tail -n 20 /var/log/lmonitorserver-probe.log`），确认指纹前 6 位一致、密钥完整 48 位十六进制；仍失败则轮换后重装。

服务未启动：`systemctl status lmonitorserver-probe`、`sudo systemctl restart lmonitorserver-probe`、`journalctl -u lmonitorserver-probe -f`；不存在则重跑安装命令。在线但「等待数据」：查日志是否每 5 秒采集，类型不能是鸿蒙。离线不恢复：查探针进程、目标机 `curl -fsSk https://192.0.2.10/api/health`、管理页「最后上报」。

时区：页面按浏览器时区渲染，备份名 `lmonitorserver-YYYYMMDD.db` 按服务器本地日期；差 8 小时多为浏览器时区非 `Asia/Shanghai`。`429` 多为双份探针；`413` 为体超 1MB。
