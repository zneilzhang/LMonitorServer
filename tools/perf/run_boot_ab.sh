#!/usr/bin/env bash
# 完整首屏加载 A/B：优化前(final2) vs 优化后，四种条件各跑一遍。
# 用法：bash tools/perf/run_boot_ab.sh
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BASE_SRC="${BASE_SRC:-/tmp/work/base}"      # final2 工作树
OPT_SRC="${OPT_SRC:-$ROOT}"                  # 当前优化分支
OUT_DIR="${OUT_DIR:-/tmp/perf/boot/ab}"
mkdir -p "$OUT_DIR"

run_pair() {  # $1=条件 $2=样本数
  local cond="$1" samples="$2"
  local dir="$OUT_DIR/$cond"
  rm -rf "$dir"
  PYTHONPATH="$ROOT/vendor" python3 "$ROOT/tools/perf/prepare.py" --run-dir "$dir/base" --packages 2 >/dev/null
  cp -r "$dir/base" "$dir/opt"
  bash "$ROOT/tools/perf/run_boot.sh" "$BASE_SRC" "$dir/base" "before-$cond" \
    "$OUT_DIR/before-$cond.json" "$cond" "$samples" >/dev/null 2>&1
  bash "$ROOT/tools/perf/run_boot.sh" "$OPT_SRC" "$dir/opt" "after-$cond" \
    "$OUT_DIR/after-$cond.json" "$cond" "$samples" >/dev/null 2>&1
  echo "done $cond"
}

run_pair none 15
run_pair rtt40n 15
run_pair rtt40 12
run_pair slow3g 8

python3 - "$OUT_DIR" <<'PY'
import json, sys, os
out = sys.argv[1]
rows = []
for cond in ("none", "rtt40n", "rtt40", "slow3g"):
    b = json.load(open(os.path.join(out, "before-%s.json" % cond)))
    a = json.load(open(os.path.join(out, "after-%s.json" % cond)))
    for key in ("ttfb", "fcp", "card", "cardInsert", "load", "criticalRequests", "criticalBytes"):
        bb, aa = b["summary"][key]["median"], a["summary"][key]["median"]
        rows.append((cond, key, bb, aa))
print("%-8s %-16s %10s %10s %9s" % ("条件", "指标", "优化前", "优化后", "变化"))
for cond, key, bb, aa in rows:
    if bb is None or aa is None:
        continue
    print("%-8s %-16s %10.1f %10.1f %8.1f%%" % (cond, key, bb, aa, (aa - bb) / bb * 100))
PY
