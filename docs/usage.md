# LMonitorServer 使用帮助手册

适用版本：LMonitorServer v0.1.0　更新日期：2026-12-11
读者：系统使用者（运维管理员）

LMonitorServer（Multi-Server Monitor）是部署在内网的单机多服务器监控系统：服务器上安装探针后，探针每 5 秒把 CPU、内存、网速、开机时长、Top5 进程等指标推送到服务端，浏览器即可实时查看与历史回溯。

> 约定：文中 `<...>`（如 `<新密码>`、`<PROBE_KEY>`、`<服务器ID>`）均为占位符，执行时替换为实际值，不要原样粘贴。

---

## 1. 系统简介与访问

### 1.1 页面入口

| 页面 | 地址 | 用途 | 是否需要登录 |
|---|---|---|---|
| 登录页 | `https://192.0.2.10/login` | 账号密码登录 | 否 |
| 实时看板 | `https://192.0.2.10/` | 全部服务器实时状态、单机详情、心跳、Top5 进程 | 是 |
| 服务器管理 | `https://192.0.2.10/servers` | 服务器增删改、密钥轮换 | 是 |
| 历史查询 | `https://192.0.2.10/history` | 按时间段查曲线、进程回溯、任务健康 | 是 |

未登录访问任一需要登录的页面会被重定向到 `/login`；未登录调用接口返回 `401`。

访问前提：

1. 浏览器所在机器能访问 `192.0.2.10` 的 `443` 端口（同网段或已连 VPN）。
2. 使用 Chrome、Edge、Safari 最新两个大版本（系统未适配旧版 IE）。

### 1.2 自签证书告警如何处理

系统使用自签证书（无公网域名），首次访问浏览器会提示"连接不是私密连接"。在确认地址是 `https://192.0.2.10` 后，按下表继续访问：

| 浏览器 | 继续访问的操作 |
|---|---|
| Chrome / Edge | 点击「高级」→「继续前往 192.0.2.10（不安全）」 |
| Safari | 点击「显示详细信息」→「访问此网站」 |
| Firefox | 点击「高级」→「接受风险并继续」 |

注意：探针的安装命令固定带 `-k`（`curl -fsSk`），因为自签证书下 `curl` 默认会直接失败；这是预期行为，不是配置遗漏。

### 1.3 导入证书信任（可选，一次性）

不想每次看到告警时，可把服务端证书导入系统信任区。先导出证书（macOS / Linux 自带 `openssl`）：

```bash
openssl s_client -connect 192.0.2.10:443 </dev/null 2>/dev/null \
  | openssl x509 -outform PEM > lmonitorserver.crt
```

| 系统 | 导入步骤 |
|---|---|
| macOS | 双击 `lmonitorserver.crt` 导入「钥匙串访问」→ 找到该证书 → 右键「显示简介」→「信任」→「使用此证书时」选「始终信任」 |
| Windows | `Win+R` 输入 `certmgr.msc` →「受信任的根证书颁发机构」→「所有任务」→「导入」→ 选择 `lmonitorserver.crt` |
| Linux（Firefox） | 设置 → 隐私与安全 → 证书 →「查看证书」→「证书颁发机构」→「导入」，勾选「信任由此 CA 标识的网站」 |

导入后重启浏览器生效。只有本机需要导入，探针机器不需要（探针本身跳过证书校验）。

---

## 2. 登录与账号

### 2.1 初始管理员账号

| 项 | 说明 |
|---|---|
| 用户名 | `admin` |
| 密码 | 部署时由命令行工具 `create-admin` 随机生成（16 位字母数字），仅在命令输出中显示一次 |
| 获取方式 | 向部署人员索取；本手册与任何页面均不保存、不回显明文密码 |

若密码遗失，按下节重置，不要尝试猜密码（连续失败会锁定账号）。

### 2.2 登录

1. 打开 `https://192.0.2.10`，未登录会自动跳到登录页。
2. 输入账号、密码，点击「登录」。
3. 登录成功后进入实时看板，顶栏右侧显示当前账号。

| 现象 | 原因 |
|---|---|
| 提示「账号或密码错误」 | 账号不存在或密码错误（系统不区分两者，避免泄露账号是否存在） |
| 提示「尝试次数过多，请 10 分钟后再试」 | 同一账号连续 5 次密码错误，锁定 10 分钟 |
| 使用中突然回到登录页 | 会话过期（默认 12 小时）或浏览器 Cookie 被清除，重新登录即可 |

### 2.3 修改密码

当前版本页面未提供改密按钮，使用接口修改（需要已登录的会话 Cookie）：

```bash
# 1) 登录并保存会话 Cookie
curl -sk -c /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<当前密码>"}' \
  https://192.0.2.10/api/auth/login

# 2) 修改密码（新密码至少 8 位）
curl -sk -b /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' \
  -d '{"old_password":"<当前密码>","new_password":"<新密码>"}' \
  https://192.0.2.10/api/auth/password
```

返回 `{"ok":true}` 即成功。原密码不正确返回 `400`「原密码不正确」。

### 2.4 忘记密码：管理员重置

在服务端执行（需要登录服务端的 SSH 权限）：

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli set-password --username admin --password <新密码>'
```

执行成功输出「密码已重置：admin」。该命令同时清零失败次数并解除锁定。

注意：重置密码不会吊销已签发的会话 —— 已登录的浏览器在 Cookie 到期前（最长 12 小时）仍可继续使用；需要立即失效时，让对应浏览器退出登录，或等待会话过期。

### 2.5 退出登录

点击顶栏「退出登录」，会清除会话 Cookie 并跳回登录页。

---

## 3. 实时看板

### 3.1 页面布局

| 区域 | 内容 |
|---|---|
| 顶栏 | 当前账号、「帮助」、 「历史查询」、「服务器管理」（新窗口打开）、「退出登录」 |
| 左侧卡片区 | 单列纵向排列，每台服务器一张精简卡片；区头显示「共 N 台 · 在线 M」 |
| 中间分隔条 | 可按住左右拖动调整左右宽度（左栏 200–480px），宽度自动记忆；双击复位 |
| 右侧详情区 | 未选择时显示「尚未选择服务器」；点击左侧卡片后展示单机详情（四项指标、心跳曲线、Top5 进程） |

### 3.2 卡片内容

| 元素 | 说明 |
|---|---|
| 名称 / 状态徽标 | 名称过长省略，悬停显示「名称（IP）」 |
| IP / 类型 | IPv4 与类型（OpenEuler、Ubuntu、CentOS、macOS、Windows、Android、鸿蒙） |
| 心跳指示灯 | 圆形小灯：**在线时每 1 秒在绿色与白色之间交替闪烁**（与 1 秒心跳探测同频）；离线、密钥未配置、未接入探针为常亮灰，鼠标悬停显示原因 |
| 左侧竖条 | 颜色与状态一致，便于快速扫视 |

> 卡片**不再显示 CPU / 内存 / 上下行速率**，这些指标统一在右侧详情区查看。

卡片按服务器 id 升序排列（较早登记的在前）。点击卡片即选中，卡片高亮，右侧加载详情；按 `Esc` 或点击详情右上角 `✕` 取消选中。

### 3.3 四种状态徽标的判定规则

状态是服务端每次查询时实时计算的，不写入数据库：

| 徽标 | 状态值 | 判定规则（按优先级从上到下） |
|---|---|---|
| 未接入探针 | `not_instrumented` | 类型为 `harmonyos`（鸿蒙）或 `android`（本期仅登记，不采集） |
| 密钥未配置 | `no_key` | 非上述类型，且从未生成过密钥 |
| 在线 | `online` | 最近一次成功上报距今 ≤ 15 秒 |
| 离线 | `offline` | 其余情况，包括从未上报过、或超过 15 秒未上报 |

说明：在线只表示"15 秒内收到过上报"。若状态已为在线但服务端暂无可展示的指标样本，卡片会显示「等待数据…」。

### 3.4 关键指标

| 指标 | 看板位置 | 展示格式 |
|---|---|---|
| CPU 使用率 | 卡片 `CPU`、详情「CPU 使用率」 | 百分比，保留 1 位小数，附进度条（≥85% 变黄色） |
| 内存 | 卡片 `MEM`、详情「内存 used / total」 | 已用 / 总量，自动换算 G / M，附进度条 |
| 网速下行 | 卡片 `↓`、详情「接收 ↓」 | kb/s 起步，自动换算 Mb/s、Gb/s |
| 网速上行 | 卡片 `↑`、详情「发送 ↑」 | 同上 |
| 开机时长 | 详情信息行「已运行 …」 | 天 / 小时 / 分 |

详情信息行还会显示 CPU 核数、1/5/15 分钟负载、最后上报的相对时间（如「最后上报 3 秒前」）。

### 3.5 单机详情

点击任意卡片后，右侧展示：

1. 头部：名称、IP、类型、状态徽标、关闭按钮。
2. 主机信息：探针自报的 hostname、操作系统、内核版本；探针尚未上报时显示「探针静态信息尚未上报」。
3. 四块指标：CPU 使用率、内存 used / total、接收 ↓、发送 ↑。
4. 实时心跳曲线。
5. 网络吞吐双折线（上行/下行）。
6. 扩展信息：主机名、操作系统、内核、CPU 架构、CPU 型号、CPU 厂家；探针未采集到的项显示 `—`。
7. Top 5 进程表。

详情区在 1366×768 下无需滚动即可看到以上全部内容（含 Top5 五行）。

### 3.5.1 网络吞吐双折线

| 项 | 说明 |
|---|---|
| 曲线 | 同一张图内两条线：下行 ↓ 青色、上行 ↑ 紫色，带图例与右侧最新值 |
| 数据 | 打开详情时先取最近 10 分钟历史数据打底，之后按 2 秒轮询增量追加（按上报时间戳去重） |
| 可视范围 | 最近 5 分钟，横向滚动 |
| 空态 | 无数据时显示「暂无网络数据…」，不报错 |

### 3.5.2 扩展信息

| 字段 | 来源 | 取不到时 |
|---|---|---|
| 主机名 / 操作系统 / 内核 | 探针每次上报 | 显示 `—` |
| CPU 架构 | Linux/macOS 的 `machine()`、Windows 的 `PROCESSOR_ARCHITECTURE` | 显示 `—` |
| CPU 型号 | Linux `/proc/cpuinfo`（ARM 内核 ID 会映射为 Cortex-A53 等名称）、macOS `machdep.cpu.brand_string`、Windows `Win32_Processor.Name` | 显示 `—` |
| CPU 厂家 | Linux `vendor_id`/`CPU implementer`、macOS `machdep.cpu.vendor`、Windows `Win32_Processor.Manufacturer`，统一归一化为 Intel/AMD/Apple/ARM 等 | 显示 `—` |

> 若目标机安装的是旧版探针，这三项可能在升级前一直为空；重跑一次安装命令即可上报。

### 3.6 心跳曲线

| 项 | 说明 |
|---|---|
| 探测方式 | 每秒请求一次轻量接口 `/api/live/{id}/pulse`，只返回服务端时间、最后上报时间、是否在线 |
| 可视范围 | 最近 12 秒，横向滚动，标注「1 秒/格」 |
| 颜色 | 在线绿色、离线红色 |
| 文本 | 在线「在线 · 最后上报 x 秒前」；离线「离线 · 最后上报 x 秒前」或「离线 · 从未上报」 |

心跳曲线反映的是"服务端是否按时收到上报"，不是服务器 ping 时延。

### 3.7 Top 5 进程

| 列 | 说明 |
|---|---|
| PID | 进程号 |
| 名称 | 进程名，悬停可看完整命令行与进程状态 |
| CPU% / MEM% | 该进程占用，1 位小数 |
| 用户 | 运行用户 |

进程按 CPU 降序取前 5 条；探针未上报进程时显示「暂无进程数据（探针未上报）」。

### 3.8 刷新节奏

| 数据 | 接口 | 节奏 |
|---|---|---|
| 全部服务器卡片 | `GET /api/live` | 每 2 秒 |
| 当前选中服务器详情 + Top5 | `GET /api/live/{id}` | 每 2 秒 |
| 心跳 | `GET /api/live/{id}/pulse` | 每 1 秒 |
| 历史曲线 | `GET /api/history/{id}` | 手动点击「查询」 |
| 任务健康（历史页） | `GET /api/jobs/status` | 每 60 秒（也可手动刷新） |

页面不整页刷新，只做局部更新。

### 3.9 连接异常与空状态

| 现象 | 说明 |
|---|---|
| 顶部出现红色提示条「实时数据获取失败：…，正在重试…」 | 服务端或网络异常，页面自动重试，恢复后提示条消失 |
| 卡片区显示「实时接口连接失败，正在自动重试…」 | 首次加载就失败，未拿到任何快照 |
| 卡片区显示「暂无服务器」+「前往添加服务器」 | 还没有登记任何服务器，按钮会在新窗口打开服务器管理页 |
| 详情某台服务器显示「指标刷新失败：…」 | 单台查询失败（如该服务器刚被删除会直接取消选中） |

---

## 4. 服务器管理

入口：实时看板顶栏「服务器管理」，在新窗口打开 `/servers`；也可以在地址栏直接访问。

### 4.1 列表字段

| 列 | 说明 |
|---|---|
| 名称 | 服务器名 |
| IP | IPv4 地址 |
| 类型 | OpenEuler / Ubuntu / macOS / 鸿蒙 |
| 功能描述 | 用途说明，过长省略，悬停显示全文 |
| 探针状态 | 在线 / 离线 / 未接入探针 / 密钥未配置（判定同 3.3） |
| 最后上报 | 相对时间（秒/分钟/小时/天前），悬停显示绝对时间；从未上报显示 `—` |
| 密钥指纹 | 密钥前 6 位 + `…`；无密钥显示 `—` |
| 操作 | 编辑 / 轮换密钥（鸿蒙无此项） / 删除 |

列表按登记顺序倒序排列，最新登记的排在最上面。

### 4.2 新增服务器

点击右上角「新增服务器」，填写表单：

| 字段 | 必填 | 规则 |
|---|---|---|
| 名称 | 是 | ≤ 50 字 |
| IP | 是 | 四段式 IPv4，0-255，不允许前导 0、简写、带端口；全局唯一 |
| 类型 | 是 | `openeuler` / `ubuntu` / `macos` / `harmonyos` |
| 功能描述 | 否 | ≤ 500 字，表单实时显示字数 |
| 上报端口 | 否 | 1-65535 的整数，默认 443 |

保存成功后：

1. 非鸿蒙类型会弹出「密钥仅显示一次」窗口，同时给出该服务器的安装命令，可点「复制命令」复制到剪贴板。
2. 鸿蒙类型不生成密钥，提示「鸿蒙服务器已登记（本期不接入探针，无密钥）」。

常见报错：

| 提示 | 原因 |
|---|---|
| 该 IP 已存在，请勿重复登记 | IP 已被其他服务器占用（`409`） |
| IP 格式不正确，请填写 0-255 四段式 IPv4 地址 | IP 不合法 |
| 服务器名称不能为空 / 不能超过 50 个字符 | 名称校验失败 |
| 功能描述不能超过 500 个字符 | 描述超长 |
| 上报端口需为 1-65535 的整数 | 端口非法 |

### 4.3 编辑服务器

点击行尾「编辑」，可改名称、IP、类型、功能描述、上报端口，保存后提示「已保存」。

注意：

1. 修改 IP 或类型后，探针侧配置（`/etc/lmonitorserver-probe.conf`）不会自动更新，需要重新生成安装命令并在目标机重新部署。
2. 修改 IP 后，探针的 `SERVER` 地址、nginx 证书 SAN、DNS 记录可能都要同步调整。
3. 把类型改为鸿蒙后，该服务器显示「未接入探针」，不再提供轮换密钥按钮。

### 4.4 删除服务器

点击行尾「删除」，弹窗会显示「确认删除 名称（IP）？」并提示数据一并清除，点「确认删除」后立即执行：

| 清理内容 | 说明 |
|---|---|
| 服务器记录 | `servers` 表 |
| 原始指标 | `metrics_raw` |
| 分钟聚合 | `metrics_agg` |
| 进程快照 | `procs_raw` |
| 心跳记录 | `heartbeats` |
| 探针静态信息 | `server_meta` |

删除在同一事务内完成，不可恢复；目标机上的探针进程不会自动停止，需自行卸载（见 5.6）。

### 4.5 筛选与分页

| 控件 | 用法 |
|---|---|
| 搜索框 | 按名称或 IP 模糊搜索，输入后按 `Enter` 触发 |
| 类型下拉 | 全部类型 / OpenEuler / Ubuntu / macOS / 鸿蒙，选择即查询 |
| 状态下拉 | 全部状态 / 在线 / 离线 / 未接入探针 / 密钥未配置，选择即查询 |
| 分页 | 每页 20 条，显示「第 X 页 / 共 N 条」，用「上一页」「下一页」翻页 |

删掉末页最后一条时，列表会自动回到上一页。筛选与分页由服务端完成，翻页不会丢失筛选条件。

---

## 5. 密钥与安装

### 5.1 密钥规则

| 项 | 说明 |
|---|---|
| 长度 | 48 位十六进制（24 字节随机） |
| 存储 | 服务端只存 `SHA-256(密钥)` 与 6 位指纹，不存明文 |
| 展示 | 只在「新增服务器」和「轮换密钥」的弹窗中出现一次；关闭弹窗或刷新页面后无法再次查看 |
| 丢失处理 | 无法找回，只能「轮换密钥」生成新的 |
| 传输方式 | 探针通过请求头 `X-Probe-Key` 携带，不出现在 URL 中 |

### 5.2 一键复制安装命令

新增或轮换密钥后，弹窗内会显示密钥与安装命令：

- 点「复制命令」复制到剪贴板（失败时提示「复制失败，请手动选中命令复制」）。
- 点「我已保存」关闭；密钥弹窗不支持点遮罩或按 `Esc` 关闭，避免误触丢失。
- 命令形式（示例密钥用占位符，请以页面实际生成的为准）：

```bash
# Linux（OpenEuler / Ubuntu）
curl -fsSk https://192.0.2.10/install/linux.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://192.0.2.10 --key <PROBE_KEY>

# macOS
curl -fsSk https://192.0.2.10/install/macos.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://192.0.2.10 --key <PROBE_KEY>
```

### 5.3 Linux 安装步骤（OpenEuler / Ubuntu）

1. 把安装命令粘贴到目标机执行（必须 `sudo`，脚本会检查 root）。
2. 脚本动作（幂等，可重复执行）：

| 动作 | 细节 |
|---|---|
| 停止旧服务 | `systemctl stop lmonitorserver-probe`（失败忽略） |
| 安装探针 | `/opt/lmonitorserver-probe/lmonitorserver-probe.py`（权限 0755） |
| 写配置 | `/etc/lmonitorserver-probe.conf`，权限 `600`，属主 `root:root` |
| 注册服务 | `/etc/systemd/system/lmonitorserver-probe.service`，`Restart=always`、`RestartSec=5` |
| 启动 | `systemctl daemon-reload && systemctl enable lmonitorserver-probe && systemctl start lmonitorserver-probe` |

3. 目标机验证：

```bash
systemctl status lmonitorserver-probe
journalctl -u lmonitorserver-probe -f
```

正常日志示例：`探针启动：server=https://192.0.2.10 interval=5s ...`，之后每 5 分钟最多一行「上报成功」。

4. 服务端验证：看板该服务器 10 秒内变为「在线」，卡片出现 CPU / 内存 / 上下行数值。

### 5.4 macOS 安装步骤

| 步骤 | 命令 / 说明 |
|---|---|
| 1. 安装命令行工具（提供 `/usr/bin/python3`） | `xcode-select --install` |
| 2. 执行安装命令 | 使用 5.2 节 macOS 那条命令，必须 `sudo` |
| 3. 安装位置 | 探针 `/usr/local/bin/lmonitorserver-probe/lmonitorserver-probe.py`；配置 `/etc/lmonitorserver-probe.conf`（600，`root:wheel`）；守护配置 `/Library/LaunchDaemons/com.lmonitorserver.probe.plist` |
| 4. 日志 | `/var/log/lmonitorserver-probe.log` |
| 5. 查看状态 | `sudo launchctl print system/com.lmonitorserver.probe` |
| 6. 跟踪日志 | `tail -f /var/log/lmonitorserver-probe.log` |
| 7. 重启探针 | `sudo launchctl kickstart -k system/com.lmonitorserver.probe` |

macOS 守护进程使用 `RunAtLoad=true`、`KeepAlive=true`，开机自启、异常退出自动拉起。

### 5.5 Windows 安装步骤（Win7 / 10 / 11、Server 2016+）

| 步骤 | 命令 / 说明 |
|---|---|
| 1. 打开管理员 PowerShell | 开始菜单搜索 PowerShell → 右键「以管理员身份运行」 |
| 2. 执行安装命令 | 使用 5.2 节 Windows 那条命令（`powershell -NoProfile -ExecutionPolicy Bypass -Command ...`） |
| 3. 安装位置 | 探针 `C:\ProgramData\LMonitorServer\lmonitorserver-probe.ps1`；配置 `C:\ProgramData\LMonitorServer\probe.conf`（仅 SYSTEM 与 Administrators 可读）；日志 `C:\ProgramData\LMonitorServer\probe.log` |
| 4. 守护方式 | 计划任务 `LMonitorServerProbe`（`/SC ONSTART`、SYSTEM 最高权限、常驻循环，开机自启、异常由任务计划重启） |
| 5. 查看状态 | `schtasks /Query /TN LMonitorServerProbe /V /FO LIST` |
| 6. 跟踪日志 | `Get-Content C:\ProgramData\LMonitorServer\probe.log -Wait -Tail 20` |
| 7. 手动重启 | `schtasks /End /TN LMonitorServerProbe; schtasks /Run /TN LMonitorServerProbe` |

说明：计划任务命令行**不含密钥**，密钥从 `probe.conf` 读取，避免被 `schtasks /Query /V` 看到；Windows 无 loadavg，卡片详情中的 load 为队列长度与 CPU% 的估算值。

### 5.6 手工修改探针配置

安装脚本生成的配置可直接编辑（修改后重启探针生效）：

```bash
sudo cat /etc/lmonitorserver-probe.conf
# 内容形如：
# SERVER='https://192.0.2.10'
# KEY='<PROBE_KEY>'
# INTERVAL='5'
```

修改后：

- Linux：`sudo systemctl restart lmonitorserver-probe`
- macOS：`sudo launchctl kickstart -k system/com.lmonitorserver.probe`
- Windows：`schtasks /End /TN LMonitorServerProbe; schtasks /Run /TN LMonitorServerProbe`

配置含密钥，权限保持 `600`，不要拷进代码仓库或聊天工具。

### 5.7 轮换密钥与卸载探针

**轮换密钥**（Linux / macOS / Windows 服务器）：

1. 在服务器管理页点击行尾「轮换密钥」。
2. 弹窗显示新密钥与新安装命令；旧密钥**立即失效**，仍在用旧密钥的探针会收到 `401`，看板 15 秒后转为离线。
3. 在目标机重新执行新安装命令（或手工改 `/etc/lmonitorserver-probe.conf` 的 `KEY` 后重启探针）。

**卸载探针**（脚本输出中的推荐命令）：

```bash
# Linux
sudo systemctl disable --now lmonitorserver-probe \
  && sudo rm -f /etc/systemd/system/lmonitorserver-probe.service /etc/lmonitorserver-probe.conf \
  && sudo rm -rf /opt/lmonitorserver-probe

# macOS
sudo launchctl bootout system/com.lmonitorserver.probe
sudo rm -f /Library/LaunchDaemons/com.lmonitorserver.probe.plist /etc/lmonitorserver-probe.conf /var/log/lmonitorserver-probe.log
sudo rm -rf /usr/local/bin/lmonitorserver-probe

# Windows（管理员 PowerShell）
schtasks /End /TN LMonitorServerProbe; schtasks /Delete /TN LMonitorServerProbe /F
Remove-Item -Recurse -Force C:\ProgramData\LMonitorServer
```

### 5.8 Android 与鸿蒙类型

Android 与鸿蒙本期只登记信息，不接入探针：不生成密钥、不提供安装命令、不提供轮换密钥，状态固定为「未接入探针」，也不参与离线判定。Android 探针在后续版本提供。

---

## 6. 历史查询

### 6.1 入口与默认行为

看板顶栏「历史查询」进入 `/history`。页面默认：

- 时间范围：最近 1 小时；
- 指标：CPU%；
- 服务器：自动选中下拉第一台并立即查询；
- 进程回溯：默认查询结束时刻。

### 6.2 查询条件

| 条件 | 说明 |
|---|---|
| 服务器 | 下拉选择，显示「名称（IP）」；默认按登记倒序，最多列出 100 台 |
| 指标 | CPU% / 内存% / 下行 kb/s / 上行 kb/s / 心跳 |
| 快捷范围 | 最近 1 小时 / 6 小时 / 24 小时 / 7 天，点击即查询 |
| 自定义范围 | 「开始」「结束」两个 `datetime-local` 输入框，按浏览器本地时区、分钟精度；改完点「查询」或按 `Enter` |

切换指标、切换快捷范围、切换服务器都会立即重新查询。

输入校验（错误显示在筛选条右侧）：

| 提示 | 原因 |
|---|---|
| 请填写完整的开始与结束时间 | 有一个时间框为空 |
| 时间格式不正确 | 浏览器返回值无法解析 |
| 开始时间必须早于结束时间 | `from >= to` |
| 查询跨度不能超过 90 天 | 单次跨度超过 90 天 |

### 6.3 数据源与粒度

| 数据源 | 何时使用 | 粒度 | 保留期 |
|---|---|---|---|
| 原始数据（`原始数据` 徽标） | 查询结束时间落在最近 7 天内 | 5 秒采样，图表按桶取均值 | 7 天 |
| 聚合数据（`聚合数据` 徽标） | 结束时间早于最近 7 天 | 分钟级聚合（均值/极值） | 90 天 |

降采样规则：桶宽 = `max(5 秒, 向上取整(查询跨度 / 600))`，即一张图约 600 个点；点数超过 1200 时自动加倍桶宽重算。图表标题旁会显示「粒度 x 分钟 / x 秒 · 单位 …」。

心跳特殊说明：心跳只有原始数据、没有聚合表。查询心跳且结束时间早于 7 天前时，会提示「心跳仅保留最近 7 天原始数据且无聚合，该时间段无数据」。

指标单位：

| 指标 | 单位 |
|---|---|
| CPU / 内存 | `%` |
| 下行 / 上行 | `kb/s`（展示时自动换算 Mb/s、Gb/s） |
| 心跳 | `次/桶`（该桶内收到多少次上报，0 表示该时段无上报） |

### 6.4 图表与悬停

| 项 | 说明 |
|---|---|
| CPU / 内存 | 折线 + 面积，Y 轴固定 0-100% |
| 上下行 | 折线，Y 轴按数据最大值自适应 |
| 心跳 | 柱状图；0 值画红色短柱，明确标出该时段无上报（离线） |
| 悬停 | 鼠标移入显示该点时间与数值；心跳为 0 时额外提示「该时段无上报（离线）」 |
| 断点 | 相邻点间隔超过 3 个桶宽时不连线，避免把离线空洞画成直线 |

### 6.5 统计摘要

图表下方 6 个格子：最新值、最大值、最小值、平均值、数据点数、数据源（如「原始 · 5 秒」）。

### 6.6 进程回溯

| 项 | 说明 |
|---|---|
| 默认时间点 | 当前查询的结束时间 |
| 自定义 | 修改「进程回溯」右上角时间框，点「查看」或按 `Enter` |
| 取数规则 | 取该时刻之前（含）最近一批进程快照；若该批距目标时刻超过 60 秒，视为无数据 |
| 展示 | 按 CPU 降序取 Top5：PID、进程名（悬停看命令行/状态）、CPU%、MEM%、用户 |
| 无数据提示 | 「该时刻前后 60 秒内无进程上报」 |

进程快照同样只保留 7 天，超过 7 天的时间点查不到进程。

### 6.7 任务健康

页面底部「任务健康」展示三个后台任务：

| 任务 | 周期 | 作用 |
|---|---|---|
| 分钟聚合 | 每 60 秒 | 把上一完整分钟的原始数据写入聚合表（幂等，可重复执行） |
| 保留清理 | 每 1 小时 | 删除 7 天前的原始/进程/心跳数据、90 天前的聚合数据（每批 5000 行） |
| 数据备份 | 每 24 小时 | 在线备份数据库到 `/opt/lmonitorserver/backup/`，保留最近 7 份 |

每张卡显示：运行次数、上次成功（相对时间，悬停看绝对时间）、异常信息（出现异常时卡片变红）。数据每 60 秒自动刷新，也可点「刷新」。

任务状态保存在服务进程内存中，**服务重启后计数归零**；「上次成功 从未」出现在刚重启后属于正常现象。

### 6.8 历史页已知限制

1. 服务器下拉最多加载 100 台（按登记倒序）；超过时更早登记的服务器无法在该下拉中选择。
2. 心跳无聚合，超过 7 天不可查。
3. 单次查询跨度上限 90 天，与聚合数据保留期一致。

---

## 7. 常见问题排查

### 7.1 速查表

| 现象 | 最可能原因 | 处理入口 |
|---|---|---|
| 探针日志不断出现 `HTTP 401` | 密钥错误、被轮换、服务器被删除 | 见 7.2 |
| 浏览器提示证书不受信任 | 自签证书 | 见 1.2 / 1.3 |
| 看板一直显示「离线」 | 探针未启动 / 网络不通 / 密钥 401 | 见 7.3、7.2 |
| 状态「在线」但卡片显示「等待数据…」 | 在线判定已成立但尚无指标样本 | 见 7.4 |
| 服务器曾在线，之后一直不恢复 | 探针停止、目标机断网、服务端异常 | 见 7.5 |
| 页面时间与预期差 8 小时 | 浏览器/服务器时区不一致 | 见 7.6 |
| 探针日志出现 `HTTP 429` | 同一台服务器 1 秒内重复上报 | 见 7.7 |
| 探针日志出现 `HTTP 413` | 上报体超过 1MB | 见 7.8 |

### 7.2 探针 401

`401` 表示请求头 `X-Probe-Key` 缺失或与服务端记录不匹配，服务端不会写入任何数据。

```bash
# Linux：查看最近的失败原因
journalctl -u lmonitorserver-probe -n 20 --no-pager

# macOS：查看日志尾部
tail -n 20 /var/log/lmonitorserver-probe.log
```

排查顺序：

1. 确认服务器管理页中该行仍存在，且密钥指纹与目标机配置一致（指纹只有前 6 位，用于粗对）。
2. 是否刚执行过「轮换密钥」：旧密钥立即失效，必须在目标机用新命令重装（或改配置后重启）。
3. 确认密钥完整复制（48 位十六进制），没有截断、没有多余空格或引号。
4. 确认请求头而不是 URL 携带密钥（安装脚本已处理，手工调试时不要拼到 URL 上）。
5. 以上都正常仍 401：直接点「轮换密钥」，用新命令重装探针。

### 7.3 探针服务未启动

```bash
# Linux
systemctl status lmonitorserver-probe
sudo systemctl restart lmonitorserver-probe
journalctl -u lmonitorserver-probe -f

# macOS
sudo launchctl print system/com.lmonitorserver.probe
sudo launchctl kickstart -k system/com.lmonitorserver.probe
tail -f /var/log/lmonitorserver-probe.log
```

若服务不存在（被卸载或安装未完成），重新执行安装命令即可；脚本是幂等的，会覆盖配置与服务单元。

### 7.4 看板显示「等待数据」

含义：状态判定为在线（15 秒内收到过上报），但该服务器还没有可展示的指标样本。处理：

1. 目标机 `journalctl -u lmonitorserver-probe -f` 是否每 5 秒有采集、是否出现「上报失败」。
2. 确认服务器类型不是鸿蒙（鸿蒙永远不采集）。
3. 等 2 秒刷新周期；仍无数据则按 7.2 排除 401、按 7.3 排除服务未启动。

### 7.5 离线状态不恢复

判定规则是"最近一次成功上报距今 ≤ 15 秒"。长时间不恢复时依次检查：

| 检查项 | 命令 / 位置 |
|---|---|
| 探针进程是否在跑 | `systemctl status lmonitorserver-probe` / `sudo launchctl print system/com.lmonitorserver.probe` |
| 目标机到服务端 443 是否通 | 目标机执行 `curl -fsSk https://192.0.2.10/api/health` |
| 是否被服务端拒绝 | 探针日志中的 `HTTP 4xx` 明细 |
| 服务端自身是否正常 | 服务端执行 `curl -sk https://127.0.0.1/api/health` |
| 最后上报时间 | 服务器管理页「最后上报」列，悬停看绝对时间 |

### 7.6 时间显示不对（时区）

| 事实 | 说明 |
|---|---|
| 数据时间戳 | 全部为 Unix 秒，由服务端落库，与探针本机时钟无关 |
| 页面显示 | 看板相对时间、历史曲线 X 轴、历史时间输入框，都按**浏览器所在系统时区**渲染 |
| 备份文件名 | 按**服务器本地日期**生成（`lmonitorserver-YYYYMMDD.db`） |

因此"显示差 8 小时"通常是浏览器系统时区不是 `Asia/Shanghai`；修改系统时区后刷新页面即可。服务端时区可用下面命令确认（影响日志时间与备份文件名）：

```bash
timedatectl
```

### 7.7 探针日志出现 HTTP 429

`429` 表示同一台服务器距上次成功写入不足 1 秒被拒。正常 5 秒周期不会触发，出现时通常是：

1. 同一台机器装了两份探针（例如先手工前台运行过，又启了 systemd/launchd 服务）；
2. 脚本或定时任务重复触发了探针。

处理：只保留一个探针实例，`systemctl status lmonitorserver-probe` / `sudo launchctl print system/com.lmonitorserver.probe` 确认只有一个；必要时卸载后按 5.3 / 5.4 重装。

### 7.8 探针日志出现 HTTP 413

上报体超过 1MB 被拒（nginx 与应用层都限制 1MB）。常见于进程命令行极长（如带大段参数）导致 `procs` 字段膨胀。处理：在目标机排查 Top5 进程中是否存在异常超长命令行，修正或结束该进程后重启探针；恢复正常上报后告警自然消失。

---

## 8. 术语速查

| 术语 | 含义 |
|---|---|
| 探针（Probe） | 部署在被监控服务器上的采集程序，每 5 秒主动上报一次 |
| 上报（Ingest） | 探针向 `POST /api/ingest` 提交指标，请求头 `X-Probe-Key` 鉴权 |
| 在线窗口 | 15 秒（3 个采样周期），超过即判离线 |
| 原始数据 | 5 秒粒度指标，保留 7 天 |
| 聚合数据 | 分钟级均值/极值，保留 90 天 |
| 心跳 | 每次成功上报对应一条心跳记录，用于判断上报是否连续 |
| 密钥指纹 | 密钥前 6 位，仅用于人工比对，不能用于上报 |
