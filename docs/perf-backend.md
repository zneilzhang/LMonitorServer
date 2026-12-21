# 后端性能优化报告（phase1-final2 → 本次优化）

24 项页面/接口 P50 **平均改善 56.2%**（两轮 A/B：-58.4%、-56.2%），110 条回归全过；未达标项「包导入」受沙箱 SQLite 提交 I/O 限制（见 §5）。

## 1. 环境与方法

5 vCPU / 9 GB、Linux、Python 3.13.5、uvicorn 单 worker；双实例 `:8400`（internal）与 `:8401`（external），各自 SQLite 单文件（WAL）；基线 `1869e5c`。

种子（`seed.py`，种子 42）：40 台服务器（30 在线 / 4 离线 / 2 无密钥 / 4 不可纳管）、`metrics_raw` 51.8 万点（24h×5s）、`procs_raw` 41.3 万、`heartbeats` 17.3 万、`metrics_agg` 60.5 万（14 天）、连接快照 1200 行、外网 30 台 + 7 天快照 + 720 包 + 400 导入 + 300 审计；同模板复制。

采样：keep-alive，预热 5 + 采样 80（nearest-rank）；上报 30 台 × 1/s × 20 秒。

## 2. 优化前后对比表

单位 ms；样本 80（页面/接口）/600（上报）/6（打包）/24（导入）。

| 接口 | 样本 | 优化前 P50 | 优化后 P50 | P50 变化 | 优化前 P95 | 优化后 P95 | P95 变化 |
|---|---|---|---|---|---|---|---|
| `/`（看板） | 80 | 1.42 | 0.47 | **-66.9%** | 2.03 | 0.51 | -74.8% |
| `/servers` | 80 | 1.32 | 0.53 | **-60.0%** | 1.68 | 0.63 | -62.6% |
| `/history` | 80 | 1.29 | 0.42 | **-67.4%** | 1.37 | 0.45 | -67.2% |
| `/overview` | 80 | 1.33 | 0.41 | **-68.9%** | 1.90 | 0.46 | -76.1% |
| `/ferry/import` | 80 | 1.29 | 0.42 | **-67.4%** | 1.57 | 0.46 | -70.7% |
| `/ferry/pack`（外网） | 80 | 1.30 | 0.44 | **-66.2%** | 1.56 | 0.47 | -69.9% |
| `/assets/dashboard.js` | 80 | 1.34 | 1.05 | -21.6% | 1.66 | 1.16 | -30.1% |
| `/api/live` | 80 | 2.01 | 0.91 | **-54.7%** | 2.74 | 0.96 | -65.0% |
| `/api/live/1` | 80 | 0.69 | 0.56 | -18.7% | 0.72 | 0.82 | +13.2% |
| `/api/servers?page_size=20` | 80 | 1.05 | 0.64 | -39.1% | 1.16 | 0.75 | -34.7% |
| `/api/servers?page_size=100` | 80 | 1.45 | 0.80 | -45.1% | 1.79 | 1.01 | -43.9% |
| `/api/history/1?metric=cpu` 24h | 80 | 5.68 | 0.75 | **-86.8%** | 5.86 | 0.94 | -84.0% |
| `/api/history/1?metric=mem` 24h | 80 | 6.90 | 0.75 | **-89.2%** | 7.29 | 0.81 | -88.9% |
| `/api/history/1?metric=cpu` 30d | 80 | 4.00 | 0.48 | **-88.0%** | 4.10 | 0.56 | -86.4% |
| `/api/history/1/procs` | 80 | 0.76 | 0.47 | -38.1% | 0.79 | 0.52 | -34.0% |
| `/api/overview/top-procs` | 80 | 2.30 | 1.01 | **-56.0%** | 2.35 | 1.10 | -53.3% |
| `/api/overview/links` | 80 | 6.69 | 2.54 | **-62.0%** | 6.93 | 2.74 | -60.4% |
| `/api/external/live` | 80 | 2.56 | 1.01 | **-60.7%** | 2.61 | 1.05 | -59.8% |
| `/api/external/.../trend?range=24h` | 80 | 1.49 | 0.64 | **-57.2%** | 1.53 | 0.68 | -55.6% |
| `/api/ferry/config` | 80 | 1.53 | 1.32 | -14.3% | 1.60 | 1.79 | +12.3% |
| `/api/ferry/imports` | 80 | 1.39 | 0.63 | **-55.0%** | 1.42 | 0.66 | -53.5% |
| `/api/ferry/packages` | 80 | 1.93 | 0.65 | **-66.3%** | 2.58 | 0.90 | -65.4% |
| `/api/ops/audit` | 80 | 1.43 | 0.63 | **-55.9%** | 1.49 | 0.66 | -55.5% |
| `/api/jobs/status` | 80 | 0.64 | 0.36 | -43.3% | 0.66 | 0.39 | -40.6% |
| `POST /api/ingest`（30 并发） | 600 | 14.07 | 3.74 | **-73.4%** | 62.21 | 36.52 | -41.3% |
| 上报吞吐（req/s） | 20.6s | 29.1 | 29.5 | +1.4% | — | — | — |
| `POST /api/ferry/pack` | 6 | 1038.11 | 382.90 | **-63.1%** | 1098.15 | 389.70 | -64.5% |
| `POST /api/ferry/import` | 24 | 16.98 | 20.28 | +19.4%（噪声，见 §5） | 28.93 | 38.63 | +33.6% |

## 3. 逐项优化

1. 索引（`app/db.py`）：新增 `idx_servers_key_hash`、`idx_ferry_pkg_seq`。
2. 会话：`sessions`+`users` 合并为一次 `JOIN`。
3. 配置：`get_all()` 2 秒缓存，写库即失效。
4. 聚合缓存（`app/history.py`）：键含 `MAX(ts)` 数据版本，LRU 96 / TTL 60s。
5. JSON 直出（`app/http_util.py`）：跳过 `jsonable_encoder`。
6. 页面（`app/main.py`）：内存化 + 预压缩 + ETag/304。
7. 中间件：鉴权与安全头合并为 ASGI 中间件。
8. 上报（`app/ingest.py`）：索引取行、线程池写入、快照比对。
9. 打包（`app/ferry.py`）：全量 `GROUP BY` 改逐台流式，upsert 批量。
10. 导入（`app/ferry.py`）：提交 3→1、`executemany`、顺序写、`type()` 校验。
11. 后台任务：复用线程内连接。
12. 正反链（`app/overview.py`）：`IN (...)` 一次取数内存聚合；Top5 逐台查（`IN + 子查询` 退化 414k 行/148ms）。

## 4. SQL 执行计划（直连库，20 次）

| 查询 | 优化前 P50 (ms) | 优化后 P50 (ms) | 优化后执行计划 |
|---|---|---|---|
| 上报密钥查找（旧写法，全表） | 0.019 | 0.019 | `SCAN servers` |
| 上报密钥查找（现写法） | 0.004 | **0.002** | `SEARCH servers USING INDEX idx_servers_key_hash (key_hash=?)` |
| 包列表 `ORDER BY seq DESC LIMIT 20` | 0.506 | **0.043** | `SCAN ferry_packages USING INDEX idx_ferry_pkg_seq` |
| 实时列表（含最新指标 LEFT JOIN） | 0.128 | 0.146 | `SEARCH metrics_raw USING PRIMARY KEY (server_id=? AND ts=?) ...` |
| 历史 raw 24h（cpu） | 3.219 | 3.288 | `SEARCH metrics_raw USING PRIMARY KEY (server_id=? AND ts>? AND ts<?)` + 临时 B 树分组 |
| 历史 raw 24h（mem） | 4.292 | 6.678 | 同上（差异为页缓存冷热，SQL 未变） |
| 历史 agg 30d（cpu） | 3.832 | 3.951 | `SEARCH metrics_agg USING PRIMARY KEY ...` + 临时 B 树分组 |
| 进程最新快照 | 0.003 | 0.002 | `SEARCH procs_raw USING PRIMARY KEY (server_id=?)` |
| 正反链连接 | 0.025 | 0.026 | `SEARCH conns USING PRIMARY KEY (server_id=?)` |
| 外网服务器列表 | 0.086 | 0.085 | `SEARCH ext_metrics_raw USING COVERING INDEX idx_ext_raw_ts` |
| 外网趋势 | 0.063 | 0.063 | `SEARCH ext_metrics_raw USING PRIMARY KEY (site_key=? AND ext_id=? AND snapshot_ts>?)` |

历史聚合 SQL 与计划未变，5~7ms 库内成本仍在；页面收益来自 §3.4 缓存。

## 5. 回归与未达标项

`regress.py` 双实例跑 110 条：**110 通过 / 0 失败**——认证 14、安全 5、CRUD 14、上报 11、实时 6、历史 11、总览 4、外网 5、摆渡 20、运维 12、其它 8；跨站写与只读写均 403。

`POST /api/ferry/import`（24 个不同 seq 包）16.98→20.28ms，**未改善**，瓶颈为存储 I/O：

| 证据 | 数值 |
|---|---|
| 同代码放 tmpfs（`/dev/shm`） | P50 **8.8ms** / 9.6ms（基线） |
| 同代码在沙箱 overlay 卷 | P50 **17.7ms** / 18.2ms（3 轮中位数） |
| 单次写事务提交（750 指标 + 40 服务器 + 聚合） | **~7.7ms**（tmpfs 0.03ms） |
| 单次 `fsync`（8KB） | **~1.0ms**（tmpfs ~0.005ms） |
| 应用侧解析+校验/写入+提交 | 4.2→3.4ms（-19%）/ 18.4→13.3ms（-28%） |
| 3 轮交替 A/B（每轮 12 包） | 基线 18.21/17.92/19.18 → 优化 17.57/17.70/19.62 |

结论：「SQLite 单文件 + 崩溃不丢数据 + 验签摘要」下导入下限由存储决定（提交约 7.7ms，占 40% 以上）。

## 6. 复现

```bash
for w in wheels/x86_64/*.whl; do python3 -m zipfile -e "$w" vendor/; done

PYTHONPATH=vendor LMONITORSERVER_DB=/tmp/perf/templates/int.db python3 tools/perf/seed.py --mode internal
PYTHONPATH=vendor LMONITORSERVER_DB=/tmp/perf/templates/ext.db python3 tools/perf/seed.py --mode external

PYTHONPATH=vendor python3 tools/perf/prepare.py --run-dir /tmp/perf/base --packages 24
cp -r /tmp/perf/base /tmp/perf/opt

cd /path/to/baseline-worktree && SAMPLES=80 PACKAGES=/tmp/perf/base/pkgs bash tools/perf/run_bench.sh /tmp/perf/base baseline /tmp/perf/before.json
cd /path/to/optimized && SAMPLES=80 PACKAGES=/tmp/perf/opt/pkgs bash tools/perf/run_bench.sh /tmp/perf/opt optimized /tmp/perf/after.json

python3 tools/perf/compare.py --before /tmp/perf/before.json --after /tmp/perf/after.json --out /tmp/perf/compare.md
python3 tools/perf/sqlplan.py --db /tmp/perf/opt/int/lmonitorserver.db --out /tmp/perf/plan.json

PYTHONPATH=vendor python3 tools/perf/prepare.py --run-dir /tmp/perf/reg --packages 24
bash tools/perf/run_regress.sh /tmp/perf/reg /tmp/perf/regress.md
```

## 7. 交付要点

- 无新增依赖；库仍 SQLite 单文件（WAL）；`app/static` 未改；契约不变。新增 `app/http_util.py`、`tools/perf/*`。