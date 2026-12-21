# LMonitorServer 裸机完全离线安装包

版本：2.1.0　冻结版本日期：2026-12-22 00:42:01 +0800

完全离线：依赖以多版本 wheel 内置，按当前 ABI 解包到 `/opt/lmonitorserver/vendor`（不调用 pip、不联网）；证书用内置 `cryptography` 生成。OpenEuler 24.03 LTS（Python 3.11）与 Ubuntu 24.04 LTS+（3.12–3.14）开箱即用，无需预装 nginx/pip/venv/sudo；nginx 与防火墙自动适配两家发行版。

## 0. 部署前必读

命令均在解压后的 `lmonitorserver-2.1.0-offline/` 内执行。

1. 校验 `sha256sum -c lmonitorserver-2.1.0-offline.tar.gz.sha256`
2. 端口空闲 `ss -lntp | grep -E ':(80|443)\b'`，root 安装；firewalld：`firewall-cmd --permanent --add-service=https --add-service=http && firewall-cmd --reload`；ufw：`sudo ufw allow 443/tcp && sudo ufw allow 80/tcp`
3. `--ip` 须探针可达（证书 SAN、探针命令、`LMONITORSERVER_PUBLIC_BASE`）；换地址见 §4
4. 装后验证：`systemctl status lmonitorserver` 为 `active`、`curl -sk https://127.0.0.1/api/health` 200、`https://<IP>/` 与 `/overview` 可开、探针上报后看板在线
5. 密码只打印一次；改密 `sudo /opt/lmonitorserver/bin/lmonitorserver-cli set-password --username admin --password '新密码'`；密钥轮换后须重跑安装命令，否则 401
6. `data/lmonitorserver.db` 与 `/etc/lmonitorserver/ssl/` 勿删，升级前先备份（§8）；升级用 `sudo bash install.sh --ip <原地址> --upgrade`，勿删 `/opt/lmonitorserver` 重建
7. 自签告警正常，可导入 `/etc/lmonitorserver/ssl/lmonitorserver.crt`；限制 443/80 来源、定期换密码

## 1. 包结构

```
lmonitorserver-2.1.0-offline/
├── README.md  VERSION  install.sh      # 本文件、版本、一键安装脚本
├── requirements.txt  app/  probes/     # 依赖清单、服务端、三平台探针
├── tools/gen_cert.py  deploy/  docs/   # 证书生成、systemd/nginx 参考配置、项目文档
└── wheels/aarch64/  wheels/x86_64/     # 各 41 个 wheel（含 cp311–cp314）
```

## 2. 环境要求

OpenEuler 24.03 LTS / Ubuntu 24.04 LTS 及以上（x86_64/aarch64，需 systemd）；Python 3.11–3.14（两系统默认 3.11/3.12），含 sqlite3 与 ssl；root；443/80；约 300 MB。OpenEuler 22.03、Ubuntu 22.04 自带 3.9/3.10，需先升级 Python 或改用 Docker 包。nginx 可选；不需要 pip、venv、openssl、sqlite3 命令行与外网。

## 3. 安装与参数

```bash
tar xzf lmonitorserver-2.1.0-offline.tar.gz -C /root
cd /root/lmonitorserver-2.1.0-offline
sudo bash install.sh --ip 192.168.10.20      # 随后访问 https://192.168.10.20（自签 → 高级 → 继续访问）
```

脚本自动建用户与目录、解包 wheel、建库建管理员、生成证书、写 `lmonitorserver.service` 并启动、健康检查、放行防火墙。

| 参数 | 说明 |
|---|---|
| `--ip <IP或域名>` | 对外地址；不填自动探测出口 IPv4 |
| `--admin-password <密码>` | 初始密码；不填随机生成并打印 |
| `--admin-user <用户名>` | 默认 `admin` |
| `--mode auto\|nginx\|direct` | 默认 `auto` |
| `--https-port <端口>` | 默认 443 |
| `--upgrade` | 保留库与账号，只换代码与依赖 |

部署模式：**nginx 反代**（应用绑 `127.0.0.1:8080`，nginx 负责 443/TLS/限流/gzip）；**直连 TLS**（应用绑 `0.0.0.0:443`，自带 gzip 与 80→443 跳转）。

## 4. IP / 域名

`--ip` 影响证书 SAN、探针命令（`LMONITORSERVER_PUBLIC_BASE=https://<IP>[:端口]`）、页面 301 与帮助页模板（`location.origin`）；域名写 `--ip monitor.example.com`，证书写 `DNS:monitor.example.com`。NAT 填映射地址并在出口把 443 映射到本机 443。重跑安装脚本即重签证书、不动数据：`sudo bash install.sh --ip 新IP或域名 --upgrade`；`--upgrade` 也适合换 nginx/直连模式。证书可用 `tools/gen_cert.py --ip <地址> --hostname <主机名> --out /etc/lmonitorserver/ssl/lmonitorserver.crt --key /etc/lmonitorserver/ssl/lmonitorserver.key` 单独重签，之后 `chown root:lmonitorserver`、`chmod 640` 私钥并 `systemctl restart lmonitorserver`。

## 5. 账号与安全默认值

默认 `admin`，密码安装结束打印；会话 12 小时，连续 5 次密码错误锁定 10 分钟。CLI：`lmonitorserver-cli set-password`、`create-admin`。systemd 单元环境：
```ini
Environment=LMONITORSERVER_WINRM_TLS=validate
Environment=LMONITORSERVER_WINRM_HTTPS_ONLY=1
Environment=LMONITORSERVER_TRUST_PROXY=1                    # nginx 模式；直连为 0
Environment=LMONITORSERVER_TRUSTED_PROXIES=127.0.0.1/32,::1/128
```
Windows 自签证书须把 CA 配到**服务端** bundle：追加 `/opt/lmonitorserver/vendor/certifi/cacert.pem`，或放 `/opt/lmonitorserver/data/` 并设 `REQUESTS_CA_BUNDLE`（`docs/deploy.md` §8.1）；只在 Windows 导入受信存储无效。

## 6. 端口与接入主机

443 页面与 API、80 跳转、8080 后端（仅 nginx 模式，绑 `127.0.0.1`）。探针密钥 24 字节随机 → 48 位 hex，库中仅存 SHA-256 与 6 位指纹；鉴权 `X-Probe-Key`，同机 1 秒内重复上报 429，单 IP 60 次/秒；上报体上限 1 MB；未登录跳 `/login`，业务 API 返回 401。
「服务器管理」新增服务器 → 复制一次性安装命令（密钥只显示一次）→ 目标机 root 执行：Linux `linux.sh`（systemd，需 python3）、macOS `macos.sh`（launchd）、Windows `windows.ps1`（计划任务）；Android/鸿蒙仅登记不采集。

```bash
curl -fsSk https://<你的IP>/install/linux.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://<你的IP> --key <探针密钥>
```

## 7. 目录与数据保留

`/opt/lmonitorserver/`：`app/`、`probes/`、`vendor/`、`tools/gen_cert.py`、`bin/lmonitorserver-cli`、`data/lmonitorserver.db`（WAL）、`logs/jobs.log`、`backup/`。保留期：原始指标/进程/心跳 7 天，分钟聚合 90 天。

## 8. 备份与恢复

自动备份每日一次 `backup/lmonitorserver-YYYYMMDD.db`，留 7 份；手工留档用 `manual-*` 前缀。在线备份与恢复：

```bash
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && PYTHONPATH=/opt/lmonitorserver/vendor python3 -c "from app.jobs import run_job; print(run_job(\"backup\"))"'
sudo systemctl stop lmonitorserver
sudo cp /opt/lmonitorserver/backup/lmonitorserver-20261212.db /opt/lmonitorserver/data/lmonitorserver.db
sudo rm -f /opt/lmonitorserver/data/lmonitorserver.db-wal /opt/lmonitorserver/data/lmonitorserver.db-shm
sudo chown lmonitorserver:lmonitorserver /opt/lmonitorserver/data/lmonitorserver.db && sudo systemctl start lmonitorserver
```

## 9. 升级与卸载

升级：`tar xzf lmonitorserver-新版本-offline.tar.gz -C /root && cd lmonitorserver-新版本-offline && sudo bash install.sh --ip 原地址 --upgrade`；旧 `app/` 先备份为 `/opt/lmonitorserver/app.bak.<时间戳>`，再替换代码、重建 `vendor/`、重启。

卸载：

```bash
sudo systemctl disable --now lmonitorserver
sudo rm -f /etc/systemd/system/lmonitorserver.service && sudo systemctl daemon-reload
sudo rm -rf /opt/lmonitorserver /etc/lmonitorserver && sudo userdel lmonitorserver
```

## 10. 常见问题

| 现象 | 处理 |
|---|---|
| 未找到 python3 / 缺 sqlite3 模块 | 用 ISO/本地源安装完整 python3 后重试 |
| 证书告警 | 自签正常；「高级→继续访问」或导入 `/etc/lmonitorserver/ssl/lmonitorserver.crt` |
| 443 起不来 / 页面 502 | `ss -lntp \| grep 443` 查占用；`systemctl status lmonitorserver`、`journalctl -u lmonitorserver -n 50` |
| 探针 401 / 看板离线 | 管理页轮换后重跑安装命令；查目标机到 `https://<IP>` 443 连通性 |

## 11. 离线依赖（wheels）

- `requirements.txt`：`fastapi==0.167.0`、`uvicorn[standard]==0.56.0`、`cryptography==42.0.8`
- 数量口径：基础每架构 **41 个 wheel 文件 / 23 个发行包**（多 ABI 变体，两架构合计 82 文件）；补一期 WinRM/Web SSH 可选依赖（`phase1/backend/fetch-wheels.sh`，每架构 15 个）后为 **56 文件 / 38 发行包**，两架构数量应一致。
- 兼容性：`manylinux_2_17/2_28`（glibc ≥ 2.28），覆盖 `cp311`–`cp314` 原生扩展 + `abi3`/`py3-none-any`，要求 Python ≥ 3.11；OpenEuler 24.03（3.11）、Ubuntu 24.04（3.12）及 3.13/3.14 开箱即用。
- 安装方式：按 ABI 筛选后用 `python3 -m zipfile -e` 解包到 `vendor/`，不调用 pip（原生包含 `pydantic-core`、`uvloop`、`httptools`、`websockets`、`cffi`、`cryptography`、`pyyaml` 等）。Docker 交付见 `docker/README.md` §11.2，共用 `app/`、`probes/` 与数据库结构。
