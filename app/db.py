"""SQLite 访问层：连接管理、建表、基础配置。"""
import os
import sqlite3
import threading

DB_PATH = os.environ.get("LMONITORSERVER_DB", "/opt/lmonitorserver/data/lmonitorserver.db")

_local = threading.local()

# 服务器类型枚举（architecture.md 3 / 11.3）：唯一事实来源，建表 CHECK 与接口校验共用
SERVER_TYPES = ("openeuler", "ubuntu", "centos", "macos", "windows", "android", "harmonyos")
SERVER_TYPE_CHECK = ",".join("'%s'" % t for t in SERVER_TYPES)

# 服务器角色标签（v1.5）：多选，存逗号分隔规范串；总览页按其展示数据库/Nginx 服务器清单
SERVER_ROLES = ("db", "nginx", "web", "other")


def parse_roles(raw):
    """DB 中的逗号串 -> 角色列表（仅保留合法项，保持规范顺序）。"""
    values = {_.strip() for _ in (raw or "").split(",") if _.strip()}
    return [r for r in SERVER_ROLES if r in values]


def join_roles(roles):
    """角色可迭代 -> DB 逗号串（去重并保持规范顺序）。"""
    values = {_.strip() for _ in (roles or []) if isinstance(_, str) and _.strip()}
    return ",".join(r for r in SERVER_ROLES if r in values)


# servers 表字段定义：建表与旧库迁移共用，确保重建前后字段、默认值、UNIQUE 完全一致
# roles 追加在末尾：旧库 ALTER TABLE 只能加在末尾，保证重建表时 SELECT * 列序一致
SERVERS_COLUMNS = """(
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL,
  ip          TEXT NOT NULL UNIQUE,
  type        TEXT NOT NULL CHECK(type IN (%s)),
  description TEXT NOT NULL DEFAULT '',
  key_hash    TEXT,
  key_prefix  TEXT,
  probe_port  INTEGER NOT NULL DEFAULT 443,
  enabled     INTEGER NOT NULL DEFAULT 1,
  last_seen   INTEGER,
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL,
  roles       TEXT NOT NULL DEFAULT ''
);""" % SERVER_TYPE_CHECK


def _servers_ddl(name, if_not_exists=False):
    """servers 表 DDL；迁移时用 name='servers_new' 重建为同一结构。"""
    return "CREATE TABLE %s%s %s" % (
        "IF NOT EXISTS " if if_not_exists else "", name, SERVERS_COLUMNS)


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  username      TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  created_at    INTEGER NOT NULL,
  last_login_at INTEGER,
  failed_count  INTEGER NOT NULL DEFAULT 0,
  locked_until  INTEGER
);

"""

# servers 表结构由 _servers_ddl 统一生成，避免建表与迁移两处 DDL 漂移
SCHEMA = SCHEMA + _servers_ddl("servers", if_not_exists=True) + """

-- 探针自报的静态信息（M3 新增，M5.2 扩展 CPU 扩展字段，随每次上报 UPSERT）
CREATE TABLE IF NOT EXISTS server_meta (
  server_id  INTEGER PRIMARY KEY,
  hostname   TEXT,
  os         TEXT,
  kernel     TEXT,
  ips        TEXT,                        -- JSON 数组字符串
  cpu_model  TEXT,                        -- CPU 型号
  cpu_vendor TEXT,                        -- CPU 厂家
  cpu_arch   TEXT,                        -- CPU 架构
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS metrics_raw (
  server_id     INTEGER NOT NULL,
  ts            INTEGER NOT NULL,
  uptime_s      INTEGER,
  cpu_pct       REAL,
  cpu_cores     INTEGER,
  load1         REAL,
  load5         REAL,
  load15        REAL,
  mem_total_kb  INTEGER,
  mem_used_kb   INTEGER,
  net_rx_kbps   REAL,
  net_tx_kbps   REAL,
  PRIMARY KEY (server_id, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS metrics_agg (
  server_id   INTEGER NOT NULL,
  minute_ts   INTEGER NOT NULL,
  cpu_avg REAL, cpu_max REAL,
  mem_avg REAL, mem_max REAL,
  rx_avg REAL, tx_avg REAL,
  uptime_max INTEGER,
  samples INTEGER NOT NULL,
  PRIMARY KEY (server_id, minute_ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS procs_raw (
  server_id INTEGER NOT NULL,
  ts        INTEGER NOT NULL,
  pid       INTEGER NOT NULL,
  name      TEXT,
  cmd       TEXT,
  user      TEXT,
  cpu       REAL,
  mem       REAL,
  state     TEXT,
  PRIMARY KEY (server_id, ts, pid)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS heartbeats (
  server_id INTEGER NOT NULL,
  ts        INTEGER NOT NULL,
  ok        INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (server_id, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS conns (
  server_id   INTEGER NOT NULL,
  ts          INTEGER NOT NULL,
  peer_ip     TEXT NOT NULL,
  direction   TEXT NOT NULL CHECK(direction IN ('in','out')),
  connections INTEGER NOT NULL DEFAULT 1,
  ports       TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (server_id, peer_ip, direction)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_metrics_ts ON metrics_raw(ts);
CREATE INDEX IF NOT EXISTS idx_conns_server ON conns(server_id);
CREATE INDEX IF NOT EXISTS idx_procs_ts   ON procs_raw(ts);
CREATE INDEX IF NOT EXISTS idx_hb_ts      ON heartbeats(ts);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- 错误日志采集（v1.7）：顶部采集框手动提交的排错记录，仅登录用户可读写
CREATE TABLE IF NOT EXISTS error_logs (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  os_type    TEXT NOT NULL,
  stage      TEXT NOT NULL,
  message    TEXT NOT NULL,
  created_by TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_error_logs_created ON error_logs(created_at DESC, id DESC);
"""


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_db():
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = connect()
        _local.conn = conn
    return conn


def _migrate_server_types(conn=None):
    """幂等迁移：把旧库 servers.type 的 CHECK 从 4 类扩展到 7 类。

    SQLite 不支持修改 CHECK 约束，只能重建表：建 servers_new（新 CHECK，字段与
    原表完全一致，含 ip UNIQUE）→ 整表搬运 → 删旧表 → 改名。整个过程在一个
    事务内完成，失败回滚；表结构已包含 'windows' 时直接返回，重复调用无副作用。
    """
    conn = conn if conn is not None else get_db()
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'servers'"
    ).fetchone()
    if row is None or not row["sql"]:
        return False  # 新库还没建表，交给 SCHEMA 处理
    if "'windows'" in row["sql"]:
        return False  # 已是新结构（或新库刚建好），无需迁移

    backup_isolation = conn.isolation_level
    # PRAGMA foreign_keys 在事务内是空操作，必须在 BEGIN 之前切换
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.isolation_level = None  # 关闭隐式事务，由本函数显式控制 BEGIN/COMMIT
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(_servers_ddl("servers_new"))
        conn.execute("INSERT INTO servers_new SELECT * FROM servers")
        conn.execute("DROP TABLE servers")
        conn.execute("ALTER TABLE servers_new RENAME TO servers")
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        conn.execute("PRAGMA foreign_keys=ON")
        conn.isolation_level = backup_isolation
        raise
    conn.isolation_level = backup_isolation
    conn.execute("PRAGMA foreign_keys=ON")
    return True


# server_meta 的 CPU 扩展列（M5.2）：建表与旧库迁移共用同一份列表，避免两处漂移
SERVER_META_EXTRA_COLUMNS = ("cpu_model", "cpu_vendor", "cpu_arch")


def _migrate_server_meta(conn=None):
    """幂等迁移：给已存在的 server_meta 补齐 CPU 扩展列。

    executescript(SCHEMA) 里的 CREATE TABLE IF NOT EXISTS 对已存在的表不会新增列，
    旧库只能靠 ALTER TABLE 补。这里先用 PRAGMA table_info 读出实际列，缺哪列补哪列，
    已存在则跳过，重复调用无副作用。列名来自上面的固定元组，无拼接注入风险。
    """
    conn = conn if conn is not None else get_db()
    rows = conn.execute("PRAGMA table_info(server_meta)").fetchall()
    if not rows:
        return []  # 新库还没建表，交给 SCHEMA 处理
    existing = {row["name"] for row in rows}
    added = []
    for name in SERVER_META_EXTRA_COLUMNS:
        if name in existing:
            continue
        conn.execute("ALTER TABLE server_meta ADD COLUMN %s TEXT" % name)
        added.append(name)
    return added


def _migrate_server_roles(conn=None):
    """幂等迁移（v1.5）：给已存在的 servers 补齐 roles 角色标签列（追加在末尾）。"""
    conn = conn if conn is not None else get_db()
    rows = conn.execute("PRAGMA table_info(servers)").fetchall()
    if not rows:
        return False
    if "roles" in {row["name"] for row in rows}:
        return False
    conn.execute("ALTER TABLE servers ADD COLUMN roles TEXT NOT NULL DEFAULT ''")
    return True


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA)
    # 先补 roles（追加在末尾），再按需重建 types 表（SELECT * 列序与新 DDL 一致）
    _migrate_server_roles(conn)
    _migrate_server_types(conn)  # 旧库类型枚举升级（新库为空操作）
    _migrate_server_meta(conn)   # 旧库 server_meta 补齐 CPU 扩展列（新库为空操作）
    conn.execute(
        "INSERT INTO settings(key, value) VALUES('schema_version','1') "
        "ON CONFLICT(key) DO NOTHING"
    )
    conn.commit()
