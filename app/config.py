"""运行期配置：摆渡（ferry.*）与便捷管理（ops.*）参数，存 settings 表。

只做「默认值 + 范围校验 + 类型转换」三件事。配置改动只在管理操作时发生，
因此读取走进程内短 TTL 缓存（2 秒）：单次页面加载会多次调用 get_all()/site_mode()
（外网快照、摆渡配置页、任务循环），原先每次都是一轮 settings 全表查询；
update() 写库后立即失效缓存，保证保存后立刻读到新值。多进程部署时其它进程
最多滞后 2 秒，与人工改配置的节奏相符。

站点模式优先级：环境变量 LMONITORSERVER_SITE_MODE > settings.ferry.site_mode > standalone。
环境变量用于同一套代码在两套隔离环境里免登录切换（D-01）；离线包/systemd/Docker
由部署侧注入，页面改配置不会被环境变量覆盖。
"""
import os
import threading
import time

from .db import get_db

SITE_MODES = ("standalone", "external", "internal")
CACHE_TTL_S = 2.0
_cache_lock = threading.Lock()
_cache = {"value": None, "at": 0.0}


# 键 -> (类型, 默认值, 最小值, 最大值, 可选值)
SPEC = {
    "ferry.site_mode": ("enum", "standalone", None, None, SITE_MODES),
    "ferry.site_key": ("site_key", "", None, None, None),
    "ferry.site_name": ("name", "", None, None, None),
    "ferry.pack_enabled": ("bool", "1", None, None, None),
    "ferry.pack_interval": ("enum", "hour", None, None, ("hour", "day", "off")),
    "ferry.pack_minute": ("int", "0", 0, 59, None),
    "ferry.pack_hour": ("int", "2", 0, 23, None),
    "ferry.retain_mode": ("enum", "count", None, None, ("count", "days")),
    "ferry.retain_packages": ("int", "30", 3, 365, None),
    "ferry.retain_days": ("int", "30", 3, 365, None),
    "ferry.window": ("enum", "24h", None, None, ("1period", "24h")),
    "ferry.include_top_procs": ("bool", "0", None, None, None),
    "ferry.include_connections": ("bool", "0", None, None, None),
    "ferry.max_package_mb": ("int", "32", 1, 128, None),
    "ferry.offline_pack_threshold": ("int", "20", 1, 200, None),
    "ferry.offline_hours": ("int", "48", 1, 720, None),
    "ferry.site_stale_hours": ("int", "48", 1, 720, None),
    "ferry.import_retain_days": ("int", "180", 30, 3650, None),
    "ferry.public_key_retain_days": ("int", "30", 7, 365, None),
    # 导入防污染（红队 r2 / N-03）：单包跨度上限与离线阈值对齐说明见 architecture 4.8.3。
    # 72 = 3 天（小时包），既能容纳长假期停机，又不给“单包 +500”留下空间；
    # 可用性优先的现场建议调到 < ferry.offline_pack_threshold（默认 20）。
    "ferry.max_seq_jump": ("int", "72", 1, 1000000, None),
    "ferry.max_package_age_days": ("int", "30", 1, 3650, None),
    "ferry.max_snapshot_skew_hours": ("int", "24", 0, 168, None),
    "ops.ssh_idle_minutes": ("int", "15", 1, 120, None),
    "ops.ssh_max_sessions": ("int", "3", 1, 10, None),
    "ops.probe_concurrency": ("int", "3", 1, 10, None),
    "ops.audit_retain_days": ("int", "180", 30, 3650, None),
}

# 站点标识与名称的字符集/长度限制（FR-A6：包名与去重要用，禁止路径字符）
SITE_KEY_MAX = 32
SITE_NAME_MAX = 64


def _raw_settings():
    db = get_db()
    rows = db.execute("SELECT key, value FROM settings WHERE key LIKE 'ferry.%' "
                      "OR key LIKE 'ops.%'").fetchall()
    return {row["key"]: row["value"] for row in rows}


def invalidate():
    """配置变更后清空缓存（update() 与外部写入方调用）。"""
    with _cache_lock:
        _cache["value"] = None
        _cache["at"] = 0.0


def _coerce(key, raw):
    kind, default, low, high, choices = SPEC[key]
    if raw is None:
        raw = default
    if kind == "int":
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = int(default)
        return max(low, min(high, value))
    if kind == "bool":
        return 1 if str(raw).strip() in ("1", "true", "True", "on") else 0
    if kind == "enum":
        return raw if raw in choices else default
    return raw


def get_all():
    """返回带默认值的完整配置（ferry + ops），值为 Python 原生类型（2 秒缓存）。"""
    now = time.monotonic()
    with _cache_lock:
        cached = _cache["value"]
        if cached is not None and now - _cache["at"] < CACHE_TTL_S:
            return dict(cached)
    raw = _raw_settings()
    value = {key: _coerce(key, raw.get(key)) for key in SPEC}
    with _cache_lock:
        _cache["value"] = value
        _cache["at"] = time.monotonic()
    return dict(value)


def get(key):
    return get_all()[key]


def site_mode():
    """当前站点模式；环境变量优先（部署侧注入），非法值回退 standalone。"""
    env = (os.environ.get("LMONITORSERVER_SITE_MODE") or "").strip().lower()
    if env in SITE_MODES:
        return env
    return get("ferry.site_mode")


def _validate_text(key, value, label, max_len):
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) > max_len:
        raise ValueError("%s 不能超过 %d 个字符" % (label, max_len))
    if not all(ch.isalnum() or ch in "-_." for ch in text):
        raise ValueError("%s 只能包含字母、数字、- _ ." % label)
    return text


def validate_value(key, value):
    """把接口传入的值规范化为可存库字符串；非法抛 ValueError（中文提示）。"""
    kind, default, low, high, choices = SPEC[key]
    if kind == "int":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError("%s 必须是整数" % key) from None
        if number < low or number > high:
            raise ValueError("%s 取值范围 %d-%d" % (key, low, high))
        return str(number)
    if kind == "bool":
        if value in (True, 1, "1", "true", "True", "on"):
            return "1"
        if value in (False, 0, "0", "false", "False", "off"):
            return "0"
        raise ValueError("%s 只能是 0 或 1" % key)
    if kind == "enum":
        if value not in choices:
            raise ValueError("%s 只能是 %s 之一" % (key, " / ".join(choices)))
        return value
    if kind == "site_key":
        return _validate_text(key, value, "站点标识", SITE_KEY_MAX)
    if kind == "name":
        text = (value or "").strip()
        if len(text) > SITE_NAME_MAX:
            raise ValueError("站点名称不能超过 %d 个字符" % SITE_NAME_MAX)
        return text
    return str(value)


def update(data):
    """批量保存（只接受 SPEC 中的键），返回最新完整配置；任一项非法整体不落库。"""
    if not isinstance(data, dict):
        raise ValueError("配置必须是对象")
    unknown = [k for k in data if k not in SPEC]
    if unknown:
        raise ValueError("不支持的配置项：%s" % "、".join(sorted(unknown)))
    normalized = {key: validate_value(key, data[key]) for key in data}
    db = get_db()
    for key, value in normalized.items():
        db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
    db.commit()
    invalidate()
    return get_all()
