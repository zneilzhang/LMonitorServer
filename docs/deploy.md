# LMonitorServer 部署与运维手册

适用版本：v2.1.0　更新日期：2026-12-22 00:42:01 +0800　适用环境：euler-pc（openEuler 24.03 LTS-SP3，8 核 Cortex-A53 / 16GB，IP `192.0.2.10`）

> `<...>` 为占位符；真实密码、密钥不写入本文件。

## 1. 环境要求

| 项 | 要求 |
|---|---|
| 系统 / Python | openEuler 24.03 LTS-SP3；Python 3.11–3.14 venv（openEuler 默认 3.11；探针侧另需 `python3`） |
| nginx / 数据库 | nginx（TLS 终止、443 反代、静态缓存、上报限流）；SQLite（内置，单文件，WAL） |
| 应用服务 | systemd `lmonitorserver.service`（用户/组 `lmonitorserver`，`Restart=always`） |
| 端口 / 磁盘 | 对外 443、内网 22，应用仅 `127.0.0.1:8080`；`/opt/lmonitorserver` ≥ 5GB（原始 7 天 + 聚合 90 天 + 7 备份） |
| 证书 | 自签，SAN 含 `192.0.2.10` 与主机名 |

```bash
sudo dnf install -y nginx python3 python3-pip
python3 -V
```

## 2. 目录结构与运行身份

```
/opt/lmonitorserver/
├── app/                    # FastAPI 应用（app/*.py）+ static 前端
├── probes/{linux,macos}/   # install.sh + lmonitorserver-probe.py
├── data/                   # lmonitorserver.db（WAL，伴随 -wal/-shm）、secret.key（600，自动生成）
├── logs/jobs.log           # 任务日志（运行日志走 journald）
├── backup/                 # lmonitorserver-YYYYMMDD.db ×7；legacy-* 遗留
└── venv/                   # Python 3.11–3.14（fastapi / uvicorn）
```

属主 `lmonitorserver:lmonitorserver`（系统用户，无登录 shell）；`/install/*` 仅 `/opt/lmonitorserver/probes` 下 4 个白名单文件。

| 变量 | 默认值 |
|---|---|
| `LMONITORSERVER_DB` | `/opt/lmonitorserver/data/lmonitorserver.db` |
| `LMONITORSERVER_SECRET` | `/opt/lmonitorserver/data/secret.key` |
| `LMONITORSERVER_BACKUP_DIR` | `/opt/lmonitorserver/backup` |
| `LMONITORSERVER_JOBS_LOG` | `/opt/lmonitorserver/logs/jobs.log` |
| `LMONITORSERVER_PROBES` | `/opt/lmonitorserver/probes` |

前两项已写入单元，其余有默认值。

## 3. 首次部署

按 3.1 → 3.9 顺序执行；命令在仓库根目录以 sudo 运行（3.2 的 `cd` 仅作用于该块）。

### 3.1 系统用户与目录

```bash
sudo useradd --system --user-group --no-create-home --shell /sbin/nologin lmonitorserver
sudo install -d -o lmonitorserver -g lmonitorserver -m 0750 /opt/lmonitorserver
sudo install -d -o lmonitorserver -g lmonitorserver -m 0750 /opt/lmonitorserver/{app,probes,data,logs,backup}
```

### 3.2 代码落地

```bash
cd lmonitorserver
sudo cp -a app/. /opt/lmonitorserver/app/
sudo cp -a probes/. /opt/lmonitorserver/probes/
sudo chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/app /opt/lmonitorserver/probes
```

### 3.3 虚拟环境与依赖

```bash
sudo -u lmonitorserver python3 -m venv /opt/lmonitorserver/venv
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple fastapi==0.167.0 uvicorn==0.56.0
```

### 3.4 初始化数据库

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli init-db'
```

输出「数据库已初始化」，幂等（`CREATE TABLE IF NOT EXISTS`）。表：`heartbeats、metrics_agg、metrics_raw、procs_raw、server_meta、servers、settings、users`。

### 3.5 创建管理员

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli create-admin --username admin'
```

输出「管理员已创建」与一次性密码（16 位，仅一次）；已存在报「用户已存在：admin」且不覆盖；`--password <明文>` 会留在 shell 历史。

#### 3.5.1 重置管理员密码

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli set-password --username admin --password <新密码>'
```

清零失败次数并解锁；不吊销已签发 Cookie（12 小时自然过期）。

### 3.6 systemd 单元

```bash
sudo cp lmonitorserver/deploy/lmonitorserver.service /etc/systemd/system/lmonitorserver.service
sudo systemctl daemon-reload && sudo systemctl enable --now lmonitorserver
sudo systemctl status lmonitorserver --no-pager
```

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
Environment=LMONITORSERVER_WINRM_TLS=validate
Environment=LMONITORSERVER_WINRM_HTTPS_ONLY=1
Environment=LMONITORSERVER_TRUST_PROXY=1
Environment=LMONITORSERVER_TRUSTED_PROXIES=127.0.0.1/32,::1/128
ExecStart=/opt/lmonitorserver/venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8080 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=2
Nice=5

[Install]
WantedBy=multi-user.target
```

`curl -s http://127.0.0.1:8080/api/health` → `{"ok":true,"time":...,"version":"2.1.0"}`。

### 3.7 自签证书

```bash
sudo install -d -m 0755 /etc/nginx/ssl
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout /etc/nginx/ssl/euler-pc.key -out /etc/nginx/ssl/euler-pc.crt -subj "/CN=euler-pc" -addext "subjectAltName=IP:192.0.2.10,DNS:euler-pc"
sudo chmod 600 /etc/nginx/ssl/euler-pc.key && sudo chmod 644 /etc/nginx/ssl/euler-pc.crt
```

SAN 必须含 `IP:192.0.2.10`；证书须在 `nginx -t` 前就位。

### 3.8 nginx 站点

`deploy/nginx.conf` 为完整 `nginx.conf`（含 `events`/`http`/443 站点）：

```bash
sudo cp -a /etc/nginx/nginx.conf /etc/nginx/nginx.conf.bak-$(date +%Y%m%d-%H%M%S)
sudo cp lmonitorserver/deploy/nginx.conf /etc/nginx/nginx.conf
sudo nginx -t && sudo systemctl enable --now nginx && sudo systemctl reload nginx
```

| 配置 | 值 |
|---|---|
| `listen 443 ssl http2 default_server` / `listen 80` | 唯一对外入口；80 → 301 https |
| `ssl_certificate` / `ssl_protocols` | `/etc/nginx/ssl/euler-pc.crt`；TLSv1.2 TLSv1.3 |
| `limit_req_zone` / `location /api/ingest` | `$http_x_probe_key zone=ingest:10m rate=30r/s`（按探针密钥分桶）；`limit_req zone=ingest burst=60 nodelay` + `limit_req_status 429` |
| `client_max_body_size` | `1m`（对齐应用层 1MB 上限） |
| `location /assets/` | 反代 + `Cache-Control: max-age=3600` |
| `location /` | `proxy_pass http://127.0.0.1:8080` |

`http2` 差异：nginx ≥ 1.25.1 报 deprecated，改 `listen 443 ssl default_server;` + 同 `server{}` 内 `http2 on;`；nginx < 1.25.1（含 OpenEuler 24.03）**不要**加 `http2 on;`，保留 `listen ... http2`；升级后先 `nginx -t` 再 reload。

```bash
sudo firewall-cmd --permanent --add-service=https
sudo firewall-cmd --reload && sudo firewall-cmd --list-services
sudo timedatectl set-timezone Asia/Shanghai && timedatectl
```

### 3.9 启动与冒烟验收

```bash
curl -sk https://127.0.0.1/api/health
curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' https://127.0.0.1/
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1/api/servers
curl -fsSk -o /dev/null -w '%{http_code}\n' https://192.0.2.10/install/linux.sh
curl -fsSk -o /dev/null -w '%{http_code}\n' https://192.0.2.10/install/macos.sh
curl -sk -c /tmp/lmonitorserver.jar -X POST -H 'Content-Type: application/json' -d '{"username":"admin","password":"<管理员密码>"}' https://127.0.0.1/api/auth/login
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/live
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/jobs/status
```

期望：健康检查 200 `{"ok":true}`、`/` 303 → `/login`、未登录接口 401、`/install/*` 200（自签需 `-k`）；浏览器打开 `https://192.0.2.10` 登录后新增服务器并复制安装命令（见使用手册 §5）。

## 4. 日常运维

### 4.1 服务启停与健康检查

```bash
sudo systemctl start|stop|restart lmonitorserver
sudo systemctl status lmonitorserver --no-pager
sudo ss -lntp | grep -E ':(443|8080)\b'
curl -sk https://127.0.0.1/api/health
```

`RestartSec=2`，重启后 10 秒内恢复上报；8080 只应出现在 `127.0.0.1`；`ok:true` 仅代表进程存活，异常看 `/api/jobs/status`、`jobs.log`。

后台任务：`agg` 60 秒（启动即执行）、`cleanup` 3600 秒（启动后 30 秒）、`backup` 86400 秒（启动后 60 秒）；失败时卡片变红、`jobs.log` 有堆栈。`GET /api/jobs/status` 返回 `last_run / last_ok / last_error / runs`（存内存、重启归零），手动触发见 5.2、7.6。

### 4.2 日志

- 应用运行：`sudo journalctl -u lmonitorserver -f`（近期 `-n 100 --no-pager`）；任务堆栈：`sudo tail -f /opt/lmonitorserver/logs/jobs.log`。
- nginx 访问（含 `/api/ingest` 状态码）：`sudo tail -f /var/log/nginx/access.log`；错误：`sudo tail -f /var/log/nginx/error.log`。

`jobs.log` 无内置轮转，留档后清空（追加写，无需重启）：

```bash
sudo cp /opt/lmonitorserver/logs/jobs.log /opt/lmonitorserver/logs/jobs.log.$(date +%Y%m%d)
sudo truncate -s 0 /opt/lmonitorserver/logs/jobs.log
```

## 5. 备份与还原

### 5.1 自动备份

- 触发：启动 60 秒后首次，此后每 24 小时；在线 `backup()`（`sqlite3` 连接对象），无需停服务。
- 路径：`/opt/lmonitorserver/backup/lmonitorserver-YYYYMMDD.db`（本地日期，天粒度，同日覆盖）。
- 保留最近 7 份（按文件名排序删更早）；异常写 `/opt/lmonitorserver/logs/jobs.log`。

### 5.2 手动备份

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"backup\"))"'
```

输出 `{'path': .../lmonitorserver-20261211.db, 'removed': []}` （附 7 份保留策略）。指定文件名时用 sqlite3 在线备份（`sudo dnf install -y sqlite`）；手工文件勿用 `lmonitorserver-` 前缀（会被清理）：

```bash
sudo -u lmonitorserver sqlite3 /opt/lmonitorserver/data/lmonitorserver.db ".backup '/opt/lmonitorserver/backup/manual-$(date +%Y%m%d-%H%M%S).db'"
```

校验备份可读且完整（预期 `('ok',)` 与服务器条数）：

```bash
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/python -c "import sqlite3; c=sqlite3.connect('/opt/lmonitorserver/backup/lmonitorserver-20261211.db'); print(c.execute('pragma integrity_check').fetchone()); print(c.execute('select count(*) from servers').fetchone())"
```

### 5.3 完整还原演练

```bash
ls -lh /opt/lmonitorserver/backup/lmonitorserver-*.db
sudo systemctl stop lmonitorserver
sudo -u lmonitorserver bash -c 'd=/opt/lmonitorserver/backup/before-restore-$(date +%Y%m%d-%H%M%S); mkdir -p "$d"; cp -a /opt/lmonitorserver/data/lmonitorserver.db* "$d"/; echo "$d"'
sudo -u lmonitorserver rm -f /opt/lmonitorserver/data/lmonitorserver.db-wal /opt/lmonitorserver/data/lmonitorserver.db-shm
sudo -u lmonitorserver cp -a /opt/lmonitorserver/backup/lmonitorserver-20261211.db /opt/lmonitorserver/data/lmonitorserver.db
sudo chown lmonitorserver:lmonitorserver /opt/lmonitorserver/data/lmonitorserver.db
sudo chmod 600 /opt/lmonitorserver/data/lmonitorserver.db
sudo systemctl start lmonitorserver && sudo systemctl status lmonitorserver --no-pager
```

顺序：选还原点 → 停服务 → 留档当前库（含 `-wal`/`-shm`）→ 删 `-wal`/`-shm`（旧 WAL 与新库不匹配会读不到数据）→ 备份覆盖主库并修属主 → 启服务。回退：把 `before-restore-*` 里的 `lmonitorserver.db` 及 `-wal`/`-shm` 拷回 `/opt/lmonitorserver/data/` 后启动。

### 5.4 还原后校验

```bash
curl -sk https://127.0.0.1/api/health
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/python -c "import sqlite3; c=sqlite3.connect('/opt/lmonitorserver/data/lmonitorserver.db'); print({t: c.execute('select count(*) from '+t).fetchone()[0] for t in ('servers','metrics_raw','metrics_agg','procs_raw','heartbeats')})"
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/live
```

行数应与备份一致；浏览器回归登录、看板、历史页最近 1 小时。看板短暂离线正常（下次 5 秒上报即恢复），持续离线按 7.5。

### 5.5 迁移到新主机

按 3.1–3.8 部署（3.6 不加 `--now`、跳过 `create-admin`），按 5.3/5.4 还原校验，更新探针 `SERVER` 后重启。

## 6. 升级流程

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"backup\"))"'
cd lmonitorserver
sudo cp -a app/. /opt/lmonitorserver/app/
sudo cp -a probes/. /opt/lmonitorserver/probes/
sudo cp -a deploy/lmonitorserver.service /etc/systemd/system/lmonitorserver.service
sudo chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/app /opt/lmonitorserver/probes
sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple fastapi==0.167.0 uvicorn==0.56.0
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -m app.cli init-db'
sudo systemctl daemon-reload
sudo nginx -t && sudo systemctl reload nginx
sudo systemctl restart lmonitorserver
```

回归四项：① 登录 `/api/auth/login` 返回 `{"ok":true,...}`（见 3.9）；② `/api/live` 的 `servers` 非空；③ 目标机 `journalctl -u lmonitorserver-probe -n 20 --no-pager` 有「上报成功」、无持续 401/429；④ 历史接口返回 `points` 与 `source`（`raw`/`agg`），`1` 为示例 id（`items[].id`）：

```bash
NOW=$(date +%s); curl -sk -b /tmp/lmonitorserver.jar "https://127.0.0.1/api/history/1?metric=cpu&from=$((NOW-3600))&to=$NOW"
```

回退：按 5.3 用第 1 行备份还原，代码换回上一版本后重启。

### 6.1 源码补丁应用顺序（一期交付）

一期交付为**两个补丁、两步应用**，不能把 `phase1-final.patch` 直接打到 `cfb43d4`：

```bash
git checkout -b phase1-final cfb43d49527cf7f4d174424baf10020372d24f9e
git apply --check /path/to/integrated.patch && git apply /path/to/integrated.patch
git apply --check /path/to/phase1-final.patch && git apply /path/to/phase1-final.patch
```

- `integrated.patch`：基线 `cfb43d4`，落地联调契约与 integrated 前端（HEAD=`a76aaf3`=`b2a4fc1`）。
- `phase1-final.patch`：基线 **`a76aaf3`**，含 `backend-blue + backend-blue2 + frontend-blue + frontend-blue2` 增量，不含 `wheels/`；已有 `integrated.patch` 只需这一步。

## 7. 故障处理

### 7.1 速查表

- 接口 500 / `database is locked` → 7.2；写入失败、备份变小 / `disk I/O error` → 7.3。
- 浏览器 502 → 7.4；探针 401 → 7.5；任务健康变红 → 7.6。

### 7.2 SQLite 锁

已启用 WAL、`busy_timeout=5000`、`synchronous=NORMAL`。出现 `database is locked`：

```bash
sudo lsof /opt/lmonitorserver/data/lmonitorserver.db
ps -ef | grep -E 'sqlite3|python' | grep -v grep
sudo tail -n 50 /opt/lmonitorserver/logs/jobs.log
sudo systemctl restart lmonitorserver
```

结束手工 sqlite3 会话、避免高峰全表统计，仍不恢复则重启后观察 1 分钟；不要直接删 `-wal`/`-shm`（丢未落盘数据，仅在 5.3 还原时删）。

### 7.3 磁盘满

```bash
df -h /opt
du -sh /opt/lmonitorserver/* | sort -h
du -sh /opt/lmonitorserver/backup/*
```

依次清理：备份目录（`manual-*`、`before-restore-*` 无用则删）、任务日志（按 4.2 留档清空）、数据库（原始 7 天 / 聚合 90 天，每小时清理，异常见 7.6）：

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"cleanup\"))"'
sudo systemctl stop lmonitorserver
sudo -u lmonitorserver sqlite3 /opt/lmonitorserver/data/lmonitorserver.db "VACUUM;"
sudo systemctl start lmonitorserver
```

`VACUUM` 需 sqlite 包、低峰期停服务执行；空间不立即变小（复用空闲页）。

### 7.4 nginx 502

```bash
sudo systemctl status lmonitorserver --no-pager
sudo journalctl -u lmonitorserver -n 50 --no-pager
sudo ss -lntp | grep 8080
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/health
sudo tail -n 50 /var/log/nginx/error.log
sudo nginx -t
```

直连正常但 443 502：查 nginx 配置是否被改回、是否 reload；直连失败：按 `journalctl` 处理（依赖缺失、venv 路径、数据目录属主）。

### 7.5 探针 401

`401` 表示 `X-Probe-Key` 缺失或与服务端 `key_hash` 不匹配，服务端不落库。

1. 目标机：`systemctl status lmonitorserver-probe --no-pager`、`journalctl -u lmonitorserver-probe -n 20 --no-pager`（Linux）/ `sudo launchctl print system/com.lmonitorserver.probe`、`tail -n 20 /var/log/lmonitorserver-probe.log`（macOS）；正常时每 5 分钟最多一行「上报成功」，不应持续「上报失败：HTTP 4xx」。
2. 页面确认服务器存在、指纹与目标机前 6 位一致，未轮换过密钥（旧密钥立即失效）。
3. 检查 `/etc/lmonitorserver-probe.conf` 的 `KEY` 完整（48 位十六进制）。
4. 修复：页面轮换密钥后用新安装命令重装，或改 `KEY` 后重启探针。

### 7.6 聚合任务异常

```bash
sudo tail -n 80 /opt/lmonitorserver/logs/jobs.log
curl -sk -b /tmp/lmonitorserver.jar https://127.0.0.1/api/jobs/status
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && ./venv/bin/python -c "import app.jobs as j; print(j.run_job(\"agg\"))"'
```

`agg` 幂等 UPSERT；只处理「上一完整分钟」，补历史按分钟调 `j.agg_once(<该分钟结束后的时间戳>)`。原因：锁（7.2）、磁盘满（7.3）、属主（`chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/data`）、表结构（`python -m app.cli init-db`）。清理/备份：`run_job("cleanup")` / `run_job("backup")`。

### 7.7 其他常见状态码

- 400：上报 JSON/字段非法或历史参数非法 → 探针日志带服务端 detail，升级探针脚本。
- 404 / 409 / 413：服务器已删或白名单外 `/install/*` 用页面生成的安装命令；IP 重复换 IP 或先删冲突记录；上报体 > 1MB 见使用手册 7.8。
- 429：上报间隔 < 1 秒或登录失败 5 次锁定 10 分钟 → 确认只有一份探针；等锁定结束或 `set-password` 解锁。
- 500：服务端异常 → 按 `journalctl -u lmonitorserver` 的 traceback 定位。

## 8. 安全清单

1. 回环监听：`sudo ss -lntp | grep 8080` → `127.0.0.1:8080`，无 `0.0.0.0`。
2. 只开 443/22：`sudo firewall-cmd --list-services` → 含 `https`、`ssh`，无 `8080`。
3. HTTP 跳转：`curl -sI http://127.0.0.1/ | head -n 3` → `301` 到 `https://`。
4. 密钥仅存哈希：`sudo -u lmonitorserver /opt/lmonitorserver/venv/bin/python -c "import sqlite3; c=sqlite3.connect('/opt/lmonitorserver/data/lmonitorserver.db'); print(c.execute('select id,key_prefix,length(key_hash) from servers').fetchall())"` → 仅 `key_prefix` 与 64 位 `key_hash`。
5. secret.key 权限：`sudo stat -c '%a %U:%G' /opt/lmonitorserver/data/secret.key` → `600 lmonitorserver:lmonitorserver`（轮换见补充要求 7）。
6. 库文件权限：`sudo stat -c '%a %U:%G' /opt/lmonitorserver/data/lmonitorserver.db` → 属主 `lmonitorserver:lmonitorserver`。
7. Cookie：开发者工具或 `curl -sk -i -X POST -H 'Content-Type: application/json' -d '{"username":"admin","password":"<密码>"}' https://127.0.0.1/api/auth/login` → `lmonitorserver_session` 带 `HttpOnly`、`Secure`、`SameSite=Lax`，12 小时。
8. 密码强度：scrypt（`scrypt$16384$8$1$...`），无默认弱口令，改密 ≥ 8 位，连续 5 次失败锁 10 分钟。
9. OpenAPI 关闭：`curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1/docs` → 未登录 `303`、登录后 `404`。
10. 安装白名单：`curl -sk -o /dev/null -w '%{http_code}\n' https://192.0.2.10/install/unknown.txt` → `404`（仅 4 文件）。
11. 体积与限流：`grep -E 'client_max_body_size|limit_req' /etc/nginx/nginx.conf` → `1m`、`limit_req_zone $http_x_probe_key`、`limit_req zone=ingest`。
12. 旧系统无残留：`systemctl status euler-probe euler-stats-api --no-pager` → 不存在或 inactive/disabled。
13. WinRM TLS：`systemctl show lmonitorserver -p Environment` → 含 `LMONITORSERVER_WINRM_TLS=validate`、`LMONITORSERVER_WINRM_HTTPS_ONLY=1`。
14. 反代可信：同上 → `LMONITORSERVER_TRUST_PROXY=1`、`LMONITORSERVER_TRUSTED_PROXIES=127.0.0.1/32,::1/128`。
15. 公钥绑站点：登录后 `GET /api/ferry/public-keys` → 启用中 `site_key` 非空，未绑定先 `PUT ... {action:"bind"}` 或停用。
16. 序号阈值：`GET /api/ferry/config` → `max_seq_jump` ≤ 现场最大停机包数，可用性优先 < `offline_pack_threshold`。

### 8.1 WinRM 受信 CA 配置（`WINRM_TLS=validate` 生效路径）

Windows 受信根证书不影响 Linux 服务端校验（pywinrm/requests），CA 须进服务端实际使用的 bundle：

1. `LMONITORSERVER_WINRM_TLS=validate` → `app/remote.py` 的 `WINRM_TLS`；
2. `winrm_open()` 对 **HTTPS 5986** 传 `server_cert_validation="validate"`（`WINRM_HTTPS_ONLY=1` 不回退 5985）；
3. pywinrm → requests `verify=True`；
4. requests 取 `REQUESTS_CA_BUNDLE`（其次 `CURL_CA_BUNDLE`），否则 `certifi.where()`（离线包 `PYTHONPATH=/opt/lmonitorserver/vendor` 下即 **`/opt/lmonitorserver/vendor/certifi/cacert.pem`**）。

#### Windows 侧：导出证书并转 PEM

```powershell
$thumb = (Get-WSManInstance -ResourceURI winrm/config/Listener -SelectorSet @{Address='*';Transport='HTTPS'}).CertificateThumbprint
$cert = Get-Item "Cert:\LocalMachine\My\$thumb"
Export-Certificate -Cert $cert -FilePath C:\winrm-ca.cer -Type CERT
$b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes('C:\winrm-ca.cer'))
$pem = "-----BEGIN CERTIFICATE-----`n" + (($b64 -replace '(.{64})', "`$1`n").Trim()) + "`n-----END CERTIFICATE-----`n"
[IO.File]::WriteAllText('C:\winrm-ca.pem', $pem)
```

PowerShell 执行：自签导出服务器证书、企业 CA 导出根 CA；`C:\winrm-ca.pem` 传到服务端（`scp`），`Subject`/`SAN` 须与连接的 IP/主机名一致。

#### 方式 A：追加到 certifi bundle（快速，升级被覆盖）

```bash
sudo cp /opt/lmonitorserver/vendor/certifi/cacert.pem /opt/lmonitorserver/vendor/certifi/cacert.pem.bak-$(date +%F)
sudo cat winrm-ca.pem | sudo tee -a /opt/lmonitorserver/vendor/certifi/cacert.pem >/dev/null
sudo systemctl restart lmonitorserver
```

`install.sh --upgrade` 重建 `vendor/` 会丢失追加内容。

#### 方式 B：独立 bundle + `REQUESTS_CA_BUNDLE`（推荐，升级保留）

```bash
sudo install -o lmonitorserver -g lmonitorserver -m 0644 winrm-ca.pem /opt/lmonitorserver/data/winrm-ca.pem
sudo systemctl edit lmonitorserver
sudo systemctl daemon-reload && sudo systemctl restart lmonitorserver
```

```ini
[Service]
Environment=REQUESTS_CA_BUNDLE=/opt/lmonitorserver/data/winrm-ca.pem
```

Docker：CA 放宿主机 `state/data/winrm-ca.pem`（已挂载到容器 `/opt/lmonitorserver/data`），在 `docker-compose.override.yml` 增加后 `docker compose up -d --force-recreate`：

```yaml
services:
  lmonitorserver:
    environment:
      REQUESTS_CA_BUNDLE: /opt/lmonitorserver/data/winrm-ca.pem
```

#### 核对与验收

```bash
systemctl show lmonitorserver -p Environment | tr ' ' '\n' | grep -E 'WINRM|REQUESTS_CA'
sudo -u lmonitorserver env PYTHONPATH=/opt/lmonitorserver/vendor python3 -c "import os, certifi; print('certifi:', certifi.where()); print('effective:', os.environ.get('REQUESTS_CA_BUNDLE') or os.environ.get('CURL_CA_BUNDLE') or certifi.where())"
```

`certifi:` 应为 `.../vendor/certifi/cacert.pem`，`effective:` 方式 A 相同、方式 B 为 `/opt/lmonitorserver/data/winrm-ca.pem`。验收：`POST /api/ops/probe/winrm-guide/verify?server_id=<id>` 返回 `ok:true` 且走 `https`，审计页见 `winrm_verify/success`；`certificate verify failed` 为 CA/主机名问题，`401/authentication` 为 WinRM 账号或 `TrustedHosts` 问题。

`WINRM_TLS`/`WINRM_HTTPS_ONLY` 启动时读取，改后必须重启（`systemctl restart` / `docker compose up -d --force-recreate`）；临时改回 `ignore` 或允许 5985 属已记录风险，须写入验收单。

补充要求：

1. 管理员密码只存密码管理器，不写入仓库/文档/群聊；`/etc/lmonitorserver-probe.conf` 权限 `600`；`/opt/lmonitorserver/backup` 含全部指标数据，不对非运维账号开放。
2. 轮换密钥后同步更新目标机探针（旧密钥立即失效）；自签证书到期前重新签发（3.7）并更新 nginx 与需导入信任的终端。
3. **WinRM 安全开关固化**：`WINRM_TLS=validate` + `WINRM_HTTPS_ONLY=1` 为默认，Windows 自签证书须配到**服务端** CA bundle（见 §8.1）；确需放宽才临时改回 `ignore`/允许 5985，并记入验收单。
4. **公钥必须先绑定站点**：`POST /api/ferry/public-keys` 缺 `site_key` 返回 400；换绑/解绑用 `PUT /api/ferry/public-keys/{key_id}`（解绑同时停用），动作进审计。
5. **序号污染止血**：合法包被 `FERRY_E_SEQ_RANGE` 拒绝时用 `python -m app.cli reset-site-seq --site-key <站点> --latest-seq <小于当前值> --reason <原因>`，或调 `POST /api/ferry/sites/{site_key}/reset-seq`。
6. **反代限流**：nginx 与应用层均按 `X-Probe-Key` 分桶，勿改回 `$binary_remote_addr`（否则共用一个桶）。
7. **secret.key 轮换需重启**：`app/security.py` 进程内缓存 secret，替换 `/opt/lmonitorserver/data/secret.key` 后旧进程仍用旧密钥，必须 `sudo systemctl restart lmonitorserver`（容器 `docker compose up -d --force-recreate`）。只吊销单用户优先改密或停用；升级场景用 `python -m app.cli rekey-credentials`。

## 9. 附录：Docker 交付方式与 amd64 镜像构建

Docker 单容器离线包 `lmonitorserver-2.1.0-docker-offline.tar.gz`（arm64 + amd64 镜像，默认 443/80，数据挂载宿主机目录，共用 tag `lmonitorserver:2.1.0`）；Docker 部署/升级/旧库迁移/运维与 amd64 构建见 `docker/README.md` §11.2；裸机升级用 `install.sh --upgrade`。
