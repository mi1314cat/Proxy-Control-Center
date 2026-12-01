"""Mihomo / Sing-box / Hysteria2 客户端 Adapter。

依据 reports/02-client-capabilities.md 的实测结论实现：
  * Mihomo 分发：lan_server.py **裸进程**（无 systemd，ppid=1），0.0.0.0:19100，/sub/<token>
  * Sing-box 分发：sb-client-sub.service，0.0.0.0:9293，/sub/<token> 与 /sub/<token>/tun
  * Hysteria2：**确认没有局域网分发**（如实报告 supported=False）
  * CC 上共有 4 个分发面，所以识别必须按「端口 + 进程归属」，不能按 URL 形态
"""
from __future__ import annotations

import json
import re

from .base import (STATUS_FAILED, STATUS_NOT_INSTALLED, STATUS_OK, STATUS_UNVERIFIED,
                   ClientSnapshot, LanDistribution)


class _Base:
    client_id = ""
    candidate_dirs: list[str] = []
    service = ""

    def __init__(self, executor, install_dir: str = ""):
        self.ex = executor
        self.install_dir = install_dir

    # ------------------------------------------------------------------ 基础
    def _run(self, argv, timeout=20):
        return self.ex.run(argv, timeout=timeout)

    def _bash(self, script, timeout=20):
        return self._run(["bash", "-c", script], timeout=timeout)

    def _cat(self, path) -> str:
        r = self._run(["cat", path])
        return (r.stdout or "") if r.ok else ""

    def _first_dir(self) -> str:
        if self.install_dir:
            return self.install_dir
        script = "; ".join(
            f'if [ -d "{d}" ]; then echo "{d}"; exit 0; fi' for d in self.candidate_dirs)
        r = self._bash(script) if script else None
        if r and (r.stdout or "").strip():
            return r.stdout.strip().splitlines()[0]
        return ""

    def _svc(self, unit) -> str:
        r = self._run(["systemctl", "is-active", unit])
        out = (r.stdout or "").strip().splitlines()
        return out[0] if out else "unknown"

    def _listeners(self, proc_hint: str) -> list[dict]:
        r = self._run(["ss", "-lntp"])
        out = []
        for line in (r.stdout or "").splitlines()[1:]:
            m = re.search(r"(\S+):(\d+)\s+\S+\s+(.*)$", line)
            if not m:
                continue
            if proc_hint and proc_hint not in m.group(3).lower():
                continue
            out.append({"bind": m.group(1), "port": int(m.group(2)),
                        "proto": "tcp", "process": proc_hint})
        return out

    def _find_by_port_proc(self, port_hint: int | None, proc_hint: str) -> dict:
        """按「端口 + 进程」定位分发实例（CC 上有 4 个分发面，不能靠 URL 猜）。"""
        r = self._run(["ss", "-lntp"])
        for line in (r.stdout or "").splitlines():
            if proc_hint and proc_hint not in line.lower():
                continue
            m = re.search(r"(\S+):(\d+)\s", line)
            if not m:
                continue
            port = int(m.group(2))
            if port_hint and port != port_hint:
                continue
            pm = re.search(r'pid=(\d+)', line)
            return {"bind": m.group(1), "port": port,
                    "pid": int(pm.group(1)) if pm else None}
        return {}

    def _mask(self, s: str) -> str:
        if not s:
            return ""
        if len(s) <= 8:
            return "*" * len(s)
        return s[:4] + "*" * (len(s) - 8) + s[-4:]

    def probe(self) -> ClientSnapshot:      # pragma: no cover - 子类实现
        raise NotImplementedError


# =========================================================================== Mihomo
class MihomoClientAdapter(_Base):
    client_id = "mihomo"
    candidate_dirs = ["/root/catmi/mihomo-client", "/etc/mihomo-client", "/opt/mihomo-client"]
    service = "mihomo-client.service"

    def probe(self) -> ClientSnapshot:
        snap = ClientSnapshot(client_id=self.client_id)
        d = self._first_dir()
        if not d:
            snap.status = STATUS_NOT_INSTALLED
            return snap
        snap.install_dir = d
        snap.installed = True
        snap.config_path = f"{d}/conf/config.yaml"

        for cand in (f"{d}/mihomo", "/usr/local/bin/mihomo"):
            r = self._bash(f'test -x "{cand}" && "{cand}" -v | head -1')
            if r.ok and r.stdout.strip():
                snap.engine_version = r.stdout.strip().splitlines()[0][:120]
                break

        snap.service_name = self.service
        snap.service_status = self._svc(self.service)
        snap.log_hint = f"journalctl -u {self.service} -n 200 (或 {d}/mihomo.log)"

        # provider（节点）分文件
        r = self._bash(f'ls -1 "{d}"/conf/config.d/*.yaml 2>/dev/null | head -500')
        files = [x for x in (r.stdout or "").splitlines() if x.strip()]
        snap.nodes = [{"name": f.rsplit("/", 1)[-1].rsplit(".", 1)[0],
                       "source": f} for f in files]
        snap.node_count = len(files)

        # Clash API 是 Mihomo 的机器可读入口
        api = self._find_by_port_proc(9090, "mihomo")
        if api:
            snap.subscriptions.append({"name": "clash-api",
                                       "url_masked": f"http://127.0.0.1:{api['port']}"})
            snap.subscription_count = 1
            snap.subscription_result = "Clash API 可用（未主动拉取以免影响运行实例）"

        snap.inbounds = self._listeners("mihomo")
        snap.lan = self._lan(d)
        snap.status = STATUS_OK
        return snap

    def _lan(self, d: str) -> LanDistribution:
        inst = self._find_by_port_proc(19100, "python")
        if not inst:
            return LanDistribution(supported=False,
                                   notes="未检测到 lan_server.py 进程（Mihomo 分发的裸进程可能已退出）")
        lan = LanDistribution(
            supported=True, service="(无 systemd，裸进程)", status="active",
            bind=inst["bind"], port=inst["port"],
            config_path=f"{d}/lan_server.py",
            notes="lan_server.py 由 client.sh 菜单 12 拉起，无 systemd 托管；主机重启后需重新拉起")
        host = lan.bind if lan.bind not in ("0.0.0.0", "*") else "<LAN-IP>"
        lan.url = f"http://{host}:{lan.port}/sub/<token>"
        lan.log_hint = "该实例无 journald，查看 /proc/<pid>/fd 或进程 stdout"
        r = self._bash('tr "\\0" "\\n" < /proc/%s/environ 2>/dev/null | grep -E "^LAN_TOKEN=|^LAN_ROOT=" '
                       % inst["pid"]) if inst.get("pid") else None
        if r and r.ok:
            for line in (r.stdout or "").splitlines():
                if line.startswith("LAN_TOKEN="):
                    lan.token_masked = self._mask(line.split("=", 1)[1])
                    lan.token_path = f"/proc/{inst['pid']}/environ"
                elif line.startswith("LAN_ROOT="):
                    lan.config_path = line.split("=", 1)[1]
        return lan


# =========================================================================== Sing-box
class SingBoxClientAdapter(_Base):
    client_id = "sing-box"
    candidate_dirs = ["/opt/sb-client", "/root/catmi/sb-client", "/etc/sing-box-client"]
    service = "sb-client.service"
    LAN_SERVICE = "sb-client-sub.service"

    def probe(self) -> ClientSnapshot:
        snap = ClientSnapshot(client_id=self.client_id)
        d = self._first_dir()
        if not d:
            snap.status = STATUS_NOT_INSTALLED
            return snap
        snap.install_dir = d
        snap.installed = True
        snap.config_path = f"{d}/conf"

        for cand in (f"{d}/core/sing-box", "/usr/local/bin/sing-box"):
            r = self._bash(f'test -x "{cand}" && "{cand}" version | head -1')
            if r.ok and r.stdout.strip():
                m = re.search(r"version\s+([0-9][0-9A-Za-z.\-]+)", r.stdout)
                snap.engine_version = (m.group(1) if m
                                       else r.stdout.strip().splitlines()[0])[:120]
                break

        snap.service_name = self.service
        snap.service_status = self._svc(self.service)
        snap.log_hint = f"journalctl -u {self.service} -n 200"

        r = self._bash(f'ls -1 "{d}"/nodes/* 2>/dev/null | head -500')
        nodes = [{"name": x.rsplit("/", 1)[-1], "source": x}
                 for x in (r.stdout or "").splitlines() if x.strip()]
        snap.nodes = nodes
        snap.node_count = len(nodes)

        raw = self._cat(f"{d}/subscriptions.json")
        subs = []
        if raw.strip():
            try:
                data = json.loads(raw)
                seq = data if isinstance(data, list) else data.get("subscriptions", [])
                for s in seq[:100]:
                    if not isinstance(s, dict):
                        continue
                    subs.append({"name": s.get("name") or s.get("id") or "",
                                 "url_masked": self._mask(s.get("url") or ""),
                                 "nodes": s.get("nodes"),
                                 "added_at": s.get("added_at")})
            except Exception:
                snap.subscription_result = "subscriptions.json 解析失败"
        snap.subscriptions = subs
        snap.subscription_count = len(subs)

        snap.inbounds = self._listeners("sing-box")
        snap.lan = self._lan(d)
        snap.status = STATUS_OK
        return snap

    def _lan(self, d: str) -> LanDistribution:
        r = self._bash(f'test -f /etc/systemd/system/{self.LAN_SERVICE} && echo yes')
        if (r.stdout or "").strip() != "yes":
            return LanDistribution(supported=False,
                                   notes=f"未检测到 {self.LAN_SERVICE}")
        lan = LanDistribution(supported=True, service=self.LAN_SERVICE,
                              status=self._svc(self.LAN_SERVICE),
                              config_path=f"{d}/share-state/sub_server.py",
                              log_hint=f"journalctl -u {self.LAN_SERVICE} -n 200")
        inst = self._find_by_port_proc(9293, "python")
        if inst:
            lan.bind, lan.port = inst["bind"], inst["port"]
        tok_file = f"{d}/share-state/sub-token"
        r = self._bash(f'test -s "{tok_file}" && cat "{tok_file}"')
        if r.ok and (r.stdout or "").strip():
            lan.token_masked = self._mask(r.stdout.strip())
            lan.token_path = tok_file
        if lan.port:
            host = lan.bind if lan.bind not in ("0.0.0.0", "*") else "<LAN-IP>"
            lan.url = f"http://{host}:{lan.port}/sub/<token>"
        lan.notes = "由原项目 sub_server.py 提供；内容按请求实时生成，无需手动刷新"
        return lan


# =========================================================================== Hysteria2
class Hysteria2ClientAdapter(_Base):
    client_id = "hysteria2"
    candidate_dirs = ["/root/catmi/hy2_client", "/root/hy2", "/etc/hysteria-client"]
    service = "hysteria-client.service"

    def probe(self) -> ClientSnapshot:
        snap = ClientSnapshot(client_id=self.client_id)
        d = self._first_dir()
        if not d:
            snap.status = STATUS_NOT_INSTALLED
            return snap
        snap.install_dir = d
        snap.installed = True
        snap.config_path = f"{d}/current.yaml"

        # hysteria 的 version 输出先打 ASCII banner，必须全文 grep 版本号
        r = self._bash('test -x /usr/local/bin/hysteria && /usr/local/bin/hysteria version 2>&1')
        if r.ok and (r.stdout or "").strip():
            text = r.stdout
            m = re.search(r"(?:^|\s)(v[0-9]+\.[0-9]+\.[0-9]+)", text)
            if not m:
                m = re.search(r"[Vv]ersion[:\s]+([0-9]+\.[0-9]+\.[0-9]+)", text)
            if m:
                snap.engine_version = m.group(1)[:40]
            else:
                snap.last_error = "hysteria 输出里找不到版本号"

        snap.service_name = self.service
        snap.service_status = self._svc(self.service)
        snap.log_hint = f"journalctl -u {self.service} -n 200"

        # 节点只能按文件枚举（原项目没有机器可读列表）
        r = self._bash(f'ls -1 "{d}"/nodes/*.yaml 2>/dev/null | head -500')
        nodes = [{"name": x.rsplit("/", 1)[-1].rsplit(".", 1)[0], "source": x}
                 for x in (r.stdout or "").splitlines() if x.strip()]
        if not nodes and self._bash(f'test -f "{d}/current.yaml"').ok:
            nodes = [{"name": "current", "source": f"{d}/current.yaml",
                      "status": snap.service_status}]
        snap.nodes = nodes
        snap.node_count = len(nodes)

        r = self._bash('test -f "%s" && echo yes' % f"{d}/current.yaml")
        if (r.stdout or "").strip() == "yes":
            snap.subscriptions = [{"name": "current", "url_masked": ""}]
            snap.subscription_count = 0   # 单文件当前节点，不是 URL 订阅
        snap.subscription_result = "Hysteria2 客户端无 URL 订阅能力（只有 URI 导入）"

        snap.inbounds = self._listeners("hysteria")
        # 审计结论：确认没有局域网分发
        snap.lan = LanDistribution(
            supported=False,
            notes="原项目 Hysteria2 客户端没有局域网分发功能（已审计确认，不虚构）")
        snap.status = STATUS_OK if snap.engine_version else STATUS_UNVERIFIED
        if not snap.engine_version:
            snap.last_error = "找不到 hysteria 内核，版本未知"
        return snap
