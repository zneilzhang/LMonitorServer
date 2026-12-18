# LMonitorServer 多服务器监控系统 —— 完全离线安装包

版本：0.0.9　冻结版本日期：2026-12-17 22:36:16 +0800　目标平台：OpenEuler / Ubuntu（x86_64 / aarch64）

> **完全离线**：Python 依赖以多版本 wheel 内置，安装时按当前 Python ABI 筛选并直接解包到 `/opt/lmonitorserver/vendor`（不调用 pip、不联网）；
> 证书用内置 `cryptography` 生成（不依赖 openssl 命令）。
> **全新 OpenEuler 24.03 LTS（默认 Python 3.11）与 Ubuntu 24.04 LTS（默认 Python 3.12）可开箱即用**；包内同时提供 cp311/cp312/cp313/cp314 原生 wheel，无需预装 nginx / pip / venv / sudo（脚本优先使用系统自带 `runuser`）；nginx 配置自动适配 OpenEuler（nginx 用户）与 Ubuntu（www-data），防火墙自动适配 firewalld 与 ufw。

---

## 0. 运行命令与必须操作说明（部署前必读）

### 0.1 必须操作说明

1. **校验交付包**：解压前核对校验和：`sha256sum -c lmonitorserver-0.0.9-offline.tar.gz.sha256`。
2. **确认环境**：OpenEuler 24.03 LTS（自带 `python3` 3.11）或 Ubuntu 24.04 LTS 及以上（自带 `python3` 3.12/3.13/3.14），均需含 sqlite3/ssl 模块，以 root 执行安装；确认 443（及直连模式下的 80）端口空闲：`ss -lntp | grep -E ':(80|443)\b'`；启用 firewalld 时安装脚本会自动放行（也可手工 `firewall-cmd --permanent --add-service=https --add-service=http && firewall-cmd --reload`）；Ubuntu 启用 ufw 时安装脚本会自动放行 443/80（也可手工 `sudo ufw allow 443/tcp && sudo ufw allow 80/tcp`）。
3. **`--ip` 必须是探针可达地址**（对外 IP 或域名）：决定证书 SAN、探针安装命令与 `LMONITORSERVER_PUBLIC_BASE`；更换地址/域名见 §4.2（需重签证书并更新探针地址）。
4. **安装后必须验证**：`sudo systemctl status lmonitorserver` 为 `active`；`curl -sk https://127.0.0.1/api/health` 返回 200；浏览器打开 `https://<IP>/` 与 `https://<IP>/overview`；新增服务器并按安装命令部署探针后确认看板在线。
5. **管理员密码**：首次安装随机密码只打印一次，请立即记录并妥善保管；忘记/需修改时执行 `sudo /opt/lmonitorserver/bin/lmonitorserver-cli set-password --username admin --password '新密码'`。
6. **探针命令与密钥轮换**：从「服务器管理」复制安装命令到目标机以 root 执行；**轮换密钥后必须重新下发/重跑安装命令**，否则上报返回 401；离线还可能是目标机无法访问 `LMONITORSERVER_PUBLIC_BASE` 的 443 端口。
7. **数据目录严禁随意删除**：`/opt/lmonitorserver/data/lmonitorserver.db` 与 `/etc/lmonitorserver/ssl/` 为持久化数据；升级、重装、迁移前先备份 `data/lmonitorserver.db`；恢复时先停服务、替换 `lmonitorserver.db`、清理 `-wal`/`-shm` 残留并修正属主（见 §8）。
8. **升级用 `--upgrade`**：用新版本离线包执行 `sudo bash install.sh --ip <原地址> --upgrade`，保留数据库与账号；不要直接删除 `/opt/lmonitorserver` 重建。
9. **安全与证书**：默认自签证书浏览器首次会告警（「高级 → 继续访问」），可将 `/etc/lmonitorserver/ssl/lmonitorserver.crt` 导入信任；限制 443/80 访问来源，定期更换管理员密码。

### 0.2 运行命令速查

```bash
# 首次安装（自动选择 nginx 反代或直连 TLS 模式）
cd /root/lmonitorserver-0.0.9-offline
sudo bash install.sh --ip <目标机对外IP>

# 服务控制与状态
sudo systemctl start lmonitorserver
sudo systemctl stop lmonitorserver
sudo systemctl restart lmonitorserver
sudo systemctl status lmonitorserver
sudo systemctl enable lmonitorserver          # 开机自启（安装脚本默认已启用）

# 日志与健康检查
sudo journalctl -u lmonitorserver -n 100 -f
curl -sk https://127.0.0.1/api/health

# CLI：重置管理员密码 / 确认数据库可打开
sudo /opt/lmonitorserver/bin/lmonitorserver-cli set-password --username admin --password '新密码'
sudo /opt/lmonitorserver/bin/lmonitorserver-cli init-db

# 手动触发在线备份（产物在 /opt/lmonitorserver/backup/）
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && PYTHONPATH=/opt/lmonitorserver/vendor python3 -c "from app.jobs import run_job; print(run_job(\"backup\"))"'

# 升级（先用新版离线包；保留数据库/账号，旧 app 会备份）
sudo bash install.sh --ip <原地址> --upgrade

# 卸载（先备份数据；如需保留数据请勿执行 rm -rf /opt/lmonitorserver）
sudo systemctl disable --now lmonitorserver
sudo rm -f /etc/systemd/system/lmonitorserver.service && sudo systemctl daemon-reload
sudo rm -rf /opt/lmonitorserver /etc/lmonitorserver
sudo userdel lmonitorserver
```

---

## 1. 包内容

```
lmonitorserver-0.0.9-offline/
├── README.md               # 本文件
├── VERSION
├── install.sh              # 一键离线安装脚本（root 执行）
├── requirements.txt        # 依赖清单（与 wheels 对应）
├── app/                    # 服务端代码（FastAPI + 原生前端）
├── probes/                 # Linux / macOS / Windows 探针
├── tools/gen_cert.py       # 自签证书生成（Python + cryptography）
├── deploy/                 # systemd / nginx 参考配置
├── docs/                   # 项目文档
└── wheels/
    ├── aarch64/            # ARM64 依赖（41 个 wheel，含 cp311-cp314 多版本）
    └── x86_64/             # x86 依赖（41 个 wheel，含 cp311-cp314 多版本）
```

---

## 2. 环境要求

| 项 | 要求 | 说明 |
|---|---|---|
| 操作系统 | OpenEuler 24.03 LTS / Ubuntu 24.04 LTS 及以上（x86_64 或 aarch64；需 systemd） | OpenEuler 22.03 若自带 Python 3.9/3.10 需先升级 Python 或改用 Docker 交付包 |
| Python | **3.11–3.14（OpenEuler 24.03 默认 3.11；Ubuntu 24.04 默认 3.12）**，含 sqlite3 与 ssl 模块 | 随包 cp311/cp312/cp313/cp314 + abi3 wheel 开箱即用，安装脚本按 ABI 自动筛选并自检；Ubuntu 22.04 默认 3.10 请先安装 python3.11+ 或改用 Docker 交付包 |
| 权限 | root（`sudo`） | 需要创建用户、写 systemd 与 443 端口 |
| nginx | **可选** | 有则自动用反代模式（OpenEuler 用 `nginx` 用户、Ubuntu 用 `www-data`）；没有则应用自身监听 443（TLS 直连） |
| 端口 | 443（必需）、80（跳转，可选） | 直连模式下两者都由应用监听；防火墙自动适配 firewalld / ufw |
| 磁盘 | 约 300 MB（代码 + vendor） | 数据另计 |

> 不需要：pip、venv、openssl、sqlite3 命令行、外网访问。
> 若目标机连 python3 都没有（极简镜像），请先用系统 ISO/本地仓库安装 python3 后再执行本脚本。

---

## 3. 安装（三步）

```bash
# 1) 上传并解压
tar xzf lmonitorserver-0.0.9-offline.tar.gz -C /root
cd /root/lmonitorserver-0.0.9-offline

# 2) 执行安装（把 IP 换成这台服务器的实际地址）
sudo bash install.sh --ip 192.168.10.20

# 3) 浏览器访问
#    https://192.168.10.20  （自签证书 → 高级 → 继续访问）
```

脚本自动完成：

1. 创建系统用户 `lmonitorserver` 与 `/opt/lmonitorserver/{app,probes,vendor,tools,data,logs,backup,bin}`
2. 把包内 wheel 解包到 `vendor/`（离线，无 pip），并做 `import fastapi, uvicorn, cryptography` 自检
3. 初始化 SQLite 数据库、创建管理员（密码随机或 `--admin-password` 指定）
4. 用 Python 生成自签证书到 `/etc/lmonitorserver/ssl/`（SAN 含 IP 与主机名）
5. 选择部署模式并写入 `lmonitorserver.service`：
   - 有 nginx → 应用监听 `127.0.0.1:8080`，nginx 负责 443/TLS/限流/gzip
   - 无 nginx → 应用直接监听 `0.0.0.0:443`（`--ssl-*`），自带 gzip 与 80→443 跳转
6. 启动服务并做健康检查（用 Python 请求 `https://127.0.0.1/api/health`，不依赖 curl）
7. 若启用了 firewalld，自动放行 443（直连模式另放行 80）

可选参数：

| 参数 | 说明 |
|---|---|
| `--ip <IP或域名>` | 对外访问地址；不填自动探测本机出口 IPv4 |
| `--admin-password <密码>` | 指定初始管理员密码；不填随机生成并打印 |
| `--admin-user <用户名>` | 默认 `admin` |
| `--mode auto\|nginx\|direct` | 部署模式，默认 `auto`（有 nginx 用 nginx） |
| `--https-port <端口>` | HTTPS 端口，默认 443 |
| `--upgrade` | 升级：保留数据库与账号，只替换代码与依赖 |

---

## 4. IP / 域名配置（重点）

### 4.1 `--ip` 影响哪些地方

| 影响面 | 说明 |
|---|---|
| 自签证书 SAN | 证书写入该 IP 与主机名；用其它地址访问会提示证书不匹配 |
| 探针安装命令 | 页面生成的命令中服务端地址取自 `LMONITORSERVER_PUBLIC_BASE`（`https://<IP>[:端口]`） |
| 页面访问 | 通过 `https://<IP>` 访问；HTTP 自动 301 跳转 HTTPS |
| 帮助页命令模板 | 帮助页用浏览器当前地址自动拼接（`location.origin`） |

> **先确定最终访问地址，再决定 `--ip`**。用域名时 `--ip monitor.example.com` 即可，证书会写 `DNS:monitor.example.com`。

### 4.2 更换 IP / 改用域名

推荐重跑安装脚本（会重签证书，不动数据）：

```bash
cd /root/lmonitorserver-0.0.9-offline
sudo bash install.sh --ip 新IP或域名 --upgrade
```

若只想改地址、不重签证书：

```bash
sudo sed -i 's#LMONITORSERVER_PUBLIC_BASE=.*#LMONITORSERVER_PUBLIC_BASE=https://新地址#' /etc/systemd/system/lmonitorserver.service
sudo systemctl daemon-reload && sudo systemctl restart lmonitorserver
# 证书仍为旧地址签发，浏览器会继续告警，需重签或导入信任
```

重签证书（不重装）：

```bash
sudo PYTHONPATH=/opt/lmonitorserver/vendor python3 /opt/lmonitorserver/tools/gen_cert.py \
  --ip 新地址 --hostname "$(hostname)" \
  --out /etc/lmonitorserver/ssl/lmonitorserver.crt --key /etc/lmonitorserver/ssl/lmonitorserver.key
sudo chown root:lmonitorserver /etc/lmonitorserver/ssl/lmonitorserver.key && sudo chmod 640 /etc/lmonitorserver/ssl/lmonitorserver.key
sudo systemctl restart lmonitorserver   # nginx 模式改为 nginx -s reload
```

### 4.3 多网卡 / NAT

- 多网卡：`--ip` 填客户端实际访问到的那个地址。
- NAT：`--ip` 填对外映射地址或域名，并在出口设备把 443 映射到本机 443。
- 探针为**主动出站**上报，目标机只要能访问该地址的 443，无需反向连接。

### 4.4 证书信任（可选）

`/etc/lmonitorserver/ssl/lmonitorserver.crt` 可导入客户端受信任根证书，消除告警。

---

## 5. 登录与账号

- 默认用户名 `admin`；密码在安装结束打印。
- 会话 12 小时；连续 5 次密码错误锁定 10 分钟。
- 命令行工具（不需要 pip/venv）：

```bash
sudo /opt/lmonitorserver/bin/lmonitorserver-cli set-password --username admin --password 新密码
sudo /opt/lmonitorserver/bin/lmonitorserver-cli create-admin --username ops
```

---

## 6. 接入被监控主机

「服务器管理」新增服务器 → 复制一次性安装命令 → 目标机执行（密钥只显示一次）。

| 类型 | 安装方式 |
|---|---|
| OpenEuler / Ubuntu / CentOS | `linux.sh`（systemd），需 python3 |
| macOS | `macos.sh`（launchd） |
| Windows 7/10/11、Server 2016+ | `windows.ps1`（计划任务，管理员 PowerShell） |
| Android / 鸿蒙 | 仅登记，不采集 |

```bash
curl -fsSk https://<你的IP>/install/linux.sh -o /tmp/lmonitorserver-probe.sh \
  && sudo bash /tmp/lmonitorserver-probe.sh --server https://<你的IP> --key <探针密钥>
```

---

## 7. 端口与安全

| 端口 | 用途 | 监听 |
|---|---|---|
| 443 | 页面与 API（HTTPS） | 对外 |
| 80 | HTTP→HTTPS 跳转 | 对外（可关） |
| 8080 | 后端（仅 nginx 模式） | 127.0.0.1 |

- 探针密钥 24 字节随机 → 48 位 hex，库中仅存 SHA-256 与 6 位指纹。
- 上报鉴权 `X-Probe-Key`；同机 1 秒内重复上报 429；单 IP 每秒 60 次上限（应用层内置，无 nginx 同样生效）。
- 上报体上限 1 MB；未登录访问页面跳 `/login`，业务 API 返回 401。

---

## 8. 目录、数据、备份

```
/opt/lmonitorserver/
├── app/       代码      ├── probes/  探针
├── vendor/    解包的 Python 依赖
├── tools/     gen_cert.py
├── bin/       lmonitorserver-cli
├── data/      lmonitorserver.db（WAL）
├── logs/      jobs.log
└── backup/    数据库备份、nginx 原配置、升级前 app 备份
```

- 自动备份：每日一次 `backup/lmonitorserver-YYYYMMDD.db`，保留最近 7 份。
- 手工备份：

```bash
sudo /opt/lmonitorserver/bin/lmonitorserver-cli init-db   # 幂等，可用来确认库可打开
sudo -u lmonitorserver bash -c 'cd /opt/lmonitorserver && PYTHONPATH=/opt/lmonitorserver/vendor python3 -c "from app.jobs import run_job; print(run_job(\"backup\"))"'
```

- 恢复：

```bash
sudo systemctl stop lmonitorserver
sudo cp /opt/lmonitorserver/data/lmonitorserver.db /opt/lmonitorserver/backup/manual-before-restore.db
sudo cp /opt/lmonitorserver/backup/lmonitorserver-20261212.db /opt/lmonitorserver/data/lmonitorserver.db
sudo rm -f /opt/lmonitorserver/data/lmonitorserver.db-wal /opt/lmonitorserver/data/lmonitorserver.db-shm
sudo chown lmonitorserver:lmonitorserver /opt/lmonitorserver/data/lmonitorserver.db
sudo systemctl start lmonitorserver
```

> 手工留档请用 `manual-*` 前缀，避免被自动清理（`lmonitorserver-*.db` 保留 7 份）删除。

数据保留：原始指标/进程/心跳 7 天，分钟聚合 90 天，每小时清理。

---

## 9. 升级与卸载

**升级**：

```bash
tar xzf lmonitorserver-新版本-offline.tar.gz -C /root
cd /root/lmonitorserver-新版本-offline
sudo bash install.sh --ip 原地址 --upgrade
```

会先把旧 `app/` 备份到 `/opt/lmonitorserver/app.bak.<时间戳>`，再替换代码、重建 `vendor/`、重启服务。

**卸载**：

```bash
sudo systemctl disable --now lmonitorserver
sudo rm -f /etc/systemd/system/lmonitorserver.service && sudo systemctl daemon-reload
sudo rm -rf /opt/lmonitorserver /etc/lmonitorserver
sudo userdel lmonitorserver
# nginx 模式如需恢复原配置：从 /opt/lmonitorserver/backup/nginx.conf.orig.* 复制回 /etc/nginx/nginx.conf（删除 /opt/lmonitorserver 前操作）
```

---

## 10. 常见问题

| 现象 | 处理 |
|---|---|
| 提示「未找到 python3」 | 系统未装 python3，用 ISO/本地源安装后重试 |
| 提示「缺少 sqlite3 模块」 | python3 不完整，安装系统完整 python3 包 |
| 浏览器证书告警 | 自签正常现象；点「高级→继续访问」，或导入 `/etc/lmonitorserver/ssl/lmonitorserver.crt` |
| 443 起不来（直连模式） | 端口被占用：`ss -lntp \| grep 443`；或改用 `--mode nginx` |
| 页面 502（nginx 模式） | `systemctl status lmonitorserver`、`journalctl -u lmonitorserver -n 50` |
| 探针日志 401 | 密钥错误或被轮换，服务器管理页轮换后重跑安装命令 |
| 看板一直离线 | 目标机到 `https://<IP>` 443 是否通；查探针服务状态 |
| 扩展信息 CPU 型号/厂家为空 | 目标机是旧探针，重跑安装命令 |
| 升级后页面仍旧 | 强制刷新（Cmd/Ctrl+Shift+R）；服务端已对 HTML 设 no-cache |

---

## 11. 离线依赖说明

- `requirements.txt`：`fastapi==0.167.0`、`uvicorn[standard]==0.56.0`、`cryptography==42.0.8`
- `wheels/<arch>/` 共 41 个 wheel（x86_64 / aarch64 各一份），含原生包：`pydantic-core`、`uvloop`、`httptools`、`watchfiles`、`websockets`、`cffi`、`cryptography`、`pyyaml`
- 安装方式：按当前 Python ABI 筛选出 23 个匹配 wheel，用 `python3 -m zipfile -e` 逐个解包到 `vendor/`，**不调用 pip、不联网**
- 兼容性：wheel 为 `manylinux_2_17/2_28`（glibc ≥ 2.28）并覆盖 `cp311`/`cp312`/`cp313`/`cp314` 原生扩展 + `abi3`/`py3-none-any`
  - OpenEuler 24.03 LTS（Python 3.11）：开箱即用
  - Ubuntu 24.04 LTS（Python 3.12）及后续版本（3.13/3.14）：开箱即用
  - 项目依赖 `fastapi==0.167.0` / `uvicorn==0.56.0` 要求 Python ≥ 3.11；Ubuntu 22.04（Python 3.10）需先安装 python3.11+ 或使用 Docker 交付包
  - 如未来需要其他 Python 版本，可补对应 abi 的原生 wheel（在联网机器执行）：

```bash
pip download -d wheels/x86_64 --no-deps --only-binary=:all: \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux1_x86_64 \
  --python-version 315 --implementation cp --abi cp315 \
  cffi==2.1.1 httptools==0.9.0 pydantic-core==2.50.5 pyyaml==6.0.4 uvloop==0.24.0 websockets==17.4
# aarch64 把 platform 改为 manylinux2014_aarch64 等对应标签
```

---

## 12. Docker 离线交付与 amd64 镜像构建（补充）

本包（`lmonitorserver-0.0.9-offline.tar.gz`）为**裸机离线安装包**（系统 python3 + systemd）；如目标环境使用 Docker，请改用 Docker 离线交付包 `lmonitorserver-0.0.9-docker-offline.tar.gz`（内置 arm64 与 amd64 双架构离线镜像，`install.sh` 按 `uname -m` 自动匹配）。完整 Docker 部署与构建说明见 Docker 交付包内 `README.md` §11.2（本包不包含 Docker 部署指南时，也可从仓库 `docker/README.md` 查阅）。需要自行构建 **amd64 镜像**时的要点摘要：

- **方式 A（推荐）：x86_64 构建机原生构建**

```bash
# 1) 确认 amd64 基础镜像可用（完全离线时先 docker load 导入）
docker pull --platform linux/amd64 python:3.11-slim-bookworm
# 2) 在仓库根目录/交付目录执行（Dockerfile 按 TARGETARCH 自动选用 wheels/x86_64，无需改动）
bash docker/build-offline.sh --platform linux/amd64
# 产物：dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz（同名 .sha256）
# 只补镜像不重打交付包：加 --skip-package
```

- **方式 B：arm64 构建机经 QEMU 交叉构建**

```bash
# 注册 amd64 模拟（离线环境需先导入 tonistiigi/binfmt 镜像，或用系统 qemu-user-static）
docker run --privileged --rm tonistiigi/binfmt --install amd64
ls /proc/sys/fs/binfmt_misc | grep qemu-x86_64
# 注意 --platform，避免拉到宿主机 arm64 manifest
docker pull --platform linux/amd64 python:3.11-slim-bookworm
bash docker/build-offline.sh --platform linux/amd64
# 若需同时打包双架构：先构建/导出 arm64，再构建 amd64，最后
bash docker/build-offline.sh --platform linux/amd64,linux/arm64 --skip-build
```

- **前置检查**：`wheels/x86_64/*.whl` 与 `wheels/aarch64/*.whl` 数量一致（各 23 个 cp311/abi3）；`Dockerfile` 中 `TARGETARCH` 映射（amd64→x86_64，arm64→aarch64）；`packaging/VERSION` 与期望版本（如 0.0.9）一致；磁盘建议 ≥ 3GB。
- **验证产物**：

```bash
docker load -i dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz
docker image inspect --format '{{.Architecture}} / {{.Os}}' lmonitorserver:0.0.9    # 期望 amd64 / linux
# 必须指定 --entrypoint python3，否则默认入口脚本会直接启动服务
docker run --rm --platform linux/amd64 --entrypoint python3 lmonitorserver:0.0.9 \
  -c "import platform, fastapi; print(platform.machine(), fastapi.__version__)"
shasum -a 256 -c dist/docker/images/lmonitorserver-0.0.9-linux-amd64.tar.gz.sha256
```

- **注意**：两架构镜像 tag 均为 `lmonitorserver:0.0.9`，构建请串行并分别导出 tar；构建后若构建机也在运行同 tag 服务，验证完请重新 `docker load` 对应架构 tar 恢复 tag；同机升级请使用 `install.sh --upgrade`（不要在新目录执行全新安装）。

---

## 13. 项目文档

| 文档 | 内容 |
|---|---|
| `docs/architecture.md` | 架构、数据模型、接口契约、部署约定 |
| `docs/prd.md` | 需求与验收标准 |
| `docs/milestones.md` | 里程碑 |
| `docs/usage.md` | 使用帮助 |
| `docs/deploy.md` | 部署运维手册 |
| `docs/acceptance.md` | 验收报告 |
| `docs/memory.md` | 决策与变更记录 |
| `docs/agents.md` | 分工、门禁与核查审计 |
