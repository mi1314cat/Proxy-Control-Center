"""SSH 远程执行器：用密钥认证在远端跑原项目脚本，远端**不需要任何常驻服务**。

安全边界：
  * 只允许清单里的主机（HostRegistry）。
  * 只允许清单里的程序（默认白名单：bash/sh/systemctl/journalctl/…）。
  * 远端命令通过 `ssh <host> -- <argv>` 传递**参数数组**，本地不做 shell 拼接；
    ssh 会把参数原样交给远端 sshd 执行（不经过远端 shell 解释，除非我们自己调 bash）。
  * BatchMode=yes：绝不交互提示密码，缺密钥就失败而不是挂住。
  * 每次执行都写审计（由上层调用方负责记录 ExecResult）。
"""
from __future__ import annotations

import shlex
import time

from .base import ExecError, ExecResult, Executor, check_argv

# 远端允许执行的程序白名单（可扩展；必须显式声明，不做通配）
DEFAULT_PROGRAM_ALLOW = {
    "bash", "sh", "systemctl", "journalctl", "ls", "cat", "stat", "readlink",
    "ss", "ip", "uname", "openssl", "tar", "cp", "mv", "rm", "mkdir", "chmod",
    "test", "true", "false", "sleep", "printf", "grep", "sed", "awk", "find",
    "python3", "git", "ufw", "docker", "xray", "xrayls", "mihomo", "sing-box",
    "hysteria", "hysteria2", "sb-client", "xbd",
}


class SSHTarget:
    """一台可被 SSH 管理的主机。"""

    __slots__ = ("name", "host", "user", "port", "key", "extra_opts")

    def __init__(self, name: str, host: str, user: str = "root", port: int = 22,
                 key: str = "", extra_opts: list[str] | None = None):
        self.name = name
        self.host = host
        self.user = user
        self.port = int(port)
        self.key = key
        self.extra_opts = list(extra_opts or [])

    def label(self) -> str:
        """人类可读标识（含端口），仅用于展示与审计。"""
        return f"{self.user}@{self.host}:{self.port}"

    def destination(self) -> str:
        """ssh 的目标写法：user@host（端口由 -p 单独给）。"""
        return f"{self.user}@{self.host}" if self.user else self.host

    def to_dict(self) -> dict:
        return {"name": self.name, "host": self.host, "user": self.user,
                "port": self.port, "key": self.key, "label": self.label()}


class SSHExecutor(Executor):
    name = "ssh"

    def __init__(self, target: SSHTarget, *, program_allow: set[str] | None = None,
                 connect_timeout: int = 10):
        self.target = target
        self.program_allow = program_allow or DEFAULT_PROGRAM_ALLOW
        self.connect_timeout = connect_timeout

    # ------------------------------------------------------------------ 参数拼装
    # 某些链路（家宽/NAT/中间设备）上默认的 DSCP/IPQoS 会让 ssh 在 banner 阶段
    # 卡死（实测 CC→rn）。失败后自动用这组保守参数重试一次。
    _FALLBACK_OPTS = ["-o", "IPQoS=0", "-c", "aes128-gcm@openssh.com"]

    def _ssh_base(self, relaxed: bool = False) -> list[str]:
        argv = [
            "ssh", "-T", "-o", "BatchMode=yes",
            "-o", f"ConnectTimeout={self.connect_timeout}",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3",
        ]
        if relaxed:
            argv += self._FALLBACK_OPTS
        argv += [
            "-p", str(self.target.port),
        ]
        if self.target.key:
            argv += ["-i", self.target.key, "-o", "IdentitiesOnly=yes"]
        argv += self.target.extra_opts
        argv.append(self.target.destination())
        return argv

    def _check_program(self, program: str) -> None:
        base = program.rsplit("/", 1)[-1]
        if base not in self.program_allow and program not in self.program_allow:
            raise ExecError(f"program not in SSH allowlist: {base}")

    # ------------------------------------------------------------------ 执行
    def run(self, argv: list[str], *, env: dict | None = None,
            cwd: str | None = None, timeout: int = 600,
            stdin_data: str | None = None) -> ExecResult:
        argv = check_argv(argv)
        self._check_program(argv[0])

        # 远端命令仍然是一个参数数组：
        #   [env K=V ...] [bash -c 'cd "$1" && shift && exec "$@"' _ <cwd>] <argv...>
        remote: list[str] = []
        if env:
            pairs = [f"{k}={v}" for k, v in env.items() if v is not None]
            if pairs:
                remote += ["env"] + pairs
        if cwd:
            # $1 = cwd，其余参数原样 exec，不做任何字符串拼接
            remote += ["bash", "-c", 'cd "$1" && shift && exec "$@"', "_", cwd]
        remote += argv

        # ★ 关键：ssh 把远端命令的参数用空格拼成一串交给登录 shell，
        #   本地 argv 边界在远端并不保留。因此必须把远端命令整体
        #   shlex.join 成一条经过正确转义的字符串，远端 shell 解析后才安全。
        full = self._ssh_base() + [shlex.join(remote)]
        t0 = time.time()
        # 复用本机执行器跑 ssh 客户端本身
        from .local import LocalExecutor
        res = LocalExecutor(target=self.target.name).run(
            full, env=None, timeout=timeout, stdin_data=stdin_data)
        if res.exit_code == 255 and _looks_like_link_trouble(res.stderr or ""):
            # 链路级失败（banner/kex/超时）重试一次：IPQoS=0 + 固定 cipher
            from .local import LocalExecutor as _LE
            retry = _LE(target=self.target.name).run(
                self._ssh_base(relaxed=True) + [shlex.join(remote)],
                env=None, timeout=timeout, stdin_data=stdin_data)
            retry.argv = argv
            retry.backend = self.name
            retry.target = self.target.label()
            retry.duration = time.time() - t0
            res = retry
        res.backend = self.name
        res.target = self.target.label()
        res.duration = time.time() - t0
        res.argv = argv
        if res.exit_code == 255:
            raise ExecError(
                f"ssh to {self.target.label()} failed (exit 255): "
                f"{(res.stderr or '').strip()[:300]}")
        return res

    def probe(self) -> dict:
        """连通性自检：跑 `true`。"""
        try:
            r = self.run(["true"], timeout=self.connect_timeout + 5)
            return {"backend": "ssh", "target": self.target.label(),
                    "available": r.ok, "exit_code": r.exit_code,
                    "duration_sec": round(r.duration, 2)}
        except ExecError as e:
            return {"backend": "ssh", "target": self.target.label(),
                    "available": False, "error": str(e)}


def _looks_like_link_trouble(stderr: str) -> bool:
    low = (stderr or "").lower()
    return any(k in low for k in ("banner exchange", "kex_exchange_identification",
                                  "connection timed out", "connection reset",
                                  "operation timed out", "no route to host",
                                  "connection closed by remote host"))


class HostRegistry:
    """允许被管理的主机白名单。未登记的主机一律拒绝。"""

    def __init__(self) -> None:
        self._targets: dict[str, SSHTarget] = {}

    def add(self, target: SSHTarget) -> None:
        self._targets[target.name] = target

    def get(self, name: str) -> SSHTarget | None:
        return self._targets.get(name)

    def all(self) -> list[SSHTarget]:
        return list(self._targets.values())

    def executor_for(self, name: str | None) -> Executor:
        """name 为空或 'local' → 本机执行器；否则必须是白名单内的主机。"""
        from .local import LocalExecutor
        if not name or name in ("local", "localhost"):
            return LocalExecutor("localhost")
        target = self.get(name)
        if target is None:
            raise ExecError(f"host not in allowlist: {name}")
        return SSHExecutor(target)

    @classmethod
    def from_ssh_config(cls, path: str = "", allow_hosts: list[str] | None = None):
        """从 ~/.ssh/config 读取主机（只取白名单内的 Host 段）。

        这是一个便利方法；生产环境建议显式登记，而不是整份 config 放行。
        """
        import os
        import re
        reg = cls()
        path = path or os.path.expanduser("~/.ssh/config")
        if not os.path.isfile(path):
            return reg
        want = set(allow_hosts or [])
        cur: dict | None = None
        blocks: list[dict] = []
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                m = re.match(r"^(\w+)\s+(.+)$", s)
                if not m:
                    continue
                key, val = m.group(1).lower(), m.group(2).strip()
                if key == "host":
                    if cur:
                        blocks.append(cur)
                    cur = {"name": val.split()[0], "host": "", "user": "root",
                           "port": 22, "key": ""}
                elif cur is not None:
                    if key == "hostname":
                        cur["host"] = val
                    elif key == "user":
                        cur["user"] = val
                    elif key == "port":
                        try:
                            cur["port"] = int(val)
                        except ValueError:
                            pass
                    elif key == "identityfile":
                        cur["key"] = os.path.expanduser(val)
        if cur:
            blocks.append(cur)
        for b in blocks:
            if b["name"] == "*" or not b.get("host"):
                continue
            if want and b["name"] not in want:
                continue
            reg.add(SSHTarget(b["name"], b["host"], b["user"], b["port"], b["key"]))
        return reg
