#!/usr/bin/env python3
"""对比两次基准结果，输出 Markdown 表（P50/P95 与变化百分比）。

用法：python3 tools/perf/compare.py --before /tmp/perf/out-before.json \
        --after /tmp/perf/out-after.json --out /tmp/perf/compare.md
"""
import argparse
import json


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def pct(before, after):
    if not before:
        return "—"
    delta = (after - before) / before * 100.0
    return "%+.1f%%" % delta


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", required=True)
    parser.add_argument("--after", required=True)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    before = load(args.before)
    after = load(args.after)

    def index(run):
        # from/to 用的是运行时刻的时间戳，跨两次运行必然不同：用跨度归一化后再配对
        def normalise(path):
            from_ts = to_ts = None
            parts = []
            for part in path.split("&"):
                if part.startswith("from="):
                    from_ts = part.split("=", 1)[1]
                elif part.startswith("to="):
                    to_ts = part.split("=", 1)[1]
                else:
                    parts.append(part)
            if from_ts and to_ts:
                try:
                    parts.append("span=%ds" % (int(to_ts) - int(from_ts)))
                except ValueError:
                    parts.append("span=?")
            return "&".join(parts)

        return {(item["method"], normalise(item["path"])): item for item in run["items"]}

    b, a = index(before), index(after)
    lines = ["| 类别 | 接口 | 样本 | 优化前 P50 (ms) | 优化后 P50 (ms) | P50 变化 | "
             "优化前 P95 (ms) | 优化后 P95 (ms) | P95 变化 |",
             "|---|---|---|---|---|---|---|---|---|"]
    p50_deltas = []
    for key in b:
        if key not in a:
            continue
        item_b, item_a = b[key], a[key]
        p50_deltas.append((item_b["total_p50"] - item_a["total_p50"]) / item_b["total_p50"] * 100)
        lines.append("| %s | `%s` | %d | %.2f | %.2f | %s | %.2f | %.2f | %s |" % (
            item_b.get("kind", ""), item_b["path"], item_b["samples"],
            item_b["total_p50"], item_a["total_p50"], pct(item_b["total_p50"], item_a["total_p50"]),
            item_b["total_p95"], item_a["total_p95"], pct(item_b["total_p95"], item_a["total_p95"])))

    for label, key in (("上报 ingest", "ingest"), ("打包 pack", "pack"), ("导入 import", "import")):
        ib, ia = before.get(key), after.get(key)
        if not ib or not ia:
            continue
        lines.append("| %s | `%s` | %s | %.2f | %.2f | %s | %.2f | %.2f | %s |" % (
            "执行", ib["path"], ib.get("samples"), ib["total_p50"], ia["total_p50"],
            pct(ib["total_p50"], ia["total_p50"]), ib["total_p95"], ia["total_p95"],
            pct(ib["total_p95"], ia["total_p95"])))
        if key == "ingest":
            lines.append("| 执行 | `ingest 吞吐 (req/s)` | %s | %.1f | %.1f | %s | — | — | — |" % (
                ib.get("duration_s"), ib["rps"], ia["rps"], pct(ib["rps"], ia["rps"])))

    mean = sum(p50_deltas) / len(p50_deltas) if p50_deltas else 0
    lines.append("")
    lines.append("接口 P50 平均改善：**%.1f%%**（%d 项）" % (mean, len(p50_deltas)))
    text = "\n".join(lines)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")


if __name__ == "__main__":
    main()
