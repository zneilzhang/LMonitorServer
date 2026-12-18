# LMonitorServer 离线安装测试报告

测试日期：2026-12-12　测试人：项目架构负责人
被测包：`lmonitorserver-1.3.0-offline.tar.gz`（26 MB，100 个条目，46 个 wheel）
包校验：`8487c8ff8a7a30a9a651c43f1e2d2958c512235edcaa41423f8081830508cfad`（测试时版本，最终包见交付说明）

## 1. 测试目标

在**重置后的干净 OpenEuler 服务器**上，用完全离线的方式安装整套系统，验证：

1. 不依赖互联网（不下载任何本项目所需资源）
2. 不依赖目标机预装 nginx / pip / venv / openssl 命令
3. 安装后可正常登录、接入探针、看板出现真实指标

## 2. 测试环境

| 项 | 值 |
|---|---|
| 主机 | euler-pc，`192.0.2.10` |
| 操作系统 | openEuler 24.03 (LTS-SP3)，aarch64（8 核 Cortex-A53 / 16 GB） |
| Python | 3.11.6（系统自带，含 sqlite3 模块） |
| 预装组件检查 | **nginx：无**、**pip3：无**、openssl：有、sqlite3：有、curl：有 |
| 旧系统残留 | 无 `/opt/lmonitorserver`，`lmonitorserver` 服务不存在，用户 `lmonitorserver` 不存在 |
| 客户端 | 与服务器不同网段（192.168.3.x），经网关访问 |

## 3. 离线模拟方式与证据

为避免只"声称离线"，测试期间主动切断服务器出站流量：

```
nft add table inet lmonitorserver_test
nft add chain inet lmonitorserver_test out { type filter hook output priority 0 ; }
nft add rule inet lmonitorserver_test out ip daddr 127.0.0.0/8 accept        # 保留回环
nft add rule inet lmonitorserver_test out ip daddr 192.0.2.10 accept       # 保留本机地址
nft add rule inet lmonitorserver_test out udp dport 53 drop                  # 断 DNS
nft add rule inet lmonitorserver_test out tcp dport 53 drop
nft add rule inet lmonitorserver_test out tcp dport 80 drop                  # 断 HTTP 下载
nft add rule inet lmonitorserver_test out tcp dport 443 drop                 # 断 HTTPS 下载
```

断网验证结果：

| 检查 | 结果 |
|---|---|
| `curl https://pypi.org/simple/` | `Could not resolve host`（失败） |
| `curl https://pypi.tuna.tsinghua.edu.cn/simple/` | `Could not resolve host`（失败） |
| `getent hosts pypi.org` | 无输出（DNS 不可用） |
| SSH 管理通道 | 正常（不受影响） |

> 说明：首次尝试用"删除默认路由"模拟断网，导致跨网段 SSH 中断（已由用户恢复）。改用上述仅拦截 80/443/53 的方式，既能证明无外网，又不影响管理通道。

## 4. 安装过程

```bash
cd /tmp && tar xzf lmonitorserver-1.3.0-offline.tar.gz
cd lmonitorserver-1.3.0-offline
sudo bash install.sh --ip 192.0.2.10
```

| 阶段 | 输出摘要 | 结果 |
|---|---|---|
| 解压校验 | `sha256sum -c` → OK | 通过 |
| 前置检查 | `openEuler｜架构 aarch64｜Python 3.11` | 通过 |
| 创建用户与目录 | 已创建系统用户 lmonitorserver | 通过 |
| 离线依赖 | 解包 23 个 wheel 到 `/opt/lmonitorserver/vendor`（不调用 pip） | 通过 |
| 代码与探针 | app / probes / tools 复制完成 | 通过 |
| 数据库 | `数据库已初始化` | 通过 |
| 管理员 | `用户名：admin　密码：REDACTED` | 通过 |
| 证书 | `SAN: 192.0.2.10, localhost`（Python 生成，未用 openssl 命令） | 通过 |
| 模式选择 | `direct`（检测到无 nginx，应用直连 TLS） | 通过 |
| 启动与健康检查 | `{"ok":true,...}` | 通过 |
| **总耗时** | **8.0 秒**，退出码 0 | 通过 |

## 5. 安装后验证

### 5.1 运行状态

| 检查项 | 结果 |
|---|---|
| `systemctl is-active lmonitorserver` | active |
| `systemctl is-enabled lmonitorserver` | enabled（开机自启） |
| 端口监听 | `0.0.0.0:443`、`0.0.0.0:80` 均由 `python3`（lmonitorserver 用户）监听，**无 nginx 参与** |
| 证书 SAN | `IP Address:192.0.2.10, DNS:localhost` |
| 依赖形态 | `/opt/lmonitorserver/vendor`（49 MB），**无 venv、系统无 pip3** |

### 5.2 接口与页面（经 HTTPS）

| 路径 | 状态 |
|---|---|
| `/api/health` | 200 `{"ok":true}` |
| `/login` | 200 |
| `/install/linux.sh` | 200（6579 B） |
| `/install/windows.ps1` | 200（17662 B） |
| `/assets/dashboard.js` | 200 |
| `http://<IP>/login` | 301 → `https://<IP>/login` |
| 未登录 `/api/live` | 401 |

### 5.3 功能链路

| 检查项 | 结果 |
|---|---|
| 管理员登录 | `{"ok":true,"username":"admin"}` |
| 新增服务器 | id=1，安装命令为 `curl -fsSk https://192.0.2.10/install/linux.sh ...`（地址取自 `LMONITORSERVER_PUBLIC_BASE`） |
| 探针安装（断网状态下） | 从本机服务端下载并安装成功，`lmonitorserver-probe` active |
| 探针上报 | `上报成功：ok=True server_id=1`，5 秒一次 |
| 看板状态 | `online`，`arch=aarch64`、`model=Cortex-A53`、`vendor=ARM` |
| 真实指标 | CPU 0.6%、内存 0.48/15.59 GB、↓5.0 kb/s、↑3.8 kb/s、运行 2850 秒 |
| Top5 进程 | 5 条，按 CPU 降序 |
| 数据落库 | `servers=1`、`metrics_raw=11`、`procs_raw=55` |
| 服务重启 | `systemctl restart lmonitorserver` 后自动恢复，探针上报连续（200 OK） |
| 无密钥上报 | 401 |
| 单 IP 限流（200 并发） | 59 个 401 通过 + 141 个 429 拦截（应用层限流生效） |

### 5.4 外部客户端访问

从另一个网段的 macOS 客户端：

| 检查 | 结果 |
|---|---|
| `https://192.0.2.10/api/health` | 200 |
| `http://192.0.2.10/login` | 301 → HTTPS |
| `https://192.0.2.10/login` | 200 |
| `https://192.0.2.10/install/linux.sh` | 200 |

## 6. 测试中发现并修复的问题

| # | 问题 | 现象 | 修复 |
|---|---|---|---|
| 1 | 数据库属主错误 | 安装脚本以 root 执行 `init-db`，SQLite 文件属主为 root；服务以 `lmonitorserver` 启动时报 `sqlite3.OperationalError: attempt to write a readonly database`，服务启动失败 | 改为以服务用户执行 CLI（`sudo -u lmonitorserver lmonitorserver-cli ...`），并在建库后统一 `chown -R lmonitorserver:lmonitorserver /opt/lmonitorserver/data`；随后从干净环境重测通过 |
| 2 | 证书脚本打印异常 | `gen_cert.py` 生成证书后打印 SAN 时 `TypeError`（IPv4Address 未转 str），导致脚本非零退出 | 改为 `str(getattr(s, "value", s))`，重测正常 |
| 3 | 重复安装时管理员已存在 | 重装会因 `create-admin` 失败而中断 | 安装前查询 `users` 表，已存在则跳过并提示重置密码命令 |

以上 3 处均已修复并重新打包，本报告的测试结果基于修复后的包。

## 7. 已知限制

1. 包内原生 wheel 为 **cp311**（Python 3.11）；目标机若为 3.9/3.10/3.12，需按 README 第 11 节补对应 abi 的 wheel。
2. 直连模式（无 nginx）下，TLS、gzip、80→443 跳转、限流全部由应用承担；单机压力较大时建议安装 nginx 走反代模式。
3. 服务器 IPv6 不可用时，某些工具默认走 IPv6 会失败（本次测试中 `curl` 需加 `-4`）；与本系统无关。
4. 本次只验证了 Linux 探针（同机接入）；macOS 探针与 Windows 探针未在本次离线安装测试范围内（Windows 探针仍未在真实 Windows 主机验证）。
5. 自签证书需在浏览器手工信任，属预期行为。

## 8. 结论

**通过。** 在无 nginx、无 pip、无 venv 的干净 OpenEuler 24.03（aarch64）上，切断 DNS 与 80/443 出站后，使用单个离线包在 **8 秒**内完成安装，登录、服务器管理、探针安装上报、看板指标、限流与重启自恢复全部正常。安装过程未从互联网下载任何内容。
