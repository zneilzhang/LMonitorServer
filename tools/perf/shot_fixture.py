#!/usr/bin/env python3
"""截图对比用的时钟稳定化夹具：把「相对当前时间」的字段改成整小时级别的固定偏移。

为什么需要：首屏截图像素级比对要求两次运行（优化前/后）渲染出的文案完全一致，
而卡片里的「最近心跳 N 分钟前」「最近 N 分钟前」是随时间变化的。把 last_seen /
快照时间统一改到「整小时前」，两次运行只要落在同一小时内就渲染出同一串文字，
同时不改变布局与状态判定（仍然是 offline，仍走原有阈值逻辑）。

用法：python3 tools/perf/shot_fixture.py <run-dir>
"""
import os
import sqlite3
import sys
import time


def main():
    run_dir = os.path.abspath(sys.argv[1])
    now = int(time.time())
    changed = []
    for name in ("int", "ext"):
        path = os.path.join(run_dir, name, "lmonitorserver.db")
        if not os.path.isfile(path):
            continue
        conn = sqlite3.connect(path)
        # 卡片「最近心跳」：2 小时前起，按 id 每分钟递增（文案稳定在「2 小时前」）
        conn.execute("UPDATE servers SET last_seen = ? - id * 60 WHERE last_seen IS NOT NULL",
                     (now - 7200,))
        # 外网快照时间：1 小时前（文案稳定在「1 小时前」，且不触发 data_stale 提示）
        conn.execute("UPDATE ferry_sites SET last_snapshot_ts = ?, last_import_ts = ?",
                     (now - 3600, now - 3300))
        conn.commit()
        conn.close()
        changed.append(path)
    print("fixture applied:", ", ".join(changed))


if __name__ == "__main__":
    main()
