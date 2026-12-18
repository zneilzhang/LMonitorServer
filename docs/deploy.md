# LMonitorServer 部署与运维手册

适用版本：LMonitorServer v0.1.0　更新日期：2026-12-11
读者：系统管理员 / 运维人员
适用环境：euler-pc（openEuler 24.03 LTS-SP3，8 核 Cortex-A53 / 16GB，IP `192.0.2.10`）

> 约定：文中 `<...>`（如 `<新密码>`、`<管理员密码>`）均为占位符，执行时替换为实际值；任何真实密码、密钥不得写入本文件或提交到仓库。

---

## 1. 环境要求

| 项 | 要求 | 说明 |
|---|---|---|
| 操作系统 | openEuler 24.03 LTS-SP3 | 服务端固定为该发行版 |
| Python | 3.11.x | venv 解释器，探针侧另需 `python3` |
| Web 服务器 | nginx | TLS 终止、443 反代、静态缓存、上报限流 |
| 数据库 | SQLite（Python 内置） | 单机文件库，WAL 模式，无需额外安装数据库服务 |
| 应用服务 | systemd 单元 `lmonitorserver.service` | 用户/组 `lmonitorserver`，`Restart=always` |
| 端口 | 对外 443（及内网 22），应用仅 `127.0.0.1:8080` | 不直接暴露 8080 |
| 磁盘 | `/opt/lmonitorserver` 预留 ≥ 5GB | 原始数据 7 天 + 聚合 90 天 + 7 份备份 |
| 证书 | 自签，SAN 含 `192.0.2.10` 与主机名 | 无公网域名 |

依赖包（服务端）：

```bash
sudo dnf install -y nginx python3 python3-pip
python3 -V          # 期望 Python 3.11.x；若默认版本更低，用 python3.11 建 venv
```

部署时直连 PyPI 会超时，依赖安装统一使用清华镜像：

```
-i https://pypi.tuna.tsinghua.edu.cn/simple
```

---

## 2. 目录结构与运行身份

```
/opt/lmonitorserver/
├── app/                 # FastAPI 应用（含 static 前端，必须整体拷贝）
│   ├── main.py  auth.py  db.py  cli.py  ingest.py  live.py
│   ├── servers.py  history.py  jobs.py  security.py
│   └── static/          # login/index/servers/history + app.css/dashboard.js/history.js
├── probes/
│   ├── linux/           # install.sh + lmonitorserver-probe.py
│   └── macos/           # install.sh + lmonitorserver-probe.py
├── data/
│   ├── lmonitorserver.db         # SQLite 主库（WAL，运行时会伴随 -wal / -shm）
│   └── secret.key       # 会话签名密钥，首次登录签发会话时自动生成，权限 600
├── logs/
│   └── jobs.log         # 聚合/清理/备份任务日志（应用运行日志走 journald）
├── backup/
│   ├── lmonitorserver-YYYYMMDD.db          # 每日自动备份，保留 7 份
│   └── legacy-YYYYMMDD-HHMM.tar.gz # 旧系统备份（历史遗留，非本系统生成）
└── venv/                # Python 3.11 虚拟环境（fastapi / uvicorn）
```

| 项 | 值 |
|---|---|
| 运行身份 | 系统用户 `lmonitorserver`、组 `lmonitorserver`（无登录 shell） |
| 代码属主 | `lmonitorserver:lmonitorserver` |
| 主库 | `/opt/lmonitorserver/data/lmonitorserver.db` |
| 探针下载源目录 | `/opt/lmonitorserver/probes`（`/install/*` 只暴露 4 个白名单文件） |
| 任务日志 | `/opt/lmonitorserver/logs/jobs.log` |
| 备份目录 | `/opt/lmonitorserver/backup` |

应用支持的环境变量（systemd 单元已设置前两项，其余有默认值）：

| 变量 | 默认值 | 用途 |
|---|---|---|
| `LMONITORSERVER_DB` | `/opt/lmonitorserver/data/lmonitorserver.db` | 数据库路径 |
| `LMONITORSERVER_SECRET` | `/opt/lmonitorserver/data/secret.key` | 会话签名密钥文件 |
| `LMONITORSERVER_BACKUP_DIR` | `/opt/lmonitorserver/backup` | 备份目录 |
| `LMONITORSERVER_JOBS_LOG` | `/opt/lmonitorserver/logs/jobs.log` | 任务日志路径 |
| `LMONITORSERVER_PROBES` | `/opt/lmonitorserver/probes` | 探针安装文件目录 |

---

## 3. 首次部署

按 3.1 → 3.9 顺序执行。所有命令在服务端以具备 sudo 权限的账号运行，默认当前目录为仓库根目录（即包含 `lmonitorserver/` 的目录）；3.2 中的 `cd lmonitorserver` 仅作用于该代码块。

### 3.1 系统用户与目录

```bash
sudo useradd --system --user-group --no-create-home --shell /sbin/nologin lmonitorserver
sudo install -d -o lmonitorserver -g lmonitorserver -m 0750 /opt/lmonitorserver
sudo install -d -o lmonitorserver -g lmonitorserver -m 0750 /opt/lmonitorserver/{app,probes,data,logs,backup}
```

### 3.2 代码落地

在包含 `lmonitorserver/` 仓库的目录执行（`app/.` 会连同 `static/` 一起拷贝）：

```bash
cd lmonitorserver
sudo cp -a app/. /opt/lmonitorserver/app/
sudo cp -a probes/. /opt/lmonitorserver/probes/
sudo chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/app /opt/lmonitorserver/probes
```

确认关键文件存在：

```bash
ls /opt/lmonitorserver/app/main.py /opt/lmonitorserver/app/static/index.html \
   /opt/lmonitorserver/probes/linux/install.sh /opt/lmonitorserver/probes/macos/install.sh
```

### 3.3 虚拟环境与依赖

```bash
sudo -u lmonitorserver python3 -m venv /opt/lmonitorserver/venv
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/pip install --upgrade pip \
  -i https://pypi.tuna.tsinghua.edu.cn/simple
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/pip install \
  -i https://pypi.tuna.tsinghua.edu.cn/simple \
  fastapi==0.167.0 uvicorn==0.56.0
```

验证：

```bash
/opt/lmonitorserver/venv/bin/python -V
/opt/lmonitorserver/venv/bin/python -c "import fastapi, uvicorn; print(fastapi.__version__, uvicorn.__version__)"
```

### 3.4 初始化数据库

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli init-db'
```

输出「数据库已初始化」。该命令幂等，建表语句均为 `CREATE TABLE IF NOT EXISTS`，重复执行不破坏数据。

执行后确认库文件与表：

```bash
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/python -c "import sqlite3; c=sqlite3.connect('/opt/lmonitorserver/data/lmonitorserver.db'); print([r[0] for r in c.execute(\"select name from sqlite_master where type='table' order by name\")])"
```

预期包含：`heartbeats、metrics_agg、metrics_raw、procs_raw、server_meta、servers、settings、users`。

### 3.5 创建管理员

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli create-admin --username admin'
```

输出「管理员已创建」，并打印用户名与一次性随机密码（16 位字母数字）。**密码只在这次输出中出现**，请立即存入密码管理器并交付给使用者；本手册不记录任何真实密码。

注意：

1. 同一用户名已存在时会报「用户已存在：admin」，不会覆盖密码；改密用 `set-password`（见 3.5.1）。
2. 加 `--password <明文>` 可指定密码，但会留在 shell 历史中，不建议在共享环境使用。

#### 3.5.1 重置管理员密码

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli set-password --username admin --password <新密码>'
```

同时清零登录失败次数并解除锁定。重置密码不会吊销已签发的会话 Cookie（最长 12 小时自然过期）。

### 3.6 systemd 单元

```bash
sudo cp lmonitorserver/deploy/lmonitorserver.service /etc/systemd/system/lmonitorserver.service
sudo systemctl daemon-reload
sudo systemctl enable --now lmonitorserver
sudo systemctl status lmonitorserver --no-pager
```

单元关键内容（与 `/opt/lmonitorserver` 路径严格对应）：

```ini
[Unit]
Description=LMonitorServer multi-server monitor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=lmonitorserver
Group=lmonitorserver
WorkingDirectory=/opt/lmonitorserver
Environment=LMONITORSERVER_DB=/opt/lmonitorserver/data/lmonitorserver.db
Environment=LMONITORSERVER_SECRET=/opt/lmonitorserver/data/secret.key
ExecStart=/opt/lmonitorserver/venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8080 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=2
Nice=5

[Install]
WantedBy=multi-user.target
```

只看后端是否起来（不经过 nginx）：

```bash
curl -s http://127.0.0.1:8080/api/health
```

预期：`{"ok":true,"time":...,"version":"0.1.0"}`。

### 3.7 自签证书

```bash
sudo install -d -m 0755 /etc/nginx/ssl
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout /etc/nginx/ssl/euler-pc.key \
  -out /etc/nginx/ssl/euler-pc.crt \
  -subj "/CN=euler-pc" \
  -addext "subjectAltName=IP:192.0.2.10,DNS:euler-pc"
sudo chmod 600 /etc/nginx/ssl/euler-pc.key
sudo chmod 644 /etc/nginx/ssl/euler-pc.crt
```

SAN 必须包含 `IP:192.0.2.10`，否则浏览器按 IP 访问时无法建立信任（即使手工例外放行，部分客户端仍会拒绝）。已有旧证书可沿用时，确认路径为 `/etc/nginx/ssl/euler-pc.crt` 与 `.key`。证书需在 nginx 配置检查之前就位。

### 3.8 nginx 站点

仓库 `deploy/nginx.conf` 是一份完整 `nginx.conf`（含 `events`/`http`/443 站点），可直接替换系统配置：

```bash
sudo cp -a /etc/nginx/nginx.conf /etc/nginx/nginx.conf.bak-$(date +%Y%m%d-%H%M%S)
sudo cp lmonitorserver/deploy/nginx.conf /etc/nginx/nginx.conf
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
```

该配置的关键点：

| 配置 | 值 | 作用 |
|---|---|---|
| `listen 443 ssl http2 default_server` | 443 | 唯一对外入口 |
| `listen 80` | 301 → https | 强制跳转 |
| `ssl_certificate` | `/etc/nginx/ssl/euler-pc.crt` | 自签证书 |
| `ssl_protocols` | TLSv1.2 TLSv1.3 | 关闭旧协议 |
| `location /api/ingest` | `limit_req zone=ingest burst=60 nodelay` | 按来源 IP 限流（30 r/s） |
| `client_max_body_size` | `1m` | 与应用层 1MB 上限对齐 |
| `location /assets/` | 反代 + `Cache-Control: max-age=3600` | 静态资源缓存 |
| `location /` | `proxy_pass http://127.0.0.1:8080` | 其余全部反代 |

启用防火墙（仅放行 443 与 22）：

```bash
sudo firewall-cmd --permanent --add-service=https
sudo firewall-cmd --reload
sudo firewall-cmd --list-services
```

设置时区（影响日志时间与备份文件名中的日期）：

```bash
sudo timedatectl set-timezone Asia/Shanghai
timedatectl
```

### 3.9 启动与冒烟验收

```bash
# 1) 健康检查（公开接口）
curl -sk https://127.0.0.1/api/health

# 2) 未登录拦截：页面应 303 跳 /login，接口应 401
curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' https://127.0.0.1/
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1/api/servers

# 3) 探针安装脚本可公开下载（自签需 -k）
curl -fsSk -o /dev/null -w '%{http_code}\n' https://192.0.2.10/install/linux.sh
curl -fsSk -o /dev/null -w '%{http_code}\n' https://192.0.2.10/install/macos.sh
```

登录并验证业务接口：

```bash
curl -sk -c /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<管理员密码>"}' \
  https://127.0.0.1/api/auth/login

curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/servers
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/live
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/jobs/status
```

浏览器打开 `https://192.0.2.10`，登录后进入看板即部署完成。随后在「服务器管理」新增服务器、复制安装命令到目标机执行（见使用手册第 5 节）。

---

## 4. 日常运维

### 4.1 服务启停

```bash
sudo systemctl start lmonitorserver
sudo systemctl stop lmonitorserver
sudo systemctl restart lmonitorserver
sudo systemctl status lmonitorserver --no-pager
```

`Restart=always` + `RestartSec=2`：异常退出 2 秒后自动拉起；`systemctl enable` 已设置开机自启。重启后 10 秒内应恢复接收上报。

### 4.2 日志

| 日志 | 查看命令 | 内容 |
|---|---|---|
| 应用运行日志 | `sudo journalctl -u lmonitorserver -f` | 启动信息、请求异常、未捕获异常（含 traceback） |
| 应用近期日志 | `sudo journalctl -u lmonitorserver -n 100 --no-pager` | 排障常用 |
| 任务日志 | `sudo tail -f /opt/lmonitorserver/logs/jobs.log` | 聚合/清理/备份的异常堆栈，每行带时间戳 |
| nginx 访问日志 | `sudo tail -f /var/log/nginx/access.log` | 含 `/api/ingest` 状态码，可定位 401/429 |
| nginx 错误日志 | `sudo tail -f /var/log/nginx/error.log` | 502、上游超时等 |

`jobs.log` 未内置轮转。文件过大时可先备份再清空（应用以追加方式写，无需重启）：

```bash
sudo cp /opt/lmonitorserver/logs/jobs.log /opt/lmonitorserver/logs/jobs.log.$(date +%Y%m%d)
sudo truncate -s 0 /opt/lmonitorserver/logs/jobs.log
```

### 4.3 健康检查

```bash
# 服务与版本（公开）
curl -sk https://127.0.0.1/api/health

# 监听端口：8080 必须只在 127.0.0.1，443 对外
sudo ss -lntp | grep -E ':(443|8080)\b'

# 后台任务最近状态（需登录 Cookie）
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/jobs/status
```

`/api/health` 返回 `{"ok":true,...}` 只代表进程存活；数据库锁、任务异常要看 `/api/jobs/status` 与 `jobs.log`。

### 4.4 后台任务

| 任务 | 周期 | 首次执行 | 失败表现 |
|---|---|---|---|
| 分钟聚合（`agg`） | 60 秒 | 启动立即执行一次 | 任务健康卡片变红，`jobs.log` 有堆栈 |
| 保留清理（`cleanup`） | 3600 秒 | 启动后 30 秒 | 同上 |
| 每日备份（`backup`） | 86400 秒 | 启动后 60 秒 | 同上 |

任务状态保存在进程内存，重启归零，不落库；`GET /api/jobs/status` 返回 `last_run / last_ok / last_error / runs`。手动触发方式见 5.2 与 7.5。

### 4.5 探针侧巡检

```bash
# Linux 目标机
systemctl status lmonitorserver-probe --no-pager
journalctl -u lmonitorserver-probe -n 50 --no-pager

# macOS 目标机
sudo launchctl print system/com.lmonitorserver.probe
tail -n 50 /var/log/lmonitorserver-probe.log
```

判定标准：日志每 5 分钟最多一行「上报成功」，不应持续出现「上报失败：HTTP 4xx」。

---

## 5. 备份与还原

### 5.1 自动备份

| 项 | 值 |
|---|---|
| 触发 | 服务启动 60 秒后首次执行，此后每 24 小时一次 |
| 实现 | `sqlite3` 连接对象的在线 `backup()`，无需停服务即可得到一致副本 |
| 路径 | `/opt/lmonitorserver/backup/lmonitorserver-YYYYMMDD.db`（日期取服务器本地时间） |
| 保留 | 最近 7 份，按文件名排序删除更早的 |
| 日志 | 异常写 `/opt/lmonitorserver/logs/jobs.log` |

注意：文件名是"天"粒度，同一天手工重复执行会覆盖同名文件（不是追加多份）。

### 5.2 手动备份

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"backup\"))"'
```

输出形如 `{'path': '/opt/lmonitorserver/backup/lmonitorserver-20261211.db', 'removed': []}`，并会顺带执行 7 份保留策略。

需要指定文件名（例如升级前留档）时，用 sqlite3 在线备份（需安装 `sqlite` 包：`sudo dnf install -y sqlite`）：

```bash
sudo -u lmonitorserver sqlite3 /opt/lmonitorserver/data/lmonitorserver.db \
  ".backup '/opt/lmonitorserver/backup/manual-$(date +%Y%m%d-%H%M%S).db'"
```

文件名不要用 `lmonitorserver-` 前缀：自动备份的 7 份保留策略按 `lmonitorserver-*.db` 通配清理，手工文件若同名模式可能被一并删除。`manual-*` 不会被自动清理。

校验备份可读且完整：

```bash
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/python -c "import sqlite3; c=sqlite3.connect('/opt/lmonitorserver/backup/lmonitorserver-20261211.db'); print(c.execute('pragma integrity_check').fetchone()); print(c.execute('select count(*) from servers').fetchone())"
```

预期 `('ok',)` 与服务器条数。

### 5.3 完整还原演练

演练目的：验证备份可用、步骤可执行。建议先在测试时段执行一次，再作为故障时的标准步骤。

```bash
# 0) 选好还原点
ls -lh /opt/lmonitorserver/backup/lmonitorserver-*.db

# 1) 停服务（避免还原过程中仍有写入）
sudo systemctl stop lmonitorserver

# 2) 备份当前库，便于回退（连同 -wal/-shm 一起留档）
sudo -u lmonitorserver bash -c 'd=/opt/lmonitorserver/backup/before-restore-$(date +%Y%m%d-%H%M%S); mkdir -p "$d"; cp -a /opt/lmonitorserver/data/lmonitorserver.db* "$d"/; echo "$d"'

# 3) 清除 WAL 残留（关键：旧 -wal/-shm 与新库不匹配会导致读不到数据）
sudo -u lmonitorserver rm -f /opt/lmonitorserver/data/lmonitorserver.db-wal /opt/lmonitorserver/data/lmonitorserver.db-shm

# 4) 用备份替换主库（把 lmonitorserver-20261211.db 换成第 0 步选中的文件）
sudo -u lmonitorserver cp -a /opt/lmonitorserver/backup/lmonitorserver-20261211.db /opt/lmonitorserver/data/lmonitorserver.db
sudo chown lmonitorserver:lmonitorserver /opt/lmonitorserver/data/lmonitorserver.db
sudo chmod 600 /opt/lmonitorserver/data/lmonitorserver.db

# 5) 启服务
sudo systemctl start lmonitorserver
sudo systemctl status lmonitorserver --no-pager
```

回退：把第 2 步 `before-restore-*` 目录内的 `lmonitorserver.db`（及同名 `-wal`/`-shm`）拷回 `/opt/lmonitorserver/data/`，确认属主为 `lmonitorserver:lmonitorserver` 后启动服务。

### 5.4 还原后校验

```bash
# 1) 健康检查
curl -sk https://127.0.0.1/api/health

# 2) 行数校验（与备份文件对比，应一致）
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/python -c "import sqlite3; c=sqlite3.connect('/opt/lmonitorserver/data/lmonitorserver.db'); print({t: c.execute('select count(*) from '+t).fetchone()[0] for t in ('servers','metrics_raw','metrics_agg','procs_raw','heartbeats')})"

# 3) 登录与接口
curl -sk -c /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<管理员密码>"}' https://127.0.0.1/api/auth/login
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/live
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/jobs/status

# 4) 浏览器回归：登录、看板有卡片、历史页可查最近 1 小时
```

还原后看板可能短暂显示离线：探针在下一次 5 秒周期上报后即恢复在线。若长时间离线，先按 4.5 确认探针进程正常，再按 7.5 排除 401。

### 5.5 迁移到新主机

1. 按 3.1-3.8 完成新机部署，但 3.6 改为只启用不自启：`sudo systemctl enable lmonitorserver`（不要 `--now`），并跳过 `create-admin`。
2. 拷贝备份文件到新机 `/opt/lmonitorserver/backup/`。
3. 按 5.3 的 2)-5) 替换主库并启动。
4. 按 5.4 校验，随后更新各目标机探针的 `SERVER` 地址（若域名/IP 变化）并重启探针。

---

## 6. 升级流程

升级只替换代码，无构建步骤（前端为原生 HTML/CSS/JS）。

```bash
# 1) 升级前备份（保留可回退的还原点）
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"backup\"))"'

# 2) 替换代码（保留 data/logs/backup，不动 venv）
cd lmonitorserver
sudo cp -a app/. /opt/lmonitorserver/app/
sudo cp -a probes/. /opt/lmonitorserver/probes/
sudo cp -a deploy/lmonitorserver.service /etc/systemd/system/lmonitorserver.service
sudo chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/app /opt/lmonitorserver/probes

# 3) 依赖有变更时才执行（版本与本机实况保持一致）
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/pip install \
  -i https://pypi.tuna.tsinghua.edu.cn/simple \
  fastapi==0.167.0 uvicorn==0.56.0

# 4) 数据库结构变更由启动时自动补齐（幂等），也可手工先跑一次
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli init-db'

# 5) systemd / nginx 配置有变更时
sudo systemctl daemon-reload
sudo nginx -t && sudo systemctl reload nginx

# 6) 重启应用
sudo systemctl restart lmonitorserver
```

升级后回归四项（缺一不可）：

| 项 | 检查命令 | 通过标准 |
|---|---|---|
| 登录 | `curl -sk -c /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' -d '{"username":"admin","password":"<密码>"}' https://127.0.0.1/api/auth/login` | 返回 `{"ok":true,...}` |
| 看板 | `curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/live` | `servers` 数组非空，状态与最后上报时间合理 |
| 上报 | 目标机 `journalctl -u lmonitorserver-probe -n 20 --no-pager` | 有「上报成功」，无持续 401/429 |
| 历史 | `NOW=$(date +%s); curl -sk -b /tmp/lmonitorserver.jar "https://127.0.0.1/api/history/1?metric=cpu&from=$((NOW-3600))&to=$NOW"` | 返回 `points` 数组与 `source`（`raw`/`agg`） |

> 上表 URL 中的 `1` 为示例服务器 id，请替换为实际存在的 id（可在 `/api/servers` 返回的 `items[].id` 中查看）。

回退：按 5.3 用第 1 步的备份还原，并把代码目录换回上一版本后重启。

---

## 7. 故障处理

### 7.1 速查表

| 现象 | 优先检查 | 处理 |
|---|---|---|
| 接口 500、日志出现 `database is locked` | 是否有长事务/手工大查询 | 见 7.2 |
| 写入失败、备份变小、日志报 `disk I/O error` | 磁盘使用率 | 见 7.3 |
| 浏览器 502 Bad Gateway | 后端进程/端口 | 见 7.4 |
| 探针日志持续 `HTTP 401` | 密钥是否被轮换/服务器是否被删 | 见 7.5 |
| 历史页任务健康变红 | `jobs.log` | 见 7.6 |
| 页面时间差 8 小时 | 浏览器/服务器时区 | 见 7.7 |

### 7.2 SQLite 锁

系统已启用 WAL、`busy_timeout=5000`、`synchronous=NORMAL`，正常读写不会锁死。出现 `database is locked` 时：

```bash
# 1) 看谁占着库文件
sudo lsof /opt/lmonitorserver/data/lmonitorserver.db

# 2) 看是否有手工 sqlite3 会话/大查询未提交
ps -ef | grep -E 'sqlite3|python' | grep -v grep

# 3) 看任务是否在同一时刻批量删除
sudo tail -n 50 /opt/lmonitorserver/logs/jobs.log
```

处理原则：结束手工 sqlite3 会话、避免在业务高峰执行全表统计；仍无法恢复时 `sudo systemctl restart lmonitorserver`（会释放进程持有的连接），再观察 1 分钟。不要直接删除 `-wal`/`-shm`（会丢未落盘数据，仅在 5.3 停服务还原时删除）。

### 7.3 磁盘满

```bash
df -h /opt
du -sh /opt/lmonitorserver/* | sort -h
du -sh /opt/lmonitorserver/backup/*
```

按占用从大到小处理：

1. 备份目录：自动备份保留 7 份；手工留档（`manual-*`、`before-restore-*`）确认无用后删除。
2. 任务日志：按 4.2 备份后清空。
3. 数据库：原始数据保留 7 天、聚合保留 90 天，清理任务每小时执行；确认清理任务未异常（7.6），必要时手工触发：

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"cleanup\"))"'
```

清理后空间不会立即变小（SQLite 复用空闲页）；需要归还磁盘时，在低峰期停服务后执行 `VACUUM`（需 sqlite 包）：

```bash
sudo systemctl stop lmonitorserver
sudo -u lmonitorserver sqlite3 /opt/lmonitorserver/data/lmonitorserver.db "VACUUM;"
sudo systemctl start lmonitorserver
```

### 7.4 nginx 502

502 表示 nginx 连不上上游 `127.0.0.1:8080`。

```bash
# 1) 后端进程
sudo systemctl status lmonitorserver --no-pager
sudo journalctl -u lmonitorserver -n 50 --no-pager

# 2) 端口是否在监听（应只见 127.0.0.1:8080）
sudo ss -lntp | grep 8080

# 3) 绕过 nginx 直连后端
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/health

# 4) nginx 侧错误
sudo tail -n 50 /var/log/nginx/error.log
sudo nginx -t
```

直连正常但 443 502：检查 nginx 配置是否被改回、是否 reload 过；直连也失败：按 `journalctl` 报错处理（常见为依赖缺失、venv 路径错误、数据目录权限不是 `lmonitorserver`）。权限修好后重启服务。

### 7.5 探针 401

`401` 表示 `X-Probe-Key` 缺失或与服务端 `key_hash` 不匹配，服务端不落库。

| 步骤 | 操作 |
|---|---|
| 1 | 目标机看日志：Linux `journalctl -u lmonitorserver-probe -n 20 --no-pager`；macOS `tail -n 20 /var/log/lmonitorserver-probe.log` |
| 2 | 服务器管理页确认该服务器仍存在，密钥指纹与目标机配置的前 6 位一致 |
| 3 | 是否执行过「轮换密钥」：旧密钥立即失效 |
| 4 | 检查 `/etc/lmonitorserver-probe.conf` 的 `KEY` 是否完整（48 位十六进制，无截断/空格） |
| 5 | 修复方式：在页面轮换密钥，用新安装命令重装；或改配置文件 `KEY` 后重启探针 |

### 7.6 聚合任务异常

表现：历史页「任务健康」中「分钟聚合」卡片变红，或 `/api/jobs/status` 的 `last_error` 非空。

```bash
# 1) 看堆栈
sudo tail -n 80 /opt/lmonitorserver/logs/jobs.log

# 2) 看任务状态
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/jobs/status

# 3) 手工触发一次（幂等 UPSERT，可重复执行）
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"agg\"))"'
```

常见原因与处理：

| 原因 | 处理 |
|---|---|
| SQLite 锁（7.2） | 排掉长事务后手工重跑，任务会自动补上一分钟 |
| 磁盘满（7.3） | 清理空间后重跑 |
| 数据库文件权限/属主错误 | `sudo chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/data` 后重启 |
| 代码升级后表结构不一致 | `python -m app.cli init-db` 补齐缺失表后重启 |

聚合只处理"上一完整分钟"，历史缺口不会自动补全全部区间；需要补齐时可在低峰期停服务、按分钟循环调用 `j.agg_once(<该分钟结束后的时间戳>)`。清理与备份任务同一套逻辑：`run_job("cleanup")` / `run_job("backup")`。

### 7.7 时间/时区异常

| 层 | 影响 |
|---|---|
| 服务端时区 | 日志时间、备份文件名中的日期（`lmonitorserver-YYYYMMDD.db`） |
| 浏览器时区 | 看板相对时间、历史曲线 X 轴、历史时间输入框 |

数据本身统一存 Unix 秒，由服务端写入，不受探针时钟影响。处理：

```bash
sudo timedatectl set-timezone Asia/Shanghai
timedatectl
sudo systemctl restart nginx   # 让日志时间立即切换（可选）
```

浏览器侧确认操作系统时区为 `Asia/Shanghai`，改完刷新页面。

### 7.8 其他常见状态码

| 码 | 场景 | 处理 |
|---|---|---|
| 400 | 上报 JSON/字段非法，或历史查询参数非法 | 探针日志会带服务端 detail；升级探针脚本 |
| 404 | 服务器已删除，或请求了白名单外的 `/install/*` 文件 | 刷新页面；只用页面生成的安装命令 |
| 409 | 新增/编辑时 IP 重复 | 换 IP 或先删除冲突记录 |
| 413 | 上报体 > 1MB | 见使用手册 7.8 |
| 429 | 上报间隔 < 1 秒，或登录失败 5 次锁定 10 分钟 | 确认只有一份探针；登录锁定等待或 `set-password` 解锁 |
| 500 | 服务端异常 | 按 `journalctl -u lmonitorserver` 中的 traceback 定位 |

---

## 8. 安全清单

部署完成后逐项核对：

| # | 要求 | 核查命令 | 期望 |
|---|---|---|---|
| 1 | 应用只监听回环 | `sudo ss -lntp \| grep 8080` | `127.0.0.1:8080`，无 `0.0.0.0` |
| 2 | 只对外开放 443（与 22） | `sudo firewall-cmd --list-services` | 包含 `https`、`ssh`，且不出现 `8080` |
| 3 | HTTP 强制跳 HTTPS | `curl -sI http://127.0.0.1/ \| head -n 3` | `301` 到 `https://` |
| 4 | 探针密钥只存哈希与指纹 | `sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/python -c "import sqlite3; c=sqlite3.connect('/opt/lmonitorserver/data/lmonitorserver.db'); print(c.execute('select id,key_prefix,length(key_hash) from servers').fetchall())"` | 只有 `key_prefix` 与 `key_hash` 长度 64，无明文列 |
| 5 | 会话密钥文件权限 | `sudo stat -c '%a %U:%G' /opt/lmonitorserver/data/secret.key` | `600 lmonitorserver:lmonitorserver` |
| 6 | 数据库文件权限 | `sudo stat -c '%a %U:%G' /opt/lmonitorserver/data/lmonitorserver.db` | 属主 `lmonitorserver:lmonitorserver`，不对其他用户可写 |
| 7 | Cookie 属性 | 开发者工具 → Application → Cookies，或 `curl -sk -i -X POST -H 'Content-Type: application/json' -d '{"username":"admin","password":"<密码>"}' https://127.0.0.1/api/auth/login` | `lmonitorserver_session` 带 `HttpOnly`、`Secure`、`SameSite=Lax`，有效期 12 小时 |
| 8 | 密码强度 | — | 哈希为 scrypt（`scrypt$16384$8$1$...`）；无默认弱口令；改密接口要求 ≥ 8 位；连续 5 次失败锁 10 分钟 |
| 9 | OpenAPI 文档关闭 | `curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1/docs` | 未登录 `303` 跳登录，登录后 `404` |
| 10 | 安装文件白名单 | `curl -sk -o /dev/null -w '%{http_code}\n' https://192.0.2.10/install/unknown.txt` | `404`，仅 4 个文件可下载 |
| 11 | 上报体积与限流 | `grep -E 'client_max_body_size\|limit_req' /etc/nginx/nginx.conf` | `1m` 与 `limit_req zone=ingest` |
| 12 | 旧系统无残留 | `systemctl status euler-probe euler-stats-api --no-pager` | 不存在或 inactive/disabled |

补充要求：

1. 管理员密码只保存在密码管理器，不写入仓库、文档、群聊；本手册不记录任何真实密码。
2. 探针配置 `/etc/lmonitorserver-probe.conf` 权限保持 `600`，不上传到代码仓库。
3. 备份文件含全部指标数据，`/opt/lmonitorserver/backup` 不应开放给非运维账号读取。
4. 轮换密钥后必须同步更新目标机探针；旧密钥立即失效，不存在并行有效期。
5. 自签证书到期前重新签发（3.7），并同步更新 nginx 与需要导入信任的终端。

---

## 9. 附录：常用命令速查

| 目的 | 命令 |
|---|---|
| 服务状态 | `sudo systemctl status lmonitorserver --no-pager` |
| 重启服务 | `sudo systemctl restart lmonitorserver` |
| 应用日志 | `sudo journalctl -u lmonitorserver -f` |
| 任务日志 | `sudo tail -f /opt/lmonitorserver/logs/jobs.log` |
| 健康检查 | `curl -sk https://127.0.0.1/api/health` |
| 初始化/补表 | `sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli init-db'` |
| 新建管理员 | `sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli create-admin --username admin'` |
| 重置密码 | `sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli set-password --username admin --password <新密码>'` |
| 手工备份 | `sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"backup\"))"'` |
| 手工聚合 | `sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"agg\"))"'` |
| 手工清理 | `sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"cleanup\"))"'` |
| nginx 配置检查 | `sudo nginx -t` |
| nginx 重载 | `sudo systemctl reload nginx` |
| 端口检查 | `sudo ss -lntp \| grep -E ':(443\|8080)\b'` |
| 磁盘检查 | `df -h /opt && du -sh /opt/lmonitorserver/*` |

---

## 10. 附录：Docker 交付方式与 amd64 镜像构建（补充）

当前交付同时提供 Docker 单容器离线包（`lmonitorserver-1.5.0-docker-offline.tar.gz`，内置 arm64 + amd64 双架构镜像，默认 443/80，数据挂载宿主机目录）；本手册正文为**裸机 systemd 部署**，Docker 部署、升级、旧库迁移与运维命令详见 `docker/README.md`（Docker 交付包内 README 同步提供）。

如后续版本需要重新构建 **amd64 镜像**，完整说明见 `docker/README.md` §11.2（含方式 A x86_64 原生 / 方式 B arm64 经 QEMU binfmt 交叉 / 手动等价命令 / 合入现有交付包 / 目标机验证），§11.2.1 为本次 v1.5.0 在 euler-pc 的实际构建记录，§11.2.2 为常见问题。命令摘要：

```bash
# 前置：确认 wheels/x86_64 与 wheels/aarch64 各 23 个 wheel；amd64 基础镜像已拉取/导入
docker pull --platform linux/amd64 python:3.11-slim-bookworm

# 方式 A（x86_64 原生，推荐）
bash docker/build-offline.sh --platform linux/amd64

# 方式 B（arm64 构建机，先注册 QEMU binfmt；离线需先导入 binfmt 镜像或用系统 qemu-user-static）
docker run --privileged --rm tonistiigi/binfmt --install amd64
bash docker/build-offline.sh --platform linux/amd64
# 合并双架构交付包（先分别构建/导出 arm64 与 amd64 镜像 tar）
bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build

# 验证 amd64 镜像（注意 --entrypoint python3，否则入口脚本会直接启动服务）
docker load -i dist/docker/images/lmonitorserver-1.5.0-linux-amd64.tar.gz
docker image inspect --format '{{.Architecture}} / {{.Os}}' lmonitorserver:1.5.0     # amd64 / linux
docker run --rm --platform linux/amd64 --entrypoint python3 lmonitorserver:1.5.0 \
  -c "import platform, fastapi; print(platform.machine(), fastapi.__version__)"
```

> 提示：两架构镜像共用 tag `lmonitorserver:1.5.0`，构建须串行并分别导出 tar；验证后若本机在运行同 tag 服务，请重新加载本机架构 tar 恢复 tag；同机升级请使用 `install.sh --upgrade`。
