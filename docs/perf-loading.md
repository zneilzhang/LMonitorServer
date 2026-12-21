# 首屏加载性能专项（前后端合并 + 加载侧补齐）

合并前后端补丁后加载侧仍差「降低 50%」，本专项补齐内联渲染、静态预压缩与长缓存、CSS 内联。

## 1. 结论（主口径 rtt40n，15 样本）

| 指标 | 优化前 | 优化后 | 变化 | 目标 −50% |
|---|---|---|---|---|
| 首屏卡片可见 | 228.0 ms | 101.9 ms | **−55.3%** | 达标 |
| load | 163.2 ms | 73.7 ms | **−54.8%** | 达标 |
| 关键请求数 | 11 | 1 | **−90.9%** | 达标 |
| 首屏字节 | 70.4 KB | 21.4 KB | **−69.7%** | 达标 |
| FCP | 152.0 ms | 116.0 ms | −23.7% | 未达标 |
| TTFB | 41.9 ms | 41.8 ms | −0.2% | 未达标 |
| 首卡插入 DOM | 199.6 ms | 65.1 ms | −67.4% | 达标 |

执行侧 `bench.py` 24 项 P50 平均改善 **55.9%**。

## 2. 基准方法

`boot_bench.js`（CDP 直连 Chrome）+ `run_boot.sh` + `run_boot_ab.sh`；禁缓存并回 `about:blank`，15 次中位数（弱网 8、4x CPU 12）；指标取 Paint Timing、首卡插入后两帧、首卡前请求数、控制台错误；条件 `slow3g` 为 150ms/1.5Mbps/4x CPU；种子 40 台 / 51.8 万点 / 24 包。

## 3. 变更清单

- 服务端：`GET /` 内联 `window.__BOOT__`（live/me/external 三个 payload，契约不变）；`_card_html` 服务端渲染卡片，JS 到位按 `data-sid` 接管；`app.css`+`v2.css` 内联；`StaticAssets` 内存常驻 + 预压缩 + ETag/304，带 `?v=` 给 `max-age=31536000`、否则 300 秒；修复 `idx_ferry_pkg_seq` 建表顺序。
- 前端：`api(path,{boot:true})` 消费 `window.__BOOT__`（用后删除并回落 `fetch`），`dashboard.js` 改 `load` 后注入。

## 4. 全条件对比

| 条件 | 指标 | 优化前 | 优化后 | 变化 |
|---|---|---|---|---|
| none | TTFB | 4.6 ms | 6.2 ms | +34.8% |
| | FCP | 68.0 ms | 72.0 ms | +5.9% |
| | 首卡可见 | 107.3 ms | 60.0 ms | −44.1% |
| | 首卡插入 | 83.6 ms | 19.0 ms | −77.3% |
| | load | 75.8 ms | 22.5 ms | −70.3% |
| | 关键请求 | 11 | 1 | −90.9% |
| rtt40n | TTFB | 41.9 ms | 41.8 ms | −0.2% |
| | FCP | 152.0 ms | 116.0 ms | −23.7% |
| | 首卡可见 | 228.0 ms | 101.9 ms | −55.3% |
| | 首卡插入 | 199.6 ms | 65.1 ms | −67.4% |
| | load | 163.2 ms | 73.7 ms | −54.8% |
| | 关键请求 | 11 | 1 | −90.9% |
| rtt40 | TTFB | 42.2 ms | 42.1 ms | −0.2% |
| | FCP | 230.0 ms | 246.0 ms | +7.0% |
| | 首卡可见 | 403.3 ms | 241.1 ms | −40.2% |
| | 首卡插入 | 311.5 ms | 97.3 ms | −68.8% |
| | load | 288.8 ms | 109.2 ms | −62.2% |
| | 关键请求 | 11 | 1 | −90.9% |
| slow3g | TTFB | 152.2 ms | 152.6 ms | +0.3% |
| | FCP | 506.0 ms | 368.0 ms | −27.3% |
| | 首卡可见 | 940.4 ms | 356.2 ms | −62.1% |
| | 首卡插入 | 865.7 ms | 259.7 ms | −70.0% |
| | load | 714.6 ms | 360.7 ms | −49.5% |
| | 关键请求 | 11 | 1 | −90.9% |

### 4.1 执行侧（40 样本）

| 接口 | 优化前 P50 | 优化后 P50 | 变化 |
|---|---|---|---|
| `/api/live` | 2.37 ms | 1.15 ms | −51.5% |
| `/api/live/1` | 0.97 ms | 0.56 ms | −42.7% |
| `/api/overview/links` | 7.61 ms | 3.29 ms | −56.7% |
| `/api/external/live` | 3.04 ms | 1.37 ms | −55.0% |
| `/api/servers?page_size=20` | 1.36 ms | 0.68 ms | −50.4% |
| `/api/ops/audit?page_size=20` | 1.94 ms | 0.78 ms | −59.6% |
| `/servers` | 1.80 ms | 0.53 ms | −70.4% |
| `/overview` | 1.75 ms | 0.53 ms | −70.0% |
| `/history` | 1.72 ms | 0.55 ms | −68.4% |
| `/ferry/pack` | 1.96 ms | 0.51 ms | −74.2% |
| `/assets/dashboard.js` | 1.70 ms | 0.30 ms | −82.1% |
| `POST /api/ingest` | 43.67 ms | 3.29 ms | −92.5% |
| ingest 吞吐 | 27.2 req/s | 29.5 req/s | +8.5% |

唯一变慢为 `page /`（1.88→2.53 ms，+34%）：首字节前需做首屏查询。

## 5. 未达标项与下限

- TTFB（−0.2%）：90 字节 JSON（`/api/health`）TTFB **42.1 ms** 与看板持平，服务端仅 0.3 ms；再降需 RTT ≤ 20 ms。
- FCP（−23.7%）：90 字节 JSON 的 FCP **76.0 ms**（纯首帧下限），116 ms 中解析绘制仅 40 ms。
- 4x CPU 首卡可见（−40.2%）：`dashboard.js`（112 KB）解析被放大。
- 弱网 load（−49.5%）：21 KB / 1.5 Mbps ≈ 112 ms 不可压。

## 6. 回归与验收

110 条验收 **110/110 通过**：主链路（82 打包 → 83 校验 → 84 gzip → 86 篡改拒收 → 87 导入 → 88 重复 → 89 快照刷新）、安全 18、摆渡 20、公钥 78/86、密钥 16/17、缓存 18/108；1366×768 **0 像素差异**；`consoleErrors = 0`。

## 7. 复现

```bash
PYTHONPATH=vendor python3 tools/perf/seed.py --mode internal
git worktree add /tmp/work/base 82af76f
bash tools/perf/run_boot_ab.sh
PYTHONPATH=vendor python3 tools/perf/prepare.py --run-dir /tmp/perf/api-base --packages 2
cp -r /tmp/perf/api-base /tmp/perf/api-opt
SRC=/tmp/work/base SAMPLES=40 bash tools/perf/run_bench.sh /tmp/perf/api-base before /tmp/perf/api-before.json
SAMPLES=40 bash tools/perf/run_bench.sh /tmp/perf/api-opt after /tmp/perf/api-after.json
python3 tools/perf/compare.py --before /tmp/perf/api-before.json --after /tmp/perf/api-after.json
PYTHONPATH=vendor python3 tools/perf/prepare.py --run-dir /tmp/perf/reg --packages 24
bash tools/perf/run_regress.sh /tmp/perf/reg /tmp/perf/regress.md
```

## 8. 风险与注意

1. `immutable` 须配版本号：改静态文件须同步升 `?v=`。
2. `_card_html` 与 `cardRefs`/`updateCard` 须同套 class 与文案。
