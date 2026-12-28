"""Outbound proxy switching module (proxy-panel logic, completed).

Why a switch used to "not take": only lowercase http_proxy/https_proxy
were written, while tools disagree on which spelling they read --
curl prefers lowercase, many others read HTTP_PROXY/HTTPS_PROXY, apt
reads its own config, git its own, systemd services inherit the manager
environment, non-login shells read bash.bashrc (not profile.d), and an
already-open shell keeps its old values no matter what files change.
Switching therefore has to cover every source, and the current shell
needs an `eval` snippet (a child process cannot change its parent's
environment).

Other projects import this module directly:
    from pcc2 import proxy_switch
    proxy_switch.switch(7890)      # or "127.0.0.1:7890" / full URL
    proxy_switch.off()
    proxy_switch.status()          # per-source values + consistency
    proxy_switch.doctor()          # inconsistencies + dead-port check
    proxy_switch.speedtest(7890)   # TCP + egress + latency via proxy
A dead port is refused by default (switching every tool to a dead
proxy breaks outbound); pass force=True to pre-configure anyway.
All file locations are injectable (root=...) for tests and containers.
"""
from __future__ import annotations

import os
import pwd
import re
import socket
import subprocess
import time
import urllib.request
from urllib.parse import urlparse

# Every spelling some tool actually reads. Lowercase wins for curl,
# uppercase for most others; writing only one set is the classic bug.
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy",
              "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY")
NO_PROXY_VARS = ("no_proxy", "NO_PROXY")
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1"
_BASHRC_BEGIN = "# >>> PCC proxy switch >>>"
_BASHRC_END = "# <<< PCC proxy switch <<<"


def _paths(root=""):
    # root="" means the real system: paths MUST be absolute. Joining
    # "" with "etc/..." yields a relative path, so a switch run from
    # a home directory wrote ./etc/... and never touched /etc --
    # the original "switch does not take" bug.
    base = root or "/"
    return {
        "profile": os.path.join(base, "etc/profile.d/pcc-proxy.sh"),
        "environment": os.path.join(base, "etc/environment"),
        "systemd": os.path.join(
            base, "etc/systemd/system.conf.d/pcc-proxy.conf"),
        "apt": os.path.join(base, "etc/apt/apt.conf.d/99pcc-proxy"),
        "bashrc": os.path.join(base, "etc/bash.bashrc"),
    }


def normalize(target) -> str:
    """7890 / 127.0.0.1:7890 / [::1]:7890 / full URL -> canonical URL."""
    s = str(target).strip()
    if s.isdigit():
        port = int(s)
        if not 1 <= port <= 65535:
            raise ValueError(f"端口无效: {s}")
        return f"http://127.0.0.1:{port}"
    if "://" not in s:
        s = "http://" + s
    m = re.fullmatch(r"(https?|socks5h?)://(\[[0-9a-fA-F:]+\]|[^/:]+)"
                     r":(\d{1,5})/?", s)
    if not m or not 1 <= int(m.group(3)) <= 65535:
        raise ValueError(f"代理地址无效: {target}（用端口如 7890，或 host:port）")
    return f"{m.group(1)}://{m.group(2)}:{m.group(3)}"


def _host_port(url):
    u = urlparse(url)
    return u.hostname, u.port


def env_map(url: str | None, no_proxy: str = DEFAULT_NO_PROXY) -> dict:
    if url is None:
        return {v: "" for v in PROXY_VARS + NO_PROXY_VARS}
    out = {v: url for v in PROXY_VARS}
    out.update({v: no_proxy for v in NO_PROXY_VARS})
    return out


def shell_snippet(url: str | None) -> str:
    """For the already-open shell: eval "$(pcc proxy env 7890)"."""
    if url is None:
        return "unset " + " ".join(PROXY_VARS + NO_PROXY_VARS)
    lines = [f"export {k}={v}" for k, v in env_map(url).items()]
    return "\n".join(lines)


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(content)
    os.replace(tmp, path)  # atomic per file: never a half-written file


def _remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _apply_files(url, root=""):
    p = _paths(root)
    if url is None:
        for name in ("profile", "systemd", "apt"):
            _remove(p[name])
        # Shared files: only strip our vars/block, keep the rest.
        _strip_environment(p["environment"])
        _strip_bashrc(p["bashrc"])
        return list(p.values())
    _write(p["profile"],
           "# PCC proxy switch; do not edit, use: pcc proxy use <port>\n"
           + shell_snippet(url) + "\n")
    _merge_environment(p["environment"], env_map(url))
    _write(p["systemd"], "[Manager]\n" + "".join(
        f'DefaultEnvironment="{k}={v}"\n' for k, v in env_map(url).items()))
    _write(p["apt"],
           f'Acquire::http::Proxy "{url}";\n'
           f'Acquire::https::Proxy "{url}";\n')
    _merge_bashrc(p["bashrc"], url)
    return list(p.values())


def _merge_environment(path, values):
    keep = []
    if os.path.exists(path):
        with open(path) as fh:
            keep = [ln.rstrip("\n") for ln in fh
                    if ln.split("=", 1)[0].strip()
                    not in PROXY_VARS + NO_PROXY_VARS and ln.strip()]
    keep += [f'{k}="{v}"' for k, v in values.items()]
    _write(path, "\n".join(keep) + "\n")


def _strip_environment(path):
    if not os.path.exists(path):
        return
    with open(path) as fh:
        keep = [ln.rstrip("\n") for ln in fh
                if ln.split("=", 1)[0].strip()
                not in PROXY_VARS + NO_PROXY_VARS and ln.strip()]
    _write(path, "\n".join(keep) + ("\n" if keep else ""))


def _bashrc_without_block(text):
    lines, skipping = [], False
    for ln in text.splitlines():
        if ln.strip() == _BASHRC_BEGIN:
            skipping = True
            continue
        if ln.strip() == _BASHRC_END:
            skipping = False
            continue
        if not skipping:
            lines.append(ln)
    return lines


def _merge_bashrc(path, url):
    # Non-login interactive bash reads bash.bashrc, not profile.d;
    # without this block a new terminal tab keeps the old/no proxy.
    lines = []
    if os.path.exists(path):
        with open(path) as fh:
            lines = _bashrc_without_block(fh.read())
    block = [_BASHRC_BEGIN, shell_snippet(url), _BASHRC_END]
    _write(path, "\n".join(lines + block) + "\n")


def _strip_bashrc(path):
    if not os.path.exists(path):
        return
    with open(path) as fh:
        text = fh.read()
    if _BASHRC_BEGIN not in text:
        return
    lines = _bashrc_without_block(text)
    _write(path, "\n".join(lines) + ("\n" if lines else ""))


def _home_env():
    # systemd services often run without HOME; git --global then dies
    # with "$HOME not set" and a Web switch half-applies. Fall back
    # to the passwd home of the current uid.
    env = dict(os.environ)
    if not env.get("HOME"):
        try:
            env["HOME"] = pwd.getpwuid(os.getuid()).pw_dir
        except (KeyError, OSError):
            env["HOME"] = "/root"
    return env


def _git(url, root=""):
    """git ignores env in some builds; set/unset its own config too.
    Returns (name, error|None) -- failures are reported, not hidden."""
    if root:  # tests/containers: never touch the real git config
        return "skipped(root)", None
    errors = []
    for key in ("http.proxy", "https.proxy"):
        argv = (["git", "config", "--global", key, url] if url
                else ["git", "config", "--global", "--unset", key])
        try:
            proc = subprocess.run(argv, capture_output=True, text=True,
                                  timeout=10, env=_home_env())
            # --unset of a missing key exits 5: that is already "off".
            if proc.returncode not in (0, 5):
                errors.append(f"git {key}: {proc.stderr.strip()}")
        except (OSError, subprocess.TimeoutExpired) as e:
            errors.append(f"git {key}: {e}")
    return "git", "; ".join(errors) or None


def _systemd_manager(url, root=""):
    if root:
        return "skipped(root)", None
    pairs = [f"{k}={v}" for k, v in env_map(url).items() if v]
    argv = (["systemctl", "set-environment", *pairs] if url
            else ["systemctl", "unset-environment",
                  *PROXY_VARS, *NO_PROXY_VARS])
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=10)
        if proc.returncode != 0:
            return "systemd-manager", proc.stderr.strip() or "失败"
    except (OSError, subprocess.TimeoutExpired) as e:
        return "systemd-manager", str(e)
    return "systemd-manager", None


def switch(target, root="", verify=True, force=False) -> dict:
    url = normalize(target)
    alive = _port_alive(url) if verify else None
    if verify and not alive and not force:
        # Writing a dead proxy into every source breaks outbound for
        # apt/git/new shells; refuse and change nothing.
        return {"ok": False, "proxy": url, "port_alive": False,
                "written": [],
                "reason": f"代理 {url} 端口不通，已拒绝切换（未改任何配置）；"
                          "确认要预置用 --force"}
    files = _apply_files(url, root)
    extra, errors = [], []
    for name, err in (_git(url, root), _systemd_manager(url, root)):
        extra.append(name)
        if err:
            errors.append(f"{name}: {err}")
    out = {"ok": not errors, "proxy": url, "port_alive": alive,
           "written": files, "also": extra,
           "current_shell": 'eval "$(pcc proxy env ' + url + ')"',
           "note": "已开的终端需执行 current_shell 或重开；"
                   "新终端/服务/apt/git 已全覆盖大小写变量"}
    if errors:
        out["errors"] = errors
    if verify and not alive:
        out["warning"] = "端口不通（force 预置），代理服务起来前出网会失败"
    return out


def off(root="") -> dict:
    files = _apply_files(None, root)
    extra, errors = [], []
    for name, err in (_git(None, root), _systemd_manager(None, root)):
        extra.append(name)
        if err:
            errors.append(f"{name}: {err}")
    out = {"ok": not errors, "proxy": None, "removed": files,
           "also": extra,
           "current_shell": 'eval "$(pcc proxy env off)"'}
    if errors:
        out["errors"] = errors
    return out


def _port_alive(url, timeout=2) -> bool:
    host, port = _host_port(url)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def speedtest(target, repeats=3, timeout=8) -> dict:
    """Measure one proxy: TCP connect, then real egress via HTTP proxy.
    SOCKS proxies get TCP timing only (stdlib urllib has no SOCKS)."""
    url = normalize(target)
    host, port = _host_port(url)
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            tcp_ms = round((time.monotonic() - t0) * 1000, 1)
    except OSError as e:
        return {"ok": False, "proxy": url, "port_alive": False,
                "reason": f"端口不通: {e}"}
    out = {"ok": True, "proxy": url, "port_alive": True, "tcp_ms": tcp_ms}
    if urlparse(url).scheme.startswith("socks"):
        out["note"] = "SOCKS 仅测 TCP 连通；出口请用 curl -x 验证"
        return out
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": url, "https": url}))
    times, egress, last_err = [], None, None
    for _ in range(max(1, repeats)):
        t0 = time.monotonic()
        try:
            with opener.open("https://api.ipify.org",
                             timeout=timeout) as resp:
                egress = resp.read().decode().strip()
            times.append(round((time.monotonic() - t0) * 1000, 1))
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
    out["egress"] = egress
    out["http_ms"] = times
    out["avg_ms"] = round(sum(times) / len(times), 1) if times else None
    if not times:
        out["ok"] = False
        out["reason"] = f"经代理请求失败: {last_err}"
    return out


def _redact_url(value):
    # Proxy URLs may embed credentials (user:pass@host); never echo.
    return re.sub(r"(://)[^/@]+@", r"\1***@", value or "")


def _read_sources(root=""):
    p = _paths(root)
    sources = {"process_env": {v: _redact_url(os.environ.get(v, ""))
                               for v in PROXY_VARS}}
    for name, path in p.items():
        vals = {}
        if os.path.exists(path):
            with open(path) as fh:
                text = fh.read()
            if name == "bashrc":
                m = re.search(re.escape(_BASHRC_BEGIN) + r"(.*?)"
                              + re.escape(_BASHRC_END), text, re.S)
                text = m.group(1) if m else ""
            for v in PROXY_VARS:
                m = re.search(rf'(?<![A-Za-z_]){v}=["\']?([^"\'\s]+)', text)
                if m:
                    vals[v] = _redact_url(m.group(1))
            if name == "apt":
                m = re.search(r'Proxy "([^"]+)"', text)
                if m:
                    vals["apt"] = _redact_url(m.group(1))
        sources[name] = vals
    if not root:
        # Live sources a file scan cannot see.
        git_vals = {}
        for key in ("http.proxy", "https.proxy"):
            try:
                proc = subprocess.run(
                    ["git", "config", "--global", "--get", key],
                    capture_output=True, text=True, timeout=5,
                    env=_home_env())
                if proc.returncode == 0 and proc.stdout.strip():
                    git_vals[key] = _redact_url(proc.stdout.strip())
            except (OSError, subprocess.TimeoutExpired):
                pass
        sources["git"] = git_vals
        sys_vals = {}
        try:
            proc = subprocess.run(["systemctl", "show-environment"],
                                  capture_output=True, text=True, timeout=5)
            for ln in proc.stdout.splitlines():
                k, _, v = ln.partition("=")
                if k in PROXY_VARS and v:
                    sys_vals[k] = _redact_url(v)
        except (OSError, subprocess.TimeoutExpired):
            pass
        sources["systemd_manager"] = sys_vals
    return sources


def status(root="") -> dict:
    sources = _read_sources(root)
    # Consistency is judged on persistent sources; the calling process
    # env is reported separately (an old shell / the PCC service itself
    # legitimately still holds pre-switch values).
    seen = {v for name, vals in sources.items() if name != "process_env"
            for v in vals.values() if v}
    return {"ok": True, "sources": sources,
            "consistent": len(seen) <= 1,
            "proxy": next(iter(seen)) if len(seen) == 1 else None,
            "conflicting": sorted(seen) if len(seen) > 1 else []}


def doctor(root="") -> dict:
    st = status(root)
    problems = []
    if not st["consistent"]:
        problems.append(
            "各来源代理不一致（切换不全）: " + ", ".join(st["conflicting"])
            + "；跑 pcc proxy use <port> 全覆盖重写")
    env = st["sources"]["process_env"]
    lower = {env[v] for v in PROXY_VARS[:4] if env[v]}
    upper = {env[v] for v in PROXY_VARS[4:] if env[v]}
    if lower and upper and lower != upper:
        problems.append("当前进程大小写变量指向不同代理，"
                        "curl 与其他工具会走不同出口")
    proc_seen = lower | upper
    if st["proxy"] and proc_seen and proc_seen != {st["proxy"]}:
        problems.append("当前进程环境仍是旧代理（已开终端需 eval "
                        "\"$(pcc proxy env <port>)\" 或重开）")
    if st["proxy"] and not _port_alive(st["proxy"]):
        problems.append(f"代理 {st['proxy']} 端口不通（服务已挂），"
                        "切换到可用端口或 pcc proxy off")
    # st carries ok=True (status itself succeeded); doctor ok
    # must win, so spread st first.
    return {**st, "ok": not problems, "problems": problems}
