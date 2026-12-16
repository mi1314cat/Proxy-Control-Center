"""SQLite persistence layer.

The control center deliberately stores only *index* data about nodes: the
authoritative configuration always lives in the original projects on each
managed host. Nothing here may be treated as a second source of truth for
proxy configuration.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Iterable

from . import util

SCHEMA_VERSION = 9

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS users (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  username    TEXT NOT NULL UNIQUE,
  password    TEXT NOT NULL,
  role        TEXT NOT NULL DEFAULT 'admin',
  disabled    INTEGER NOT NULL DEFAULT 0,
  created_at  REAL NOT NULL,
  last_login  REAL,
  fail_count  INTEGER NOT NULL DEFAULT 0,
  locked_until REAL,
  must_change_password INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sessions (
  id          TEXT PRIMARY KEY,
  user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf        TEXT NOT NULL,
  created_at  REAL NOT NULL,
  last_seen   REAL NOT NULL,
  expires_at  REAL NOT NULL,
  ip          TEXT,
  ua          TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS hosts (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  address       TEXT,
  ipv4          TEXT,
  ipv6          TEXT,
  os            TEXT,
  arch          TEXT,
  kind          TEXT NOT NULL DEFAULT 'remote',   -- local | remote
  enabled       INTEGER NOT NULL DEFAULT 1,
  notes         TEXT,
  created_at    REAL NOT NULL,
  updated_at    REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_hosts_name ON hosts(name);

CREATE TABLE IF NOT EXISTS cores (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  host_id          TEXT NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
  project_id       TEXT NOT NULL,
  role             TEXT NOT NULL,          -- server | client
  installed        INTEGER NOT NULL DEFAULT 0,
  project_version  TEXT,
  engine_version   TEXT,
  service_name     TEXT,
  service_status   TEXT,
  install_dir      TEXT,
  config_path      TEXT,
  node_count       INTEGER NOT NULL DEFAULT 0,
  config_valid     INTEGER,
  protocols        TEXT,
  last_check       REAL,
  last_error       TEXT,
  status_note      TEXT,                   -- 中性说明（不是错误）：如 HY2 多节点状态解释
  listen           TEXT,                   -- 局域网接入端口（HY2 客户端）：socks5=…;http=…
  enabled          INTEGER,                -- 开机自启：1/0；NULL = 本机判不了
  state_health     TEXT,                   -- ok | failed | half_installed | unknown
  health_reason    TEXT,                   -- 为什么是这个健康度（空的 = 正常）
  domain           TEXT,                   -- 隧道项目的当前公网域名（argo）；四内核恒 NULL
  UNIQUE(host_id, project_id, role)
);
CREATE INDEX IF NOT EXISTS idx_cores_host ON cores(host_id);

-- 动作（尤其网页终端里的卸载/安装）进行中的**持久**登记。
-- 会话本身在内存里，刷新页面就没了；这张表让"上次操作没做完、终端断了"能跨刷新显示。
CREATE TABLE IF NOT EXISTS action_runs (
  id           TEXT PRIMARY KEY,
  host_id      TEXT,
  project_id   TEXT,
  role         TEXT,
  action_id    TEXT NOT NULL,
  title        TEXT,
  session_id   TEXT,
  actor        TEXT,
  state        TEXT NOT NULL DEFAULT 'in_progress',  -- in_progress|done|failed|interrupted
  reason       TEXT,
  exit_code    INTEGER,
  started_at   REAL NOT NULL,
  ended_at     REAL
);
CREATE INDEX IF NOT EXISTS idx_action_runs_state ON action_runs(state);
CREATE INDEX IF NOT EXISTS idx_action_runs_host ON action_runs(host_id);

CREATE TABLE IF NOT EXISTS nodes (
  id                    TEXT PRIMARY KEY,
  host_id               TEXT NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
  project_id            TEXT NOT NULL,
  role                  TEXT NOT NULL,
  node_key              TEXT NOT NULL,
  name                  TEXT,
  protocol              TEXT,
  transport             TEXT,
  security              TEXT,
  address               TEXT,
  port                  INTEGER,
  status                TEXT,
  config_state          TEXT,
  share_state           TEXT,
  source_config_ref     TEXT,
  extra                 TEXT,
  created_at            REAL NOT NULL,
  updated_at            REAL NOT NULL,
  UNIQUE(host_id, project_id, role, node_key)
);
CREATE INDEX IF NOT EXISTS idx_nodes_host ON nodes(host_id);
CREATE INDEX IF NOT EXISTS idx_nodes_proj ON nodes(project_id);

CREATE TABLE IF NOT EXISTS shares (
  id            TEXT PRIMARY KEY,
  share_id      TEXT,
  host_id       TEXT,
  project_id    TEXT,
  role          TEXT,
  node_id       TEXT,
  protocol      TEXT,
  token_id      TEXT,
  url           TEXT,
  sub_url       TEXT,
  state         TEXT NOT NULL DEFAULT 'active',
  max_uses      INTEGER,
  used_count    INTEGER,
  expires_at    REAL,
  created_at    REAL NOT NULL,
  updated_at    REAL NOT NULL,
  raw           TEXT
);
CREATE INDEX IF NOT EXISTS idx_shares_host ON shares(host_id);

CREATE TABLE IF NOT EXISTS tasks (
  id            TEXT PRIMARY KEY,
  host_id       TEXT,
  project_id    TEXT,
  role          TEXT,
  action        TEXT NOT NULL,
  title         TEXT,
  params        TEXT,
  state         TEXT NOT NULL,     -- queued|dispatched|running|succeeded|failed|cancelled|timeout
  progress      INTEGER NOT NULL DEFAULT 0,
  exit_code     INTEGER,
  error         TEXT,
  result        TEXT,
  created_by    TEXT,
  created_at    REAL NOT NULL,
  dispatched_at REAL,
  started_at    REAL,
  ended_at      REAL
);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_host ON tasks(host_id);

CREATE TABLE IF NOT EXISTS task_logs (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id  TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  seq      INTEGER NOT NULL,
  ts       REAL NOT NULL,
  stream   TEXT NOT NULL DEFAULT 'stdout',
  line     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_logs_task ON task_logs(task_id, seq);

CREATE TABLE IF NOT EXISTS audit (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  ts        REAL NOT NULL,
  actor     TEXT,
  action    TEXT NOT NULL,
  target    TEXT,
  ip        TEXT,
  result    TEXT,
  detail    TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts DESC);

-- ===== 操作日志（v5）=====================================================
-- 用户原话："我点了什么、它报了什么……有时候我跟你讲不明白，你可以通过这个
-- 日志知道我做了什么。"所以这张表是**给人看的事实记录**，不是 metrics：
--   * 谁 / 什么时间 / 哪个内核 / 什么动作 / 参数摘要（脱敏）/ 结果 / 错误原文前 N 行 / 耗时
--   * 独立于 tasks/audit：那两张表没有"哪个内核 + 耗时 + 错误原文"这些字段，
--     而且 audit 是安全追溯账本，保留策略只清 oplog，绝不动 audit。
-- ref 是幂等键（task:<id>:create / task:<id>:finish / audit:<id>），
-- 采集器可以反复扫 tasks/audit 而不会重复写行。
CREATE TABLE IF NOT EXISTS oplog (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          REAL NOT NULL,
  kind        TEXT NOT NULL DEFAULT 'task',   -- task | audit
  ref         TEXT NOT NULL,
  task_id     TEXT,
  actor       TEXT,
  host_id     TEXT,
  project_id  TEXT,                            -- 内核（内核 id 与 manifest 一致）
  role        TEXT,
  action      TEXT,
  phase       TEXT,                            -- start | finish
  params      TEXT,                            -- 脱敏后的参数摘要（JSON 文本）
  result      TEXT,                            -- ok | failed | cancelled | timeout | rollback | running
  error_head  TEXT,                            -- 错误原文前 N 行（已脱敏、已截断）
  duration_ms INTEGER,
  ip          TEXT,
  detail      TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_oplog_ref ON oplog(ref);
CREATE INDEX IF NOT EXISTS idx_oplog_ts ON oplog(ts DESC);
CREATE INDEX IF NOT EXISTS idx_oplog_proj ON oplog(project_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_oplog_result ON oplog(result, ts DESC);
CREATE INDEX IF NOT EXISTS idx_oplog_actor ON oplog(actor);

CREATE TABLE IF NOT EXISTS metrics (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  host_id  TEXT NOT NULL,
  ts       REAL NOT NULL,
  cpu      REAL,
  mem      REAL,
  disk     REAL,
  net_rx   REAL,
  net_tx   REAL,
  load1    REAL,
  uptime   REAL
);
CREATE INDEX IF NOT EXISTS idx_metrics_host_ts ON metrics(host_id, ts DESC);

CREATE TABLE IF NOT EXISTS backups (
  id          TEXT PRIMARY KEY,
  host_id     TEXT,
  project_id  TEXT,
  role        TEXT,
  path        TEXT,
  size        INTEGER,
  note        TEXT,
  created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS pull_keys (
  id          TEXT PRIMARY KEY,
  key_hash    TEXT NOT NULL UNIQUE,
  label       TEXT,
  state       TEXT NOT NULL DEFAULT 'building',  -- building|ready|used|revoked|failed
  host_id     TEXT,
  kernels     TEXT,          -- JSON: which kernels this key carries
  payload     TEXT,          -- JSON bundle snapshot (null while building)
  error       TEXT,
  created_by  TEXT,
  created_at  REAL NOT NULL,
  ready_at    REAL,
  used_at     REAL,
  used_ip     TEXT,
  used_by     TEXT
);

CREATE TABLE IF NOT EXISTS pull_log (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  ts        REAL NOT NULL,
  key_id    TEXT,
  label     TEXT,
  ip        TEXT,
  ua        TEXT,
  kernels   TEXT,
  bytes     INTEGER,
  result    TEXT,
  detail    TEXT
);
CREATE INDEX IF NOT EXISTS idx_pull_log_ts ON pull_log(ts DESC);

CREATE TABLE IF NOT EXISTS certs (
  host_id    TEXT NOT NULL,
  domain     TEXT NOT NULL,
  cert_path  TEXT,
  key_path   TEXT,
  expires_at TEXT,
  source_dir TEXT,
  seen_at    REAL NOT NULL,
  PRIMARY KEY (host_id, domain, cert_path)
);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT
);

-- ===== MCP token（Agent 接入）============================================
-- 为什么单独一张表、不复用登录会话：MCP 是给外部 Agent 用的长期凭据，
-- 必须能单独签发/吊销/限权，且**不能**顺带获得网页会话的权限。
-- scopes 是 JSON 数组：["ro"] / ["ro","rw"] / ["ro","rw","admin"]。
-- 只存 sha256，明文只在创建时返回一次（与订阅 token 同口径）。
CREATE TABLE IF NOT EXISTS mcp_tokens (
  id           TEXT PRIMARY KEY,
  name         TEXT NOT NULL,
  token_hash   TEXT NOT NULL UNIQUE,
  token_hint   TEXT,
  scopes       TEXT NOT NULL,
  disabled     INTEGER NOT NULL DEFAULT 0,
  created_by   TEXT,
  created_at   REAL NOT NULL,
  last_used_at REAL,
  last_ip      TEXT,
  note         TEXT,
  -- 高危能力的时间窗：只有在这个时刻之前，admin 工具才允许执行（"armed" 语义）。
  -- 由人在命令行显式 arm（`proxyctl mcp arm`），**不**给 Agent 自己续期的工具。
  armed_until  REAL
);
CREATE INDEX IF NOT EXISTS idx_mcp_tokens_hash ON mcp_tokens(token_hash);

-- ===== MCP 调用审计（每条工具调用一行）=================================
-- 安全设计（handoff/design-2026-12-09/mcp-security.md §4）要求：
-- **读工具也要留痕**；写/危/拒绝要同时写 audit 表；写工具的审计落库失败即拒绝执行。
CREATE TABLE IF NOT EXISTS mcp_calls (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  ts            REAL NOT NULL,
  call_id       TEXT,
  token_id      TEXT,                 -- 允许为空：未认证/被拒的调用也要记
  token_name    TEXT,
  tool          TEXT,
  scope_used    TEXT,
  target        TEXT,                 -- "kind:key"，例如 "node:hysteria2/rn-hy2"
  result        TEXT NOT NULL,        -- ok|denied|confirm_required|error|timeout
  error_code    TEXT,
  duration_ms   INTEGER,
  args_hash     TEXT,
  args_json     TEXT,                 -- 已脱敏、截断 <=1KiB
  jsonrpc_id    TEXT,
  ua            TEXT,
  ip            TEXT,
  host_id       TEXT,
  req_bytes     INTEGER,
  resp_bytes    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_mcp_calls_ts ON mcp_calls(ts);
CREATE INDEX IF NOT EXISTS idx_mcp_calls_token ON mcp_calls(token_id, ts);

-- ===== 四合一订阅（v3）==================================================
-- 一个订阅 = 一条主链接；额度单位是「一次同步」，不是一次 HTTP 请求。
CREATE TABLE IF NOT EXISTS subscriptions (
  id             TEXT PRIMARY KEY,
  token_hash     TEXT NOT NULL UNIQUE,
  token_hint     TEXT,
  label          TEXT,
  state          TEXT NOT NULL DEFAULT 'active',   -- active|disabled|revoked
  kernels        TEXT NOT NULL,                    -- JSON 数组
  ttl_expires_at REAL,
  max_syncs      INTEGER NOT NULL DEFAULT 0,       -- 0 = 不限
  sync_count     INTEGER NOT NULL DEFAULT 0,
  created_by     TEXT,
  created_at     REAL NOT NULL,
  updated_at     REAL NOT NULL,
  revoked_at     REAL,
  note           TEXT
);
CREATE INDEX IF NOT EXISTS idx_subs_expires ON subscriptions(ttl_expires_at);

CREATE TABLE IF NOT EXISTS subscription_kernel_stats (
  subscription_id TEXT NOT NULL,
  kernel          TEXT NOT NULL,
  fetch_count     INTEGER NOT NULL DEFAULT 0,
  last_fetch_at   REAL,
  last_bytes      INTEGER,
  PRIMARY KEY (subscription_id, kernel)
);

-- 同步票据：一次 manifest 签发一张，60s 内多个通道请求共用，不再扣额度
CREATE TABLE IF NOT EXISTS subscription_tickets (
  id              TEXT PRIMARY KEY,
  subscription_id TEXT NOT NULL,
  issued_at       REAL NOT NULL,
  expires_at      REAL NOT NULL,
  kernels         TEXT NOT NULL,
  consumed        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tickets_exp ON subscription_tickets(expires_at);

-- ===== 登录失败限速（v8）================================================
-- 按 **来源 IP** 计数，与 users.fail_count（按用户）并行：只锁用户的话，
-- 撞库者换个用户名就能继续试；只锁 IP 的话，NAT 后面的正常用户会被同僚连累，
-- 所以两者都留、阈值不同（**IP 阈值必须低于账号阈值**：单个 IP 先锁自己，
-- 陌生 IP 才不会把管理员账号锁死；见 docs/24 §B 与 config.login_ip_max_failures）。
-- 成功登录会清空该 IP 的计数。
CREATE TABLE IF NOT EXISTS login_failures (
  ip           TEXT PRIMARY KEY,
  fails        INTEGER NOT NULL DEFAULT 0,
  last_user    TEXT,
  first_ts     REAL NOT NULL DEFAULT 0,
  last_ts      REAL NOT NULL DEFAULT 0,
  locked_until REAL,
  lock_count   INTEGER NOT NULL DEFAULT 0
);
"""


class Database:
    def __init__(self, path: str, *, read_only: bool = False):
        self.path = path
        self.read_only = bool(read_only)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        # 只读上下文（`pcc status/verify/list`）不得在调用方机器上制造目录或
        # 写库；`:memory:` 是「库文件还不存在时的空只读视图」，也不需要建目录。
        if not self.read_only and path != ":memory:":
            os.makedirs(os.path.dirname(path), exist_ok=True)

    # ------------------------------------------------------------------ conn
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            if self.read_only:
                if self.path == ":memory:":
                    c = sqlite3.connect(":memory:", timeout=30,
                                        isolation_level=None,
                                        check_same_thread=False)
                else:
                    # URI 只读连接：即使代码路径误写，也由 SQLite 拒绝，而不是
                    # 悄悄改掉正在服务使用的数据库。
                    uri = "file:" + self.path + "?mode=ro"
                    c = sqlite3.connect(uri, uri=True, timeout=30,
                                        isolation_level=None,
                                        check_same_thread=False)
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA busy_timeout=30000")
                c.execute("PRAGMA query_only=ON")
                self._local.conn = c
                return c
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            # 只有在还不是 WAL 时才切换：服务端常驻时第二个进程（proxyctl / init）
            # 再执行 journal_mode=WAL 会直接报 "locking protocol"。
            _apply_pragmas(c)
            self._local.conn = c
        return c

    def init(self) -> None:
        with self._write_lock:
            c = self.conn()
            c.executescript(SCHEMA)
            # 幂等增列：执行方式（local | ssh），以及 SSH 连接参数
            cols = {r[1] for r in c.execute("PRAGMA table_info(hosts)").fetchall()}
            for name, ddl in (
                ("transport", "ALTER TABLE hosts ADD COLUMN transport TEXT DEFAULT 'local'"),
                ("ssh_user", "ALTER TABLE hosts ADD COLUMN ssh_user TEXT"),
                ("ssh_port", "ALTER TABLE hosts ADD COLUMN ssh_port INTEGER"),
                ("ssh_key", "ALTER TABLE hosts ADD COLUMN ssh_key TEXT"),
                ("scripts_base", "ALTER TABLE hosts ADD COLUMN scripts_base TEXT"),
                ("last_scan_at", "ALTER TABLE hosts ADD COLUMN last_scan_at REAL"),
            ):
                if name not in cols:
                    c.execute(ddl)

            # --- v9: MCP 高危时间窗（armed）------------------------------------
            self._add_column(c, "mcp_tokens", "armed_until",
                             "ALTER TABLE mcp_tokens ADD COLUMN armed_until REAL")

            # --- v2: 强制改密标记 -------------------------------------------------
            self._add_column(c, "users", "must_change_password",
                             "ALTER TABLE users ADD COLUMN must_change_password "
                             "INTEGER NOT NULL DEFAULT 0")

            # --- v4: 内核状态「中性说明」-----------------------------------------
            # 与 last_error 分开：HY2 多节点下"默认单元没跑"是正常状态，
            # 塞进 last_error 会被前端当告警、被日志当故障统计。
            self._add_column(c, "cores", "status_note",
                             "ALTER TABLE cores ADD COLUMN status_note TEXT")

            # --- v6: 客户端「局域网接入」与开机自启 --------------------------------
            # HY2 客户端角色（以及将来的其它客户端内核）需要在「内核管理 → 工作区」
            # 显示 socks5/http 端口。端口来自探测时的真实配置，所以落到 cores 一行里；
            # `enabled` 单独一列而不是塞进 status_note，是因为它是布尔读数、要能筛查。
            self._add_column(c, "cores", "listen",
                             "ALTER TABLE cores ADD COLUMN listen TEXT")
            self._add_column(c, "cores", "enabled",
                             "ALTER TABLE cores ADD COLUMN enabled INTEGER")

            # --- v7: 内核健康度（半安装/失败必须可见）+ 动作进行中登记 ------------
            # `state_health` 是用户明确要的四个取值（ok/failed/half_installed/unknown）：
            # RN 上 2026-12-07 "卸载删到一半终端断开"后，卡片仍显示"已安装/运行中"，
            # 用户根本看不出内核二进制已经被删、单元还挂着 failed。
            self._add_column(c, "cores", "state_health",
                             "ALTER TABLE cores ADD COLUMN state_health TEXT")
            self._add_column(c, "cores", "health_reason",
                             "ALTER TABLE cores ADD COLUMN health_reason TEXT")

            # --- v9: 隧道项目的公网域名 -------------------------------------------
            # Argo（cloudflared 隧道）不是内核，但它和四内核共用一份 `cores` 行模型：
            # `installed/state/last_error` 已经同构，缺的就是"当前域名"。域名唯一真源
            # 仍在 argo（`kctl status.data.domain`），这里只存一次探测的读数，
            # 让 `/api/cores`、`pcc.core.status`、仪表盘都能同一条 SQL 拿到。
            self._add_column(c, "cores", "domain",
                             "ALTER TABLE cores ADD COLUMN domain TEXT")

            # 版本号必须随迁移一起推进；只增不减，且写入真实值。
            row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None:
                c.execute("INSERT INTO meta(key,value) VALUES('schema_version',?)",
                          (str(SCHEMA_VERSION),))
            else:
                try:
                    current = int(row[0])
                except (TypeError, ValueError):
                    current = 0
                if current < SCHEMA_VERSION:
                    c.execute("UPDATE meta SET value=? WHERE key='schema_version'",
                              (str(SCHEMA_VERSION),))
            # Agent 架构已取消：清掉遗留的注册/凭据表（升级自旧版本时才会存在）
            for legacy in ("agents", "enroll_tokens"):
                c.execute(f"DROP TABLE IF EXISTS {legacy}")
            # heal any task that was running when the process died
            c.execute(
                "UPDATE tasks SET state='failed', error=COALESCE(error,'server restarted while task was in flight'),"
                " ended_at=? WHERE state IN ('dispatched','running')", (time.time(),))
            # 进程被杀/重启时仍在 in_progress 的 PTY 动作一律改判 interrupted：
            # 会话在内存里已经没了，继续显示"进行中"就是骗人。
            c.execute(
                "UPDATE action_runs SET state='interrupted', "
                "reason=COALESCE(reason,'PCC 重启时会话已丢失'), ended_at=? "
                "WHERE state='in_progress'", (time.time(),))

    @staticmethod
    def _add_column(c: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
        """幂等增列：只在该列确实缺失时执行 ALTER。"""
        try:
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        except sqlite3.Error:
            return
        if cols and column not in cols:
            c.execute(ddl)

    # ------------------------------------------------------------------ metrics
    def record_metric(self, host_id: str, snapshot: dict, ts: float | None = None) -> None:
        """写入一条本机资源快照。

        Phase 0 审计发现：`metrics` 表从来没有 INSERT，导致仪表盘永远是空的。
        采集必须在这里落库，否则"真实数据"无从谈起。
        """
        if not snapshot:
            return
        self.insert("metrics", {
            "host_id": host_id,
            "ts": float(ts if ts is not None else time.time()),
            "cpu": snapshot.get("cpu"),
            "mem": snapshot.get("mem"),
            "disk": snapshot.get("disk"),
            "net_rx": snapshot.get("net_rx"),
            "net_tx": snapshot.get("net_tx"),
            "load1": snapshot.get("load1"),
            "uptime": snapshot.get("uptime"),
        })

    def latest_metric(self, host_id: str):
        return self.q1("SELECT * FROM metrics WHERE host_id=? ORDER BY ts DESC LIMIT 1",
                       (host_id,))

    # ------------------------------------------------------------------ query
    def q(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, tuple(args)).fetchall()

    def q1(self, sql: str, args: Iterable = ()) -> sqlite3.Row | None:
        return self.conn().execute(sql, tuple(args)).fetchone()

    def scalar(self, sql: str, args: Iterable = (), default=None):
        row = self.q1(sql, args)
        if row is None:
            return default
        return row[0]

    def execute(self, sql: str, args: Iterable = ()) -> int:
        if self.read_only:
            raise RuntimeError("read-only PCC context cannot write the database")
        with self._write_lock:
            cur = self.conn().execute(sql, tuple(args))
            return cur.rowcount

    def insert(self, table: str, row: dict) -> None:
        cols = ", ".join(row.keys())
        ph = ", ".join("?" for _ in row)
        self.execute(f"INSERT INTO {table} ({cols}) VALUES ({ph})", list(row.values()))

    def update(self, table: str, key_col: str, key_val: Any, row: dict) -> int:
        if not row:
            return 0
        sets = ", ".join(f"{k}=?" for k in row)
        return self.execute(f"UPDATE {table} SET {sets} WHERE {key_col}=?",
                            list(row.values()) + [key_val])

    def tx(self):
        return _Tx(self)

    # ------------------------------------------------------------------ misc
    def get_setting(self, key: str, default=None):
        row = self.q1("SELECT value FROM settings WHERE key=?", (key,))
        return util.loads(row["value"], default) if row else default

    def set_setting(self, key: str, value) -> None:
        self.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, util.dumps(value)))

    def audit(self, actor: str, action: str, target: str = "", result: str = "ok",
              ip: str = "", detail: Any = None) -> None:
        try:
            self.insert("audit", {
                "ts": util.now(), "actor": actor, "action": action, "target": target,
                "ip": ip, "result": result, "detail": util.dumps(util.redact(detail or {})),
            })
        except Exception:
            pass

    def prune(self, metrics_days: int = 30, task_days: int = 90) -> None:
        cutoff = util.now() - metrics_days * 86400
        self.execute("DELETE FROM metrics WHERE ts < ?", (cutoff,))
        tcut = util.now() - task_days * 86400
        self.execute("DELETE FROM tasks WHERE ended_at IS NOT NULL AND ended_at < ?", (tcut,))
        self.execute("DELETE FROM sessions WHERE expires_at < ?", (util.now(),))
        # 登录失败计数同样要清理：锁定期已过且一周没有新失败的 IP 行没有价值
        self.execute(
            "DELETE FROM login_failures WHERE last_ts < ? AND "
            "COALESCE(locked_until, 0) < ?",
            (util.now() - 7 * 86400, util.now()))
        # MCP 调用量大（每次工具调用一行），单独给一个较短的保留窗口；
        # audit 是安全证据，窗口更长但**必须清理**，否则 MCP 上来后无限增长。
        try:
            self.execute("DELETE FROM mcp_calls WHERE ts < ?",
                         (util.now() - 30 * 86400,))
            self.execute("DELETE FROM audit WHERE ts < ?",
                         (util.now() - 180 * 86400,))
        except Exception:  # noqa: BLE001 —— 旧库可能还没有这些表
            pass


class _Tx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        self.db.conn().execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        c = self.db.conn()
        if exc_type is None:
            c.execute("COMMIT")
        else:
            c.execute("ROLLBACK")
        return False


def to_dict(row: sqlite3.Row | None) -> dict:
    if row is None:
        return {}
    d = dict(row)
    for k, v in list(d.items()):
        if isinstance(v, str) and v[:1] in "[{" and v[-1:] in "]}":
            try:
                d[k] = json.loads(v)
            except Exception:
                pass
    return d


def _apply_pragmas(c: sqlite3.Connection) -> None:
    """设置 PRAGMA，并对「locking protocol」做一次退避重试。

    场景：上一个进程被 SIGKILL，留下了孤儿 -wal/-shm；新连接在
    journal_mode/synchronous 上可能拿到 SQLITE_PROTOCOL。这里重试两次，
    仍失败则抛出带操作指引的明确错误（绝不自动删除用户数据库文件）。
    """
    import time as _t
    last = None
    for attempt in range(3):
        try:
            mode = (c.execute("PRAGMA journal_mode").fetchone() or [""])[0]
            if str(mode).lower() != "wal":
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                except sqlite3.OperationalError:
                    pass
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=30000")
            return
        except sqlite3.OperationalError as e:
            last = e
            if "locking protocol" not in str(e).lower():
                raise
            _t.sleep(0.2 * (attempt + 1))
    raise RuntimeError(
        "database is in a bad lock state (stale -wal/-shm). "
        f"原错误: {last}. 请确认没有其它 PCC 进程在跑，然后停服后删除 "
        "pcc.db-shm / pcc.db-wal 再启动。")
