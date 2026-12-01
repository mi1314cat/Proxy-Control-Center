"""Agent-local configuration.

Layout:
  /etc/proxy-control-center-agent/agent.env      KEY=VALUE, 0600
  /etc/proxy-control-center-agent/agent.secret   32 bytes, base64url, 0600
  /var/lib/proxy-control-center-agent/           state (spool, pin, last inventory)
"""
from __future__ import annotations

import os

DEFAULT_ETC = os.environ.get("PCC_AGENT_ETC", "/etc/proxy-control-center-agent")
DEFAULT_STATE = os.environ.get("PCC_AGENT_STATE", "/var/lib/proxy-control-center-agent")
DEFAULT_PREFIX = os.environ.get("PCC_AGENT_PREFIX", "/opt/proxy-control-center-agent")


def _read_env(path: str) -> dict:
    out = {}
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


class AgentConfig:
    def __init__(self, etc: str = DEFAULT_ETC, state: str = DEFAULT_STATE,
                 prefix: str = DEFAULT_PREFIX):
        self.etc = etc
        self.state = state
        self.prefix = prefix
        self.env_file = os.path.join(etc, "agent.env")
        self.secret_file = os.path.join(etc, "agent.secret")
        self.pin_file = os.path.join(state, "server.pin")
        self._env = _read_env(self.env_file)

    # ------------------------------------------------------------------ values
    def get(self, key: str, default: str = "") -> str:
        return os.environ.get(key) or self._env.get(key) or default

    def get_int(self, key: str, default: int) -> int:
        try:
            return int(self.get(key, str(default)))
        except Exception:
            return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        v = self.get(key, "").strip().lower()
        return v in ("1", "true", "yes", "on") if v else default

    @property
    def server_url(self) -> str:
        return self.get("PCC_SERVER_URL", "").rstrip("/")

    @property
    def host_id(self) -> str:
        return self.get("PCC_HOST_ID", "")

    @property
    def agent_id(self) -> str:
        return self.get("PCC_AGENT_ID", "")

    @property
    def insecure(self) -> bool:
        return self.get_bool("PCC_INSECURE", False)

    @property
    def ca_file(self) -> str:
        return self.get("PCC_CA_FILE", "")

    @property
    def allow_pty(self) -> bool:
        return self.get_bool("PCC_ALLOW_PTY", True)

    @property
    def manifests_dir(self) -> str:
        return self.get("PCC_MANIFESTS", os.path.join(self.prefix, "manifests"))

    @property
    def poll_wait(self) -> int:
        return self.get_int("PCC_POLL_WAIT", 25)

    # ------------------------------------------------------------------ state
    def load_secret(self) -> bytes | None:
        try:
            from . import signing
            with open(self.secret_file, "r", encoding="utf-8") as fh:
                raw = fh.read().strip()
            return signing.b64d(raw) if raw else None
        except Exception:
            return None

    def save_secret(self, secret: bytes) -> None:
        from . import signing
        os.makedirs(self.etc, exist_ok=True)
        tmp = self.secret_file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(signing.b64e(secret) + "\n")
        os.replace(tmp, self.secret_file)

    def save_env(self, values: dict) -> None:
        os.makedirs(self.etc, exist_ok=True)
        merged = dict(self._env)
        merged.update({k: str(v) for k, v in values.items()})
        lines = ["# proxy-control-center agent - managed by install.sh"]
        for k in sorted(merged):
            lines.append(f"{k}={merged[k]}")
        tmp = self.env_file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        os.replace(tmp, self.env_file)
        self._env = merged

    def load_pin(self) -> str:
        try:
            with open(self.pin_file, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return ""

    def save_pin(self, pin: str) -> None:
        os.makedirs(self.state, exist_ok=True)
        tmp = self.pin_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(pin + "\n")
        os.replace(tmp, self.pin_file)

    def ensure_dirs(self) -> None:
        for d in (self.etc, self.state):
            os.makedirs(d, exist_ok=True)
        try:
            os.chmod(self.etc, 0o700)
        except OSError:
            pass
