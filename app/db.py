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
  locked_until  INTEGER,
  role          TEXT NOT NULL DEFAULT 'admin' CHECK(role IN ('admin','viewer')),
  enabled       INTEGER NOT NULL DEFAULT 1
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
  probe_version TEXT,                     -- 探针自报版本（v2.0 可选字段）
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
-- 性能优化：上报鉴权按 key_hash 精确查（原先全表扫描 + 逐行常量时间比较），
-- 包列表按 seq 倒序取最近 N 条（原先全表扫描 + 临时 B 树排序）
-- 注：包列表索引 idx_ferry_pkg_seq 建在 ferry_packages 建表之后（见 v2.0 摆渡段），
-- 否则全新库执行 SCHEMA 时会因表尚不存在而报 "no such table: ferry_packages"。
CREATE INDEX IF NOT EXISTS idx_servers_key_hash ON servers(key_hash);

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

-- ================= v2.0 跨隔离摆渡 =================
-- 站点：外网侧登记本站，内网侧导入时按包内 site_key 自动登记外网站点
CREATE TABLE IF NOT EXISTS ferry_sites (
  site_key               TEXT PRIMARY KEY,
  site_name              TEXT NOT NULL,
  role                   TEXT NOT NULL CHECK(role IN ('external','internal')),
  latest_seq             INTEGER NOT NULL DEFAULT 0,
  last_snapshot_ts       INTEGER,
  last_import_ts         INTEGER,
  pack_interval_s        INTEGER NOT NULL DEFAULT 3600,
  offline_pack_threshold INTEGER NOT NULL DEFAULT 20,
  offline_hours          INTEGER NOT NULL DEFAULT 48,
  site_stale_hours       INTEGER NOT NULL DEFAULT 48,
  enabled                INTEGER NOT NULL DEFAULT 1,
  updated_at             INTEGER NOT NULL
);

-- 包元数据（外网生成 / 内网导入共用，按 package_uid 唯一）
CREATE TABLE IF NOT EXISTS ferry_packages (
  package_uid     TEXT PRIMARY KEY,
  site_key        TEXT NOT NULL,
  seq             INTEGER NOT NULL,
  snapshot_ts     INTEGER NOT NULL,
  format_version  INTEGER NOT NULL,
  file_name       TEXT NOT NULL,
  file_sha256     TEXT NOT NULL,
  content_sha256  TEXT NOT NULL,
  signer_key_id   TEXT NOT NULL,
  server_count    INTEGER NOT NULL DEFAULT 0,
  metric_count    INTEGER NOT NULL DEFAULT 0,
  size_bytes      INTEGER NOT NULL DEFAULT 0,
  status          TEXT NOT NULL CHECK(status IN ('generated','imported','duplicate','rejected')),
  error_code      TEXT,
  generated_at    INTEGER,
  imported_at     INTEGER,
  imported_by     TEXT,
  duration_ms     INTEGER,
  dir_path        TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ferry_pkg_site_seq ON ferry_packages(site_key, seq);
CREATE INDEX IF NOT EXISTS idx_ferry_pkg_snapshot ON ferry_packages(snapshot_ts);
-- 包列表按 seq 倒序取最近 N 条（原先全表扫描 + 临时 B 树排序）
CREATE INDEX IF NOT EXISTS idx_ferry_pkg_seq ON ferry_packages(seq DESC);

-- 每次导入尝试（含失败/重复）
CREATE TABLE IF NOT EXISTS ferry_imports (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  package_uid    TEXT,
  site_key       TEXT,
  seq            INTEGER,
  snapshot_ts    INTEGER,
  file_name      TEXT NOT NULL,
  file_sha256    TEXT NOT NULL,
  server_count   INTEGER,
  metric_count   INTEGER,
  signature_ok   INTEGER NOT NULL DEFAULT 0,
  result         TEXT NOT NULL CHECK(result IN ('success','duplicate','rejected')),
  error_code     TEXT,
  error_message  TEXT,
  operator       TEXT NOT NULL,
  source_ip      TEXT,
  duration_ms    INTEGER,
  file_path      TEXT,
  created_at     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ferry_import_created ON ferry_imports(created_at DESC, id DESC);

-- 验签公钥（内网侧只存公钥）
-- site_key：公钥归属站点（红队 r2 / N-01）。启用中的公钥必须显式绑定站点，
-- 不再由包内容 TOFU 决定；解绑时先停用（enabled=0）才允许清空，触发器兜底。
CREATE TABLE IF NOT EXISTS ferry_public_keys (
  key_id               TEXT PRIMARY KEY,
  algorithm            TEXT NOT NULL DEFAULT 'ed25519',
  public_key           TEXT NOT NULL,
  fingerprint          TEXT NOT NULL,
  enabled              INTEGER NOT NULL DEFAULT 1,
  created_by           TEXT NOT NULL,
  created_at           INTEGER NOT NULL,
  retired_at           INTEGER,
  site_key             TEXT NOT NULL,
  previous_fingerprint TEXT,
  rotated_at           INTEGER,
  last_used_at         INTEGER
);
-- 数据模型约束（触发器）在 _migrate_public_key_site 之后创建：旧库需先补 site_key 列

-- 外网服务器（快照命名空间，独立于 servers）
CREATE TABLE IF NOT EXISTS ext_servers (
  id                    INTEGER PRIMARY KEY AUTOINCREMENT,
  site_key              TEXT NOT NULL,
  ext_id                TEXT NOT NULL,
  name                  TEXT NOT NULL,
  ip                    TEXT NOT NULL,
  type                  TEXT NOT NULL,
  roles                 TEXT NOT NULL DEFAULT '',
  last_status           TEXT,
  last_seen_seq         INTEGER,
  last_seen_snapshot_ts INTEGER,
  probe_version         TEXT,
  meta_json             TEXT,
  created_at            INTEGER NOT NULL,
  updated_at            INTEGER NOT NULL,
  UNIQUE(site_key, ext_id)
);
CREATE INDEX IF NOT EXISTS idx_ext_servers_site ON ext_servers(site_key);

-- 快照原始指标（7 天）
CREATE TABLE IF NOT EXISTS ext_metrics_raw (
  site_key    TEXT NOT NULL,
  ext_id      TEXT NOT NULL,
  snapshot_ts INTEGER NOT NULL,
  cpu_avg REAL, cpu_max REAL,
  mem_avg REAL, mem_max REAL,
  load1 REAL, load5 REAL, load15 REAL,
  rx_kbps REAL, tx_kbps REAL,
  uptime_s INTEGER,
  PRIMARY KEY(site_key, ext_id, snapshot_ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_ext_raw_ts ON ext_metrics_raw(snapshot_ts);

-- 快照按天聚合（90 天）
CREATE TABLE IF NOT EXISTS ext_metrics_agg (
  site_key  TEXT NOT NULL,
  ext_id    TEXT NOT NULL,
  day_ts    INTEGER NOT NULL,
  cpu_avg REAL, cpu_max REAL,
  mem_avg REAL, mem_max REAL,
  rx_avg REAL, tx_avg REAL,
  samples INTEGER NOT NULL,
  PRIMARY KEY(site_key, ext_id, day_ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_ext_agg_day ON ext_metrics_agg(day_ts);

-- ================= v2.0 便捷管理 =================
-- 运维凭据（只存密文，密钥由 secret.key 派生）
CREATE TABLE IF NOT EXISTS server_credentials (
  server_id         INTEGER PRIMARY KEY,
  username          TEXT NOT NULL,
  auth_type         TEXT NOT NULL CHECK(auth_type IN ('password','ssh_key')),
  secret_ciphertext BLOB NOT NULL,
  ssh_host_key      TEXT,
  updated_by        TEXT NOT NULL,
  updated_at        INTEGER NOT NULL,
  last_used_at      INTEGER,
  last_result       TEXT
);

-- 登录/操作审计（仅元数据，不记录命令内容）
CREATE TABLE IF NOT EXISTS login_audit (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          INTEGER NOT NULL,
  username    TEXT NOT NULL,
  source_ip   TEXT,
  action      TEXT NOT NULL CHECK(action IN (
                'web_ssh','rdp_file','probe_install','probe_upgrade','probe_uninstall',
                'credential_create','credential_update','credential_delete','session_disconnect',
                'public_key_upload','public_key_rotate','public_key_disable',
                'public_key_bind','public_key_unbind','ferry_seq_reset','winrm_verify')),
  server_id   INTEGER,
  server_name TEXT,
  server_ip   TEXT,
  protocol    TEXT,
  result      TEXT NOT NULL,
  session_id  TEXT,
  duration_s  INTEGER,
  detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_login_audit_ts ON login_audit(ts DESC, id DESC);

-- 服务端会话（FR-B15/会话可吊销）：token 只在库内留 SHA-256，登出/改密/停用即撤销
CREATE TABLE IF NOT EXISTS sessions (
  token_hash   TEXT PRIMARY KEY,
  user_id      INTEGER NOT NULL,
  username     TEXT NOT NULL,
  created_at   INTEGER NOT NULL,
  last_seen_at INTEGER NOT NULL,
  expires_at   INTEGER NOT NULL,
  revoked_at   INTEGER,
  source_ip    TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

-- 探针批量任务
CREATE TABLE IF NOT EXISTS probe_tasks (
  id               TEXT PRIMARY KEY,
  action           TEXT NOT NULL CHECK(action IN ('install','upgrade','uninstall','precheck')),
  operator         TEXT NOT NULL,
  target_count     INTEGER NOT NULL,
  concurrency      INTEGER NOT NULL,
  status           TEXT NOT NULL CHECK(status IN ('queued','running','success','partial','failed','canceled')),
  created_at       INTEGER NOT NULL,
  started_at       INTEGER,
  finished_at      INTEGER,
  cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_probe_tasks_created ON probe_tasks(created_at DESC);

CREATE TABLE IF NOT EXISTS probe_task_items (
  task_id      TEXT NOT NULL,
  server_id    INTEGER NOT NULL,
  status       TEXT NOT NULL,
  step         TEXT,
  progress     INTEGER NOT NULL DEFAULT 0,
  from_version TEXT,
  to_version   TEXT,
  error_code   TEXT,
  log          TEXT,
  started_at   INTEGER,
  finished_at  INTEGER,
  PRIMARY KEY(task_id, server_id)
);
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
# probe_version 为 v2.0 追加（探针远程管理读取当前版本，FR-B26）
SERVER_META_EXTRA_COLUMNS = ("cpu_model", "cpu_vendor", "cpu_arch", "probe_version")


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


def _migrate_user_role(conn=None):
    """幂等迁移（v2.0）：users 增加 role 列，现有用户一律默认 admin。

    SQLite 无法用 ALTER 追加 CHECK 约束（新库建表时才带），旧库只补列；
    取值由 app.auth.require_admin 与接口层校验兜底。
    """
    conn = conn if conn is not None else get_db()
    rows = conn.execute("PRAGMA table_info(users)").fetchall()
    if not rows:
        return False
    if "role" in {row["name"] for row in rows}:
        return False
    conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'admin'")
    return True


def _migrate_user_enabled(conn=None):
    """幂等迁移（蓝队 P2-R03）：users 增加 enabled 列，停用账号立即失去会话。"""
    conn = conn if conn is not None else get_db()
    rows = conn.execute("PRAGMA table_info(users)").fetchall()
    if not rows:
        return False
    if "enabled" in {row["name"] for row in rows}:
        return False
    conn.execute("ALTER TABLE users ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
    return True


def _migrate_public_key_site(conn=None):
    """幂等迁移（蓝队 P2-R01/R05）：公钥增加站点归属与换钥痕迹列。"""
    conn = conn if conn is not None else get_db()
    rows = conn.execute("PRAGMA table_info(ferry_public_keys)").fetchall()
    if not rows:
        return []
    existing = {row["name"] for row in rows}
    added = []
    for name, ddl in (("site_key", "TEXT NOT NULL DEFAULT ''"),
                      ("previous_fingerprint", "TEXT"),
                      ("rotated_at", "INTEGER"),
                      ("last_used_at", "INTEGER")):
        if name in existing:
            continue
        conn.execute("ALTER TABLE ferry_public_keys ADD COLUMN %s %s" % (name, ddl))
        added.append(name)
    return added


AUDIT_ACTIONS_SQL = (
    "'web_ssh','rdp_file','probe_install','probe_upgrade','probe_uninstall',"
    "'credential_create','credential_update','credential_delete','session_disconnect',"
    "'public_key_upload','public_key_rotate','public_key_disable',"
    "'public_key_bind','public_key_unbind','ferry_seq_reset','winrm_verify'"
)


def _ensure_public_key_site_trigger(conn=None):
    """数据模型约束（红队 r2 / N-01）：启用中的公钥必须有非空 site_key。

    放在列迁移之后执行，兼容旧库；解绑流程先停用再清空 site_key，因此不冲突。
    """
    conn = conn if conn is not None else get_db()
    conn.executescript(
        "CREATE TRIGGER IF NOT EXISTS trg_ferry_pubkey_site_insert "
        "BEFORE INSERT ON ferry_public_keys "
        "WHEN NEW.enabled = 1 AND trim(COALESCE(NEW.site_key, '')) = '' "
        "BEGIN SELECT RAISE(ABORT, 'ferry_public_keys.site_key required when enabled'); END;"
        "CREATE TRIGGER IF NOT EXISTS trg_ferry_pubkey_site_update "
        "BEFORE UPDATE OF site_key, enabled ON ferry_public_keys "
        "WHEN NEW.enabled = 1 AND trim(COALESCE(NEW.site_key, '')) = '' "
        "BEGIN SELECT RAISE(ABORT, 'ferry_public_keys.site_key required when enabled'); END;"
    )
    return True


def _migrate_login_audit_actions(conn=None):
    """幂等迁移（蓝队 P2-R05）：login_audit 的 action CHECK 扩展公钥与 WinRM 动作。

    SQLite 不支持修改 CHECK，只能重建：建新表（扩展枚举）→ 整表搬运 → 删旧表 → 改名，
    全程一个事务；已包含 public_key_upload 时直接返回，重复调用无副作用。
    """
    conn = conn if conn is not None else get_db()
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'login_audit'"
    ).fetchone()
    if row is None or not row["sql"]:
        return False
    if "public_key_bind" in row["sql"]:
        return False

    backup_isolation = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "CREATE TABLE login_audit_new ("
            "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "  ts INTEGER NOT NULL,"
            "  username TEXT NOT NULL,"
            "  source_ip TEXT,"
            "  action TEXT NOT NULL CHECK(action IN (%s)),"
            "  server_id INTEGER,"
            "  server_name TEXT,"
            "  server_ip TEXT,"
            "  protocol TEXT,"
            "  result TEXT NOT NULL,"
            "  session_id TEXT,"
            "  duration_s INTEGER,"
            "  detail TEXT)" % AUDIT_ACTIONS_SQL
        )
        conn.execute(
            "INSERT INTO login_audit_new (id, ts, username, source_ip, action, server_id, "
            "server_name, server_ip, protocol, result, session_id, duration_s, detail) "
            "SELECT id, ts, username, source_ip, action, server_id, server_name, server_ip, "
            "protocol, result, session_id, duration_s, detail FROM login_audit"
        )
        conn.execute("DROP TABLE login_audit")
        conn.execute("ALTER TABLE login_audit_new RENAME TO login_audit")
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        conn.isolation_level = backup_isolation
        raise
    conn.isolation_level = backup_isolation
    return True


def _migrate_ferry_import_path(conn=None):
    """幂等迁移（v2.0）：导入记录增加 file_path，供管理员下载隔离区失败包（FR-A21）。"""
    conn = conn if conn is not None else get_db()
    rows = conn.execute("PRAGMA table_info(ferry_imports)").fetchall()
    if not rows:
        return False
    if "file_path" in {row["name"] for row in rows}:
        return False
    conn.execute("ALTER TABLE ferry_imports ADD COLUMN file_path TEXT")
    return True


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA)
    # 先补 roles（追加在末尾），再按需重建 types 表（SELECT * 列序与新 DDL 一致）
    _migrate_server_roles(conn)
    _migrate_server_types(conn)  # 旧库类型枚举升级（新库为空操作）
    _migrate_server_meta(conn)   # 旧库 server_meta 补齐 CPU 扩展列与 probe_version（新库为空操作）
    _migrate_user_role(conn)     # 旧库 users 补齐 role 列（新库为空操作）
    _migrate_user_enabled(conn)  # 旧库 users 补齐 enabled 列（新库为空操作）
    _migrate_public_key_site(conn)  # 旧库公钥补齐站点归属与换钥列（新库为空操作）
    _ensure_public_key_site_trigger(conn)  # 启用中的公钥必须有 site_key（数据模型约束）
    _migrate_login_audit_actions(conn)  # 旧库审计动作枚举扩展（新库为空操作）
    _migrate_ferry_import_path(conn)  # 旧库导入记录补齐 file_path（新库为空操作）
    conn.execute(
        "INSERT INTO settings(key, value) VALUES('schema_version','2') "
        "ON CONFLICT(key) DO UPDATE SET value='2'"
    )
    conn.commit()
