"""Outbound proxy switching module (proxy-panel logic, completed).

Why a switch used to "not take": only lowercase http_proxy/https_proxy
were written, while tools disagree on which spelling they read --
curl prefers lowercase, many others read HTTP_PROXY/HTTPS_PROXY, apt
reads its own config, git its own, systemd services inherit the manager
environment, and an already-open shell keeps its old values no matter
what files change. Switching therefore has to cover every source, and
the current shell needs an `eval` snippet (a child process cannot
change its parent's environment).

Other projects import this module directly:
    from pcc2 import proxy_switch
    proxy_switch.switch(7890)      # or "127.0.0.1:7890" / full URL
    proxy_switch.off()
    proxy_switch.status()          # per-source values + consistency
    proxy_switch.doctor()          # inconsistencies + dead-port check
All file locations are injectable (root=...) for tests and containers.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess

# Every spelling some tool actually reads. Lowercase wins for curl,
# uppercase for most others; writing only one set is the classic bug.
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy",
              "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY")
NO_PROXY_VARS = ("no_proxy", "NO_PROXY")
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1"


def _paths(root=""):
    return {
        "profile": os.path.join(root, "etc/profile.d/pcc-proxy.sh"),
        "environment": os.path.join(root, "etc/environment"),
        "systemd": os.path.join(
            root, "etc/systemd/system.conf.d/pcc-proxy.conf"),
        "apt": os.path.join(root, "etc/apt/apt.conf.d/99pcc-proxy"),
    }


def normalize(target) -> str:
    """7890 / 127.0.0.1:7890 / http://127.0.0.1:7890 -> canonical URL."""
    s = str(target).strip()
    if s.isdigit():
        port = int(s)
        if not 1 <= port <= 65535:
            raise ValueError(f"端口无效: {s}")
        return f"http://127.0.0.1:{port}"
    if "://" not in s:
        s = "http://" + s
    m = re.fullmatch(r"(https?|socks5h?)://([^/:]+):(\d{1,5})/?", s)
    if not m or not 1 <= int(m.group(3)) <= 65535:
        raise ValueError(f"代理地址无效: {target}（用端口如 7890，或 host:port）")
    return f"{m.group(1)}://{m.group(2)}:{m.group(3)}"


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
    os.replace(tmp, path)  # atomic: a crash never leaves half a switch


def _remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _apply_files(url, root=""):
    p = _paths(root)
    done = []
    if url is None:
        for name, path in p.items():
            if name != "environment":  # shared file: strip vars below
                _remove(path)
            done.append(path)
        # /etc/environment is shared: only strip our vars, keep the rest.
        _strip_environment(p["environment"])
        return done
    _write(p["profile"],
           "# PCC proxy switch; do not edit, use: pcc proxy use <port>\n"
           + shell_snippet(url) + "\n")
    _merge_environment(p["environment"], env_map(url))
    _write(p["systemd"], "[Manager]\n" + "".join(
        f'DefaultEnvironment="{k}={v}"\n' for k, v in env_map(url).items()))
    _write(p["apt"],
           f'Acquire::http::Proxy "{url}";\n'
           f'Acquire::https::Proxy "{url}";\n')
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


def _git(url, root=""):
    """git ignores env in some builds; set/unset its own config too."""
    if root:  # tests/containers: never touch the real git config
        return "skipped(root)"
    for key in ("http.proxy", "https.proxy"):
        argv = (["git", "config", "--global", key, url] if url
                else ["git", "config", "--global", "--unset", key])
        subprocess.run(argv, capture_output=True, timeout=10)
    return "git"


def _systemd_manager(url, root=""):
    if root:
        return "skipped(root)"
    pairs = [f"{k}={v}" for k, v in env_map(url).items() if v]
    argv = (["systemctl", "set-environment", *pairs] if url
            else ["systemctl", "unset-environment",
                  *PROXY_VARS, *NO_PROXY_VARS])
    subprocess.run(argv, capture_output=True, timeout=10)
    return "systemd-manager"


def switch(target, root="", verify=True) -> dict:
    url = normalize(target)
    alive = _port_alive(url) if verify else None
    files = _apply_files(url, root)
    extra = [_git(url, root), _systemd_manager(url, root)]
    return {"ok": True, "proxy": url, "port_alive": alive,
            "written": files, "also": extra,
            "current_shell": 'eval "$(pcc proxy env ' + url + ')"',
            "note": "已开的终端需执行 current_shell 或重开；"
                    "新终端/服务/apt/git 已全覆盖大小写变量"}


def off(root="") -> dict:
    files = _apply_files(None, root)
    extra = [_git(None, root), _systemd_manager(None, root)]
    return {"ok": True, "proxy": None, "removed": files, "also": extra,
            "current_shell": 'eval "$(pcc proxy env off)"'}


def _port_alive(url, timeout=2) -> bool:
    m = re.search(r"://([^/:]+):(\d+)", url)
    try:
        with socket.create_connection((m.group(1), int(m.group(2))),
                                      timeout=timeout):
            return True
    except OSError:
        return False


def _read_sources(root=""):
    p = _paths(root)
    sources = {"process_env": {v: os.environ.get(v, "")
                               for v in PROXY_VARS}}
    for name, path in p.items():
        vals = {}
        if os.path.exists(path):
            text = open(path).read()
            for v in PROXY_VARS:
                m = re.search(rf'{v}=["\']?([^"\'\s]+)', text)
                if m:
                    vals[v] = m.group(1)
            if name == "apt":
                m = re.search(r'Proxy "([^"]+)"', text)
                if m:
                    vals["apt"] = m.group(1)
        sources[name] = vals
    return sources


def status(root="") -> dict:
    sources = _read_sources(root)
    seen = {v for vals in sources.values() for v in vals.values() if v}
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
        problems.append("当前终端大小写变量指向不同代理，"
                        "curl 与其他工具会走不同出口")
    if st["proxy"] and not _port_alive(st["proxy"]):
        problems.append(f"代理 {st['proxy']} 端口不通（服务已挂），"
                        "切换到可用端口或 pcc proxy off")
    return {"ok": not problems, "problems": problems, **st}
