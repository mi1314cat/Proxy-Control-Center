"""Xray 客户端 Adapter。

数据来源全部是原项目自己的产物（不解析、不生成配置）：
  * `/opt/xray-browser-dialer/VERSION`               项目版本
  * `xbd` / `xray` 二进制                            内核版本
  * `nodes/*.json`                                   已导入节点
  * `runtime/multi.actual`、`generated/`             运行态与分发产物
  * systemd `xray-client.service`                    运行状态
  * systemd `xbd-share.service` + `lib/share_server.py`  局域网分发
  * `ss -lntp`                                       本地入站监听

执行通过注入的 Executor（本机或 SSH），因此同一份代码既能管本机也能管远程。
"""
from __future__ import annotations

import json
import re

from .base import (STATUS_FAILED, STATUS_NOT_INSTALLED, STATUS_OK,
                   ClientSnapshot, LanDistribution)

CANDIDATE_DIRS = ["/opt/xray-browser-dialer", "/root/catmi/xray-client"]
SERVICE = "xray-client.service"
LAN_SERVICE = "xbd-share.service"


class XrayClientAdapter:
    client_id = "xray"

    def __init__(self, executor, install_dir: str = ""):
        self.ex = executor
        self.install_dir = install_dir

    # ------------------------------------------------------------------ helpers
    def _run(self, argv, timeout=20):
        return self.ex.run(argv, timeout=timeout)

    def _first_existing(self, dirs):
        if not dirs:
            return ""
        # 注意：必须直接输出目录字面量，不能用 bash 变量（$d 未定义会输出空行）
        script = "; ".join(
            f'if [ -d "{d}" ]; then echo "{d}"; exit 0; fi' for d in dirs)
        r = self._run(["bash", "-c", script])
        return (r.stdout or "").strip().splitlines()[0] if r.stdout.strip() else ""

    def _cat(self, path) -> str:
        r = self._run(["cat", path])
        return (r.stdout or "") if r.ok else ""

    def _service_state(self, unit) -> str:
        r = self._run(["systemctl", "is-active", unit])
        out = (r.stdout or "").strip().splitlines()
        return out[0] if out else "unknown"

    def _listeners(self) -> list[dict]:
        r = self._run(["ss", "-lntp"])
        out = []
        for line in (r.stdout or "").splitlines()[1:]:
            m = re.search(r"(\S+):(\d+)\s+\S+\s+(.*)$", line)
            if not m:
                continue
            addr, port, rest = m.group(1), int(m.group(2)), m.group(3)
            if "xray" not in rest.lower():
                continue
            out.append({"bind": addr, "port": port, "proto": "tcp",
                        "process": "xray"})
        return out

    # ------------------------------------------------------------------ probe
    def probe(self) -> ClientSnapshot:
        snap = ClientSnapshot(client_id=self.client_id)
        d = self.install_dir or self._first_existing(CANDIDATE_DIRS)
        if not d:
            snap.status = STATUS_NOT_INSTALLED
            snap.installed = False
            return snap

        snap.install_dir = d
        snap.installed = True

        # 项目版本
        snap.project_version = self._cat(f"{d}/VERSION").strip()[:80]

        # 内核版本（优先项目自带的二进制）
        for cand in (f"{d}/bin/xray", "/usr/local/bin/xray"):
            r = self._run(["bash", "-c", f'test -x "{cand}" && "{cand}" version | head -1'])
            if r.ok and r.stdout.strip():
                snap.engine_version = r.stdout.strip().splitlines()[0][:120]
                break
        if not snap.engine_version:
            snap.last_error = "xray binary not found in install dir or PATH"

        # 服务
        snap.service_name = SERVICE
        snap.service_status = self._service_state(SERVICE)

        # 配置路径
        nodes_dir = f"{d}/nodes"
        cfg_dir = f"{d}/config"
        r = self._run(["bash", "-c",
                       f'if [ -d "{nodes_dir}" ]; then echo "{nodes_dir}"; '
                       f'elif [ -d "{cfg_dir}" ]; then echo "{cfg_dir}"; fi'])
        snap.config_path = (r.stdout or "").strip() or cfg_dir

        # 节点（只读文件枚举，文件名即节点标识）
        r = self._run(["bash", "-c",
                       f'ls -1 "{nodes_dir}"/*.json 2>/dev/null | head -500'])
        files = [x for x in (r.stdout or "").splitlines() if x.strip()]
        nodes = []
        for f in files:
            name = f.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            nodes.append({"name": name, "source": f, "status": ""})
        snap.nodes = nodes
        snap.node_count = len(nodes)

        # 订阅（原项目把订阅状态写在 generated/ 或 runtime/）
        subs = []
        raw = self._cat(f"{d}/generated/subscriptions.json")
        if raw.strip():
            try:
                data = json.loads(raw)
                if isinstance(data, list):
                    for s in data[:100]:
                        subs.append({
                            "name": s.get("name") or s.get("id") or "",
                            "url_masked": self._mask_url(s.get("url") or ""),
                            "nodes": s.get("nodes"),
                            "added_at": s.get("added_at"),
                        })
                elif isinstance(data, dict):
                    for k, v in list(data.items())[:100]:
                        subs.append({"name": str(k),
                                     "url_masked": self._mask_url(
                                         v if isinstance(v, str) else "")})
            except Exception:
                snap.subscription_result = "subscriptions.json 解析失败"
        snap.subscriptions = subs
        snap.subscription_count = len(subs)

        # 本地入站
        snap.inbounds = self._listeners()

        # 局域网分发
        snap.lan = self._lan(d, snap.inbounds)

        snap.log_hint = f"journalctl -u {SERVICE} -n 200"
        snap.status = STATUS_OK
        return snap

    # ------------------------------------------------------------------ lan
    def _lan(self, d: str, inbounds: list[dict]) -> LanDistribution:
        lan = LanDistribution(supported=False,
                              notes="未检测到 xbd-share 分发服务")
        r = self._run(["bash", "-c",
                       f'test -f /etc/systemd/system/{LAN_SERVICE} && echo yes'])
        if (r.stdout or "").strip() != "yes":
            return lan

        lan.supported = True
        lan.service = LAN_SERVICE
        lan.status = self._service_state(LAN_SERVICE)
        lan.config_path = f"{d}/lib/share_server.py"
        lan.log_hint = f"journalctl -u {LAN_SERVICE} -n 200"

        # 端口：从 ss 里找 python3 进程（share_server.py）
        r = self._run(["ss", "-lntp"])
        for line in (r.stdout or "").splitlines():
            if "python" not in line.lower():
                continue
            m = re.search(r"(\S+):(\d+)\s", line)
            if m:
                lan.bind = m.group(1)
                lan.port = int(m.group(2))
                break

        # token（只读取文件是否存在与指纹，不返回明文）
        for cand in (f"{d}/runtime/share-token", f"{d}/share-token",
                     f"{d}/generated/share-token"):
            r = self._run(["bash", "-c",
                           f'test -s "{cand}" && wc -c < "{cand}"'])
            if r.ok and (r.stdout or "").strip().isdigit():
                lan.token_path = cand
                size = int(r.stdout.strip())
                lan.token_masked = "*" * min(size, 24)
                break

        if lan.bind and lan.port:
            host = lan.bind if lan.bind not in ("0.0.0.0", "*") else "<LAN-IP>"
            lan.url = f"http://{host}:{lan.port}/"
        lan.notes = "由原项目 lib/share_server.py 提供，令牌仅供局域网设备拉取"
        return lan

    @staticmethod
    def _mask_url(url: str) -> str:
        if not url:
            return ""
        return re.sub(r"(/[A-Za-z0-9_-]{16,})", "/****", url)[:200]
