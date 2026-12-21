#!/usr/bin/env python3
"""性能基线环境准备：从固定种子模板库复制出双实例运行库、交换摆渡公钥、预生成导入包。

模板（只生成一次）：
  LMONITORSERVER_DB=/tmp/perf/templates/int.db python3 tools/perf/seed.py --mode internal
  LMONITORSERVER_DB=/tmp/perf/templates/ext.db python3 tools/perf/seed.py --mode external

每次实测前：
  python3 tools/perf/prepare.py --run-dir /tmp/perf/run1 --packages 12

产物：
  <run-dir>/int/lmonitorserver.db、<run-dir>/ext/lmonitorserver.db
  <run-dir>/int/ferry、<run-dir>/ext/ferry（摆渡工作目录）
  <run-dir>/pkgs/*.lmsnap（外网签名包，供导入基准使用）
  <run-dir>/manifest.json
"""
import argparse
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
TEMPLATE_DIR = "/tmp/perf/templates"
SITE_KEY = "dmz-ext"


def copy_db(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    for suffix in ("-wal", "-shm"):
        try:
            os.remove(dst + suffix)
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--packages", type=int, default=12)
    parser.add_argument("--template-dir", default=TEMPLATE_DIR)
    args = parser.parse_args()
    run_dir = os.path.abspath(args.run_dir)
    int_dir = os.path.join(run_dir, "int")
    ext_dir = os.path.join(run_dir, "ext")
    pkg_dir = os.path.join(run_dir, "pkgs")
    for path in (int_dir, ext_dir, pkg_dir):
        os.makedirs(path, exist_ok=True)

    copy_db(os.path.join(args.template_dir, "int.db"), os.path.join(int_dir, "lmonitorserver.db"))
    copy_db(os.path.join(args.template_dir, "ext.db"), os.path.join(ext_dir, "lmonitorserver.db"))
    for name in ("int", "ext"):
        source = os.path.join(args.template_dir, "%s.secret" % name)
        if os.path.isfile(source):
            shutil.copyfile(source, os.path.join(run_dir, name, "secret.key"))

    # ---- 外网侧：确保签名密钥并导出公钥 ----
    os.environ["LMONITORSERVER_DB"] = os.path.join(ext_dir, "lmonitorserver.db")
    os.environ["LMONITORSERVER_SECRET"] = os.path.join(ext_dir, "secret.key")
    os.environ["LMONITORSERVER_FERRY_DIR"] = os.path.join(ext_dir, "ferry")
    os.environ["LMONITORSERVER_SITE_MODE"] = "external"
    os.environ["LMONITORSERVER_BACKUP_DIR"] = os.path.join(ext_dir, "backup")
    os.environ["LMONITORSERVER_JOBS_LOG"] = os.path.join(ext_dir, "logs", "jobs.log")

    from app import db as appdb  # noqa: E402
    from app import ferry  # noqa: E402

    info = ferry.ensure_signing_key()
    packages = []
    for _ in range(args.packages):
        result = ferry.build_package()
        source = os.path.join(ext_dir, "ferry", "outbox", result["file_name"])
        target = os.path.join(pkg_dir, result["file_name"])
        shutil.copyfile(source, target)
        packages.append({"file_name": result["file_name"], "seq": result["seq"],
                         "package_uid": result["package_uid"], "path": target,
                         "size_bytes": result["size_bytes"],
                         "metric_count": result["metric_count"]})
    appdb.get_db().close()

    # ---- 内网侧：登记外网公钥（显式绑定 dmz-ext） ----
    import importlib

    # 清空所有 app.* 模块：ferry/auth/db 等在导入时读取 DB 与 ferry 目录环境变量，必须重新加载
    for module in [name for name in sys.modules if name == "app" or name.startswith("app.")]:
        sys.modules.pop(module, None)
    os.environ["LMONITORSERVER_DB"] = os.path.join(int_dir, "lmonitorserver.db")
    os.environ["LMONITORSERVER_SECRET"] = os.path.join(int_dir, "secret.key")
    os.environ["LMONITORSERVER_FERRY_DIR"] = os.path.join(int_dir, "ferry")
    os.environ["LMONITORSERVER_SITE_MODE"] = "internal"
    os.environ["LMONITORSERVER_BACKUP_DIR"] = os.path.join(int_dir, "backup")
    os.environ["LMONITORSERVER_JOBS_LOG"] = os.path.join(int_dir, "logs", "jobs.log")
    db2 = importlib.import_module("app.db")
    ferry2 = importlib.import_module("app.ferry")
    ferry2._upsert_public_key(info["key_id"], info["public_key"], info["fingerprint"],
                              "admin", site_key=SITE_KEY)
    db2.get_db().close()

    manifest = {"run_dir": run_dir, "site_key": SITE_KEY, "signing_key": info,
                "packages": packages}
    with open(os.path.join(run_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    print(json.dumps({"run_dir": run_dir, "key_id": info["key_id"],
                      "packages": len(packages)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
