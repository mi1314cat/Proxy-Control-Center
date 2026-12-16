"""Static configuration for the Proxy Control Center server.

Everything is overridable through /etc/proxy-control-center/server.env (KEY=VALUE)
or through real environment variables (env wins over the file).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

ENV_FILE = os.environ.get("PCC_ENV_FILE", "/etc/proxy-control-center/server.env")


def _read_env_file(path: str) -> dict:
    out = {}
    if not os.path.isfile(path):
        return out
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                out[k.strip()] = v
    except OSError:
        pass
    return out


_FILE_ENV = _read_env_file(ENV_FILE)


def env(key: str, default: str = "") -> str:
    return os.environ.get(key, _FILE_ENV.get(key, default))


def env_int(key: str, default: int) -> int:
    try:
        return int(env(key, str(default)))
    except Exception:
        return default


def env_bool(key: str, default: bool = False) -> bool:
    v = env(key, "").strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


@dataclass
class Config:
    # 部署角色（server | client）。空值会让进程拒绝启动，避免"悄悄降级"。
    role: str = env("PCC_ROLE", "")

    # layout
    install_root: str = env("PCC_ROOT", "/opt/proxy-control-center")
    data_dir: str = env("PCC_DATA_DIR", "/var/lib/proxy-control-center")
    etc_dir: str = env("PCC_ETC_DIR", "/etc/proxy-control-center")
    state_dir: str = env("PCC_STATE_DIR", "/var/lib/proxy-control-center/state")

    # network
    bind: str = env("PCC_BIND", "127.0.0.1")
    port: int = env_int("PCC_PORT", 8788)
    # 挂载子路径（例如经 Nginx 反代到 https://host/pcc/ 时设为 /pcc）
    base_path: str = env("PCC_BASE_PATH", "")
    public_base_url: str = env("PCC_PUBLIC_BASE_URL", "")
    behind_proxy: bool = env_bool("PCC_BEHIND_PROXY", True)
    # 只有显式开启、且请求确实来自可信代理（默认回环）时才采信 X-Forwarded-For
    trust_proxy_header: bool = env_bool("PCC_TRUST_PROXY_HEADER", False)
    trusted_proxies: str = env("PCC_TRUSTED_PROXIES", "127.0.0.1,::1")

    # tls (used when PCC_BIND is not loopback and no reverse proxy)
    tls_cert: str = env("PCC_TLS_CERT", "")
    tls_key: str = env("PCC_TLS_KEY", "")
    # auto    = 有配对证书/私钥就启用 TLS；允许 HTTP + 反代（默认，兼容现有部署）
    # off     = 显式禁用原生 TLS（即使配了证书也不加载，应急回退用）
    # require = 非回环监听必须有原生 TLS；回环监听必须由反代终止 TLS
    tls_mode: str = env("PCC_TLS_MODE", "auto").strip().lower() or "auto"
    # 可选：校验证书 SAN 覆盖这个域名（不填只校验配对/有效期/可解析性）
    tls_domain: str = env("PCC_TLS_DOMAIN", "").strip()
    # HSTS 只在 HTTPS 响应上发出；0 = 关闭。默认一年。
    hsts_max_age: int = env_int("PCC_HSTS_MAX_AGE", 15552000)
    hsts_include_subdomains: bool = env_bool("PCC_HSTS_INCLUDE_SUBDOMAINS", False)
    # CC 订阅设置（settings 表 JSON）是否带本机密钥加密：auto|off|required
    settings_encryption: str = env("PCC_SETTINGS_ENCRYPTION", "auto").strip().lower() or "auto"

    # auth
    session_ttl: int = env_int("PCC_SESSION_TTL", 12 * 3600)
    session_idle_ttl: int = env_int("PCC_SESSION_IDLE_TTL", 2 * 3600)
    login_max_failures: int = env_int("PCC_LOGIN_MAX_FAILURES", 8)
    login_lockout_secs: int = env_int("PCC_LOGIN_LOCKOUT", 900)
    # 按来源 IP 的登录限速（与按用户的上限并行）。
    # 阈值必须 **低于** login_max_failures（默认 6 < 8）：撞库者先把自己这个 IP
    # 锁住，永远走不到触发「按用户锁定」那一步 —— 否则对着 admin 连错 8 次就能
    # 把真管理员锁在门外 15 分钟（安全审计实测：9 次失败后正确密码也返回 429）。
    login_ip_max_failures: int = env_int("PCC_LOGIN_IP_MAX_FAILURES", 6)
    login_ip_lockout_secs: int = env_int("PCC_LOGIN_IP_LOCKOUT", 900)
    login_ip_window_secs: int = env_int("PCC_LOGIN_IP_WINDOW", 900)
    cookie_secure: bool = env_bool("PCC_COOKIE_SECURE", False)
    # ★ Cookie 名带版本号，是**有意的迁移**，不是随手改名：
    #   浏览器（Firefox/Chrome 都实现了 "Leave Secure Cookies Alone"）拒绝让
    #   明文 http 的 Set-Cookie 覆盖一条同名、同 host、同 Path 的 **Secure**
    #   旧 Cookie。历史版本在 https 下写过 pcc_session（Secure），后来部署退回
    #   http，普通窗口里那条 Secure 旧 Cookie 永远删不掉、也永远覆盖不掉，
    #   于是登录 200 但 /api/me 401（隐私窗口没有旧 Cookie 所以能进）。
    #   服务端无法用 Set-Cookie 删除它（删除同样被拦），改名是唯一可靠解。
    #   旧名继续被**读取**（见 auth._session_ids），已有会话不会掉线。
    cookie_name: str = env("PCC_COOKIE_NAME", "pcc_session_v2")
    cookie_name_legacy: str = env("PCC_COOKIE_NAME_LEGACY", "pcc_session")
    allow_public_api: bool = env_bool("PCC_ALLOW_PUBLIC_API", False)

    # agent protocol
    agent_poll_timeout: int = env_int("PCC_AGENT_POLL_TIMEOUT", 25)
    agent_offline_after: int = env_int("PCC_AGENT_OFFLINE_AFTER", 90)
    agent_secret_ttl_days: int = env_int("PCC_AGENT_SECRET_TTL_DAYS", 0)  # 0 = no expiry
    task_max_runtime: int = env_int("PCC_TASK_MAX_RUNTIME", 3600)
    task_log_max_lines: int = env_int("PCC_TASK_LOG_MAX_LINES", 20000)

    # 交互终端：空闲/最长存活。原项目菜单常需要人慢慢看，10 分钟回收会让用户
    # 感觉"用到一半突然中断"，这里默认放宽到 1 小时空闲 / 8 小时上限。
    pty_idle_seconds: int = env_int("PCC_PTY_IDLE", 3600)
    pty_max_seconds: int = env_int("PCC_PTY_MAX", 8 * 3600)
    # PTY 白名单目录：解释器（bash/sh/…）只允许执行这些根目录下的脚本。
    # 冒号分隔；原项目源码目录（PCC_LOCAL_SCRIPTS_BASE）总会自动追加。
    pty_script_roots: str = env(
        "PCC_PTY_SCRIPT_ROOTS",
        "/root/catmi:/opt/proxy-control-center:/var/lib/proxy-control-center/projects")

    # HTTP 并发上限（未认证 DoS 的第一道闸；超限直接 503 + Retry-After）
    max_concurrency: int = env_int("PCC_MAX_CONCURRENCY", 64)
    max_conn_per_ip: int = env_int("PCC_MAX_CONN_PER_IP", 16)
    busy_retry_after: int = env_int("PCC_BUSY_RETRY_AFTER", 1)

    # WebSocket Origin 白名单（同源之外的额外允许来源，逗号分隔）
    allowed_origins: str = env("PCC_ALLOWED_ORIGINS", "")

    # metrics retention (days)
    metrics_retention_days: int = env_int("PCC_METRICS_RETENTION_DAYS", 30)

    # 原项目源码目录（adapter 通过 {_scripts} 引用）
    local_scripts_base: str = env("PCC_LOCAL_SCRIPTS_BASE",
                                  "/var/lib/proxy-control-center/projects")
    remote_scripts_base: str = env("PCC_REMOTE_SCRIPTS_BASE",
                                   "/var/lib/proxy-control-center/projects")

    # behavior
    demo_mode: bool = env_bool("PCC_DEMO_MODE", False)
    dev_reload: bool = env_bool("PCC_DEV_RELOAD", False)

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "pcc.db")

    @property
    def secret_path(self) -> str:
        return os.path.join(self.etc_dir, "server.secret")

    @property
    def web_dist(self) -> str:
        # 允许覆盖：源码目录直接运行时 dist 不在 install_root 下
        return env("PCC_WEB_DIST", os.path.join(self.install_root, "web", "dist"))

    @property
    def manifests_dir(self) -> str:
        # 允许显式覆盖（测试 / 自定义目录布局）；默认在安装根目录下
        return env("PCC_MANIFESTS", os.path.join(self.install_root, "manifests"))

    @property
    def initial_admin_path(self) -> str:
        """初始管理员凭据文件。改密成功后必须销毁。只允许 root 读（0600）。"""
        return os.path.join(self.etc_dir, "initial-admin")

    @property
    def mount_path(self) -> str:
        """规范化后的子路径：'' 或 '/pcc'。"""
        p = (self.base_path or "").strip()
        if not p or p == "/":
            return ""
        if not p.startswith("/"):
            p = "/" + p
        return p.rstrip("/")

    @property
    def is_https(self) -> bool:
        return self.tls_enabled or (
            self.behind_proxy and self.cookie_secure)

    @property
    def tls_enabled(self) -> bool:
        """原生 TLS 是否生效（auto/require 且证书+私钥都配置）。"""
        return self.tls_mode != "off" and bool(self.tls_cert and self.tls_key)

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.etc_dir, self.state_dir):
            os.makedirs(d, exist_ok=True)


CONFIG = Config()
