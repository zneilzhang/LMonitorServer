# LMonitorServer 离线安装测试报告

2026-12-12 实测 `lmonitorserver-1.3.0-offline.tar.gz`

> 历史报告（1.3.0 / openEuler 24.03，Python 3.11）：当前交付支持 Python 3.11–3.14，wheel 每架构基础 41 文件 / 23 发行包，补 WinRM/Web SSH 后 56 文件 / 38 发行包，见 `packaging/README.md` §11。

## 1. 测试环境

| 项 | 值 |
|---|---|
| 主机 / 客户端 | euler-pc `192.0.2.10`；客户端 192.168.3.x 经网关访问 |
| 系统 / Python | openEuler 24.03 (LTS-SP3) aarch64（8 核 Cortex-A53 / 16 GB）；Python 3.11.6（含 sqlite3） |
| 预装/残留 | nginx、pip3 无；openssl、sqlite3、curl 有；无 `/opt/lmonitorserver` 与服务 |

## 2. 离线验证

nft 仅 drop 53/80/443：`curl https://pypi.org/simple/`、清华镜像均 `Could not resolve host`，`getent hosts pypi.org` 无输出。

## 3. 安装过程

`cd /tmp && tar xzf lmonitorserver-1.3.0-offline.tar.gz && cd lmonitorserver-1.3.0-offline && sudo bash install.sh --ip 192.0.2.10`

全部通过（8.0 秒，退出码 0）：`sha256sum -c` OK；前置检查 `openEuler｜aarch64｜Python 3.11`；建用户 lmonitorserver；23 wheel 解包到 `/opt/lmonitorserver/vendor`（不调 pip）；`数据库已初始化`；管理员 `admin`（REDACTED）；证书 `SAN: 192.0.2.10, localhost`；模式 `direct`（无 nginx，应用直连 TLS）。

## 4. 安装后验证

`is-active`/`is-enabled` ok；443/80 由 `python3` 监听，无 nginx；`vendor` 49 MB，无 venv/pip3。`/api/health` 200 `{"ok":true}`、`/login` 200、`/install/linux.sh` 200、`http://<IP>/login` 301 → HTTPS、未登录 `/api/live` 401。

功能链路：登录 ok；新增服务器 id=1 生成安装命令（`curl -fsSk https://192.0.2.10/install/linux.sh ...`，取自 `LMONITORSERVER_PUBLIC_BASE`）；断网下探针装成功、`上报成功：ok=True server_id=1`；看板 `online`；落库 `servers=1`/`metrics_raw=11`/`procs_raw=55`；重启自恢复；无密钥 401；200 并发限流 59 通过 + 141 个 429。

## 5. 缺陷与修复

| # | 问题 | 现象 | 修复 |
|---|---|---|---|
| 1 | 数据库属主错误 | `init-db` 以 root 执行，服务启动报 `sqlite3.OperationalError: attempt to write a readonly database` | 以服务用户执行 CLI，建库后 `chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/data` |
| 2 | 证书脚本异常 | `gen_cert.py` 打印 SAN 时 `TypeError`（IPv4Address 未转 str） | 改为 `str(getattr(s, "value", s))` |
| 3 | 重装管理员已存在 | 重装因 `create-admin` 失败中断 | 装前查 `users` 表，已存在则跳过 |

已修复重打包。

## 6. 已知限制

1. 只实测 cp311；当前交付含 cp311–cp314 与 abi3/py3 wheel，3.9/3.10 需升级解释器或改用 Docker 包。
2. 直连模式下 TLS、gzip、80→443、限流由应用承担，压力大时装 nginx 反代。
3. IPv6 不可用时工具默认走 IPv6（本次 `curl` 需 `-4`）；自签证书需浏览器手工信任；只验证 Linux 探针，macOS 未测、Windows 未在真实主机验证。

**通过**：8 秒装完，登录、上报、看板、限流、重启自恢复正常，未下载互联网资源。
