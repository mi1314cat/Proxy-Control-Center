"""Mihomo / Sing-box / Hysteria2 客户端 Adapter（按 CC 真实布局重写）。

CC 实测（read-only）确立的四个分发面归属：
  * 18090 → `<xbd>/xbd-dist/lib/web/panel.py`                xbd 的 Web 面板（不是分发面）
  * 18190 → `<xbd>/lib/share_server.py`（xbd-share.service）  Xray 客户端局域网分发
  * 19100 → `<mihomo>/src/share/lan_server.py` 裸进程（无 systemd，ppid=1）
  * 9293  → `<sb>/share-state/sub_server.py`（sb-client-sub.service）
  * 8095  → /root/config-share/server.py                     公共配置分享（不属于任何内核）
所以识别只能按「systemd 单元 MainPID / 项目自己的状态文件」，
绝不能按「python3」或 URL 形态去猜。
"""
from __future__ import annotations

import json
import os
import re
import shlex

from .base import (STATUS_NOT_INSTALLED, STATUS_OK, STATUS_UNVERIFIED,
                   ClientSnapshot, LanDistribution)
from .probe import (Probe, dirs_from_env, join_texts, mask_token, mask_url,
                    merge_listeners, unit_pids)
from .redact import summarize_config, yaml_count_list_items


class _Base:
    client_id = ""
    candidate_dirs: list[str] = []
    env_dirs = ""
    service = ""
    markers: tuple[str, ...] = ()
    binaries: tuple[str, ...] = ()

    def __init__(self, executor, install_dir: str = "",
                 candidate_dirs: list[str] | None = None):
        self.ex = executor
        self.install_dir = install_dir
        self.candidate_dirs = list(
            candidate_dirs or dirs_from_env(self.env_dirs, self.candidate_dirs))
        self.last_probe: Probe | None = None

    # ------------------------------------------------------------------ 公共
    def _locate(self, p: Probe) -> dict:
        if self.install_dir:
            p.tried_paths.append(self.install_dir)
            return {"dir": self.install_dir, "how": "explicit",
                    "tried": [self.install_dir], "binary": ""}
        loc = p.resolve_install(
            self.candidate_dirs, unit=self.service, markers=self.markers,
            binaries=self.binaries,
            purpose=f"{self.client_id} 安装目录定位（候选目录 → 单元 ExecStart → PATH）")
        p.tried_paths.extend(loc["tried"])
        return loc

    def _fill_service(self, p: Probe, snap: ClientSnapshot) -> dict:
        unit = p.unit(self.service) if self.service else {
            "loaded": False, "name": "", "active": "", "sub": "", "main_pid": 0,
            "unit_file_state": "", "exec_start": "", "exec_paths": [], "fragment_path": ""}
        snap.service_name = unit["name"] if unit["loaded"] else ""
        snap.service_status = (unit["active"] or "unknown") if unit["loaded"] else "n/a"
        snap.service_sub_state = unit["sub"] if unit["loaded"] else ""
        snap.service_pid = unit["main_pid"] or None
        if not unit["loaded"]:
            snap.fail_field("service", f"{self.service} 不存在（LoadState=not-found）")
        return unit

    def _inbounds(self, p: Probe, unit: dict, declared: list[dict]) -> list[dict]:
        net = p.net()
        pids = unit_pids(unit.get("main_pid") or 0, net["ppid"])
        live = [row for row in net["listeners"]
                if set(row.get("pids") or []) & pids] if pids else []
        return merge_listeners(declared, live)

    def _set_status(self, snap: ClientSnapshot, evidence_sources: int) -> None:
        if not snap.installed:
            snap.status = STATUS_NOT_INSTALLED
        elif evidence_sources == 0:
            snap.status = STATUS_UNVERIFIED
            if not snap.last_error:
                snap.fail_field("facts", "安装目录存在，但没有任何一项事实能读出来")
        else:
            snap.status = STATUS_OK

    @staticmethod
    def _ts(value) -> float | None:
        try:
            v = float(str(value).strip())
        except Exception:
            return None
        return v if v > 0 else None

    @staticmethod
    def _int(value) -> int | None:
        try:
            return int(str(value).strip())
        except Exception:
            return None


# =========================================================================== Mihomo
class MihomoClientAdapter(_Base):
    client_id = "mihomo"
    candidate_dirs = ["/root/catmi/mihomo-client", "/etc/mihomo-client",
                      "/opt/mihomo-client"]
    env_dirs = "PCC_MIHOMO_CLIENT_DIRS"
    service = "mihomo-client.service"
    markers = ("conf/config.yaml",)
    binaries = ("mihomo",)

    # ------------------------------------------------------------------ probe
    def probe(self) -> ClientSnapshot:
        p = Probe(self.ex, self.client_id)
        self.last_probe = p
        snap = ClientSnapshot(client_id=self.client_id)
        loc = self._locate(p)
        d = loc["dir"]
        snap.install_dir = d
        if not d:
            snap.status = STATUS_NOT_INSTALLED
            snap.installed = False
            snap.fail_field("install_dir", "候选目录与 systemd ExecStart 指向的目录都不存在")
            snap.evidence = p.evidence()
            return snap
        snap.installed = True

        unit = self._fill_service(p, snap)
        facts = p.facts(self._facts_script(d),
                        purpose=f"读取 mihomo 客户端项目事实（{d}）")

        snap.project_version = (facts.get("VERSION") or "").strip()[:80]
        if not snap.project_version:
            snap.fail_field("project_version", f"{d}/src/VERSION 与 {d}/VERSION 都不存在")
        snap.engine_version = (facts.get("ENGINE") or "").strip()[:120]
        if not snap.engine_version:
            snap.fail_field("engine_version", f"{d}/mihomo 与 PATH 中的 mihomo 都执行失败")
        snap.config_mtime = self._ts(facts.get("CONFIG_MTIME"))

        # ---- 节点：providers/*.yaml 里数出来的（config.d 在 CC 上是空的，不能数它）
        providers = [x.strip() for x in (facts.get("PROVIDERS") or "").splitlines()
                     if x.strip()]
        subs_path = f"{d}/subscriptions.json"
        read_list = [f"{d}/conf/config.yaml", subs_path] + providers[:50]
        reads = p.read_files(read_list, limit_each=262144, total_limit=1048576,
                             purpose="读取 mihomo 主配置 / provider（节点来源）/ 订阅注册表")
        by_path = {item["path"]: item for item in reads}

        cfg_text = (by_path.get(f"{d}/conf/config.yaml") or {}).get("text") or ""
        snap.config_path = f"{d}/conf/config.yaml" if cfg_text else ""
        p.config_path = snap.config_path
        if not cfg_text:
            snap.fail_field("config_path", f"{d}/conf/config.yaml 不存在或不可读")
        summary = summarize_config("mihomo-yaml", {f"{d}/conf/config.yaml": cfg_text}) \
            if cfg_text else {"listeners": [], "notes": ["主配置读取失败"]}

        nodes: list[dict] = []
        for prov in providers:
            item = by_path.get(prov) or {}
            text = item.get("text") or ""
            n = yaml_count_list_items(text, "proxies")
            name = os.path.basename(prov).rsplit(".", 1)[0]
            nodes.append({
                "name": name,
                "source": prov,
                "protocol": "provider",
                "status": "",
                "count": n,
            })
        provider_nodes = sum(int(n.get("count") or 0) for n in nodes)
        # 主配置里也可能直接写 proxies（不常见，但存在就一起数）
        inline = summary.get("proxies_count") or 0
        snap.nodes = nodes
        snap.node_count = int(provider_nodes + inline)
        snap.node_source = (f"{d}/conf/providers/*.yaml 中 proxies 条目"
                            if providers else f"{d}/conf/config.yaml 中 proxies 条目")
        if not providers and not inline:
            snap.fail_field("node_count",
                            f"{d}/conf/providers/ 下没有 provider 文件，配置里也没有 proxies")

        # ---- 订阅（原项目 subscriptions.json）
        subs_raw = (by_path.get(f"{d}/subscriptions.json") or {}).get("text") or ""
        subs: list[dict] = []
        if subs_raw:
            try:
                doc = json.loads(subs_raw)
                seq = doc.get("subscriptions") if isinstance(doc, dict) else doc
                for s in (seq or [])[:100]:
                    if not isinstance(s, dict):
                        continue
                    subs.append({
                        "name": str(s.get("name") or s.get("prefix") or ""),
                        "url_masked": mask_url(str(s.get("url") or "")),
                        "nodes": s.get("nodes"),
                        "added_at": s.get("imported_at") or s.get("added_at"),
                        "kind": s.get("kind"),
                    })
            except Exception:
                snap.subscription_result = "subscriptions.json 解析失败"
        else:
            snap.subscription_result = "subscriptions.json 不存在或为空"
        snap.subscriptions = subs
        snap.subscription_count = len(subs)
        snap.subscription_refreshed_at = self._ts(facts.get("SUBS_MTIME"))

        # ---- 入站（config 声明 + 单元进程树真实监听）
        snap.inbounds = self._inbounds(p, unit, summary.get("listeners") or [])

        # ---- 日志
        snap.log_hint = (f"journalctl -u {self.service} -n 200；或 {d}/mihomo.log")
        snap.log_lines = [x for x in (facts.get("LOG") or "").splitlines() if x.strip()][-5:]

        # ---- 局域网分发（裸进程，靠项目自己的 share-state/* 认领）
        snap.lan = self._lan(p, d, facts)

        # ---- 与服务端 mihomo 区分（CC 上两个单元同时 active）
        srv_state = (facts.get("SERVER_UNIT_STATE") or "").strip()
        srv_exec = (facts.get("SERVER_UNIT_EXEC") or "").strip()
        if srv_state and srv_state != "inactive" and srv_exec and d not in srv_exec:
            p.notes.append(
                f"同机另有 {srv_state} 的 mihomo.service（ExecStart 指向 {srv_exec}），"
                f"那是服务端内核，不属于本客户端；本客户端目录是 {d}")

        snap.notes = list(p.notes)
        sources = sum(1 for v in (snap.project_version, snap.engine_version,
                                  cfg_text) if v)
        self._set_status(snap, sources)
        snap.evidence = p.evidence()
        return snap

    # ------------------------------------------------------------------ LAN
    def _lan(self, p: Probe, d: str, facts: dict[str, str]) -> LanDistribution:
        port = self._int(facts.get("SHARE_PORT"))
        pid = self._int(facts.get("SHARE_PID"))
        token = (facts.get("SHARE_TOKEN") or "").strip()
        lan = LanDistribution(
            supported=False,
            token_masked=mask_token(token),
            token_path=f"{d}/share-state/sub-token" if token else "",
        )
        lan.paths_tried = [f"{d}/share-state/sub-port", f"{d}/share-state/sub.pid",
                           f"{d}/share-state/sub-token"]
        if not port and not pid:
            lan.notes = (f"未检测到 lan_server.py 分发状态（{d}/share-state/sub-port|sub.pid 都为空），"
                         f"Mihomo 的局域网分发由 client.sh 菜单手动拉起，没拉起就没有")
            return lan

        lan.supported = True
        lan.service = "(无 systemd，裸进程)"
        lan.port = port
        lan.pid = pid
        lan.refreshed_at = self._ts(facts.get("SHARE_MTIME"))
        lan.config_path = f"{d}/src/share/lan_server.py"
        lan.log_hint = (f"该实例没有 journald；看 /proc/{pid}/fd 或 lan_dispatch.sh 的输出"
                        if pid else "该实例没有 journald")
        alive = (facts.get("SHARE_ALIVE") or "").strip() == "1"
        if not alive:
            lan.status = "inactive"
            lan.notes = (f"share-state/sub.pid={pid} 的进程已不存在，"
                         f"分发面只剩状态文件（裸进程没有 systemd 自动拉起）")
        else:
            lan.status = "active"
            net = p.net()
            row = next((r for r in net["listeners"] if pid in (r.get("pids") or [])), {})
            if row:
                lan.bind = row.get("bind") or ""
                lan.port = row.get("port") or lan.port
            else:
                lan.notes = f"进程 pid={pid} 活着但 ss 里没有它的监听项（端口可能没绑成功）"
            if facts.get("SHARE_MODE"):
                lan.notes = ((lan.notes + "；") if lan.notes else "") + \
                    f"分发模式 {facts['SHARE_MODE']}"
        if lan.port:
            lan.path = "/sub/{token}"
            lan.token = token            # 原始 token：仅 LAN 接口按需返回
            lan.url_masked = f"http://<LAN-IP>:{lan.port}/sub/{lan.token_masked or '<token>'}"
        if not lan.notes:
            lan.notes = ("由原项目 src/share/lan_server.py 提供，无 systemd 托管；"
                         "主机重启后需要重新拉起")
        return lan

    # ------------------------------------------------------------------ 脚本
    @staticmethod
    def _facts_script(d: str) -> str:
        q = shlex.quote
        parts = [
            'printf "@@HOSTNAME@@%s\\n" "$(hostname 2>/dev/null)"',
            f'printf "@@DIR@@%s\\n" {q(d)}',
            f'if [ -f {q(d)}/src/VERSION ]; then '
            f'printf "@@VERSION@@%s\\n" "$(head -n 1 {q(d)}/src/VERSION 2>/dev/null)"; '
            f'elif [ -f {q(d)}/VERSION ]; then '
            f'printf "@@VERSION@@%s\\n" "$(head -n 1 {q(d)}/VERSION 2>/dev/null)"; fi',
            'for b in ' + q(d) + '/mihomo /usr/local/bin/mihomo /usr/bin/mihomo; do '
            'if [ -x "$b" ]; then printf "@@ENGINE@@%s\\n" "$("$b" -v 2>/dev/null | head -n 1)"; '
            'printf "@@ENGINE_BIN@@%s\\n" "$b"; break; fi; done',
            f'printf "@@CONFIG_MTIME@@%s\\n" "$(stat -c %Y {q(d)}/conf/config.yaml 2>/dev/null)"',
            f'printf "@@SUBS_MTIME@@%s\\n" "$(stat -c %Y {q(d)}/subscriptions.json 2>/dev/null)"',
            f'printf "@@PROVIDERS@@\\n"; ls -1 {q(d)}/conf/providers/*.yaml 2>/dev/null '
            f'| head -n 100',
            f'printf "@@SHARE_PORT@@%s\\n" "$(head -n 1 {q(d)}/share-state/sub-port 2>/dev/null)"',
            f'printf "@@SHARE_PID@@%s\\n" "$(head -n 1 {q(d)}/share-state/sub.pid 2>/dev/null)"',
            f'printf "@@SHARE_TOKEN@@%s\\n" "$(cat {q(d)}/share-state/sub-token 2>/dev/null)"',
            f'printf "@@SHARE_MODE@@%s\\n" "$(head -n 1 {q(d)}/share-state/proxy-mode 2>/dev/null)"',
            f'printf "@@SHARE_MTIME@@%s\\n" "$(stat -c %Y {q(d)}/share-state/sub-token 2>/dev/null)"',
            f'p=$(head -n 1 {q(d)}/share-state/sub.pid 2>/dev/null); '
            f'if [ -n "$p" ] && [ -d "/proc/$p" ]; then printf "@@SHARE_ALIVE@@1\\n"; '
            f'else printf "@@SHARE_ALIVE@@0\\n"; fi',
            'printf "@@SERVER_UNIT_STATE@@%s\\n" "$(systemctl is-active mihomo.service 2>/dev/null)"',
            '''printf "@@SERVER_UNIT_EXEC@@%s\\n" "$(systemctl show mihomo.service -p ExecStart --value 2>/dev/null | grep -o '/[^ ;"]*' | head -n 1)"''',
            f'printf "@@LOG@@\\n"; tail -n 5 {q(d)}/mihomo.log 2>/dev/null',
        ]
        return "; ".join(parts) + "; exit 0"

    # ------------------------------------------------------------------ 配置预览
    def config_preview(self, max_bytes: int = 65536) -> dict:
        p = Probe(self.ex, self.client_id)
        loc = self._locate(p)
        d = loc["dir"]
        out = {"client_id": self.client_id, "install_dir": d, "config_path": "",
               "kind": "mihomo-yaml", "files": [], "text": "", "summary": {},
               "notes": [], "evidence": {}}
        if not d:
            out["notes"].append("安装目录不存在，无法读取配置")
            out["evidence"] = p.evidence()
            return out
        facts = p.facts(
            f'printf "@@PROVIDERS@@\\n"; ls -1 {shlex.quote(d)}/conf/providers/*.yaml '
            f'2>/dev/null | head -n 50', purpose="列出 mihomo provider 文件")
        providers = [x.strip() for x in (facts.get("PROVIDERS") or "").splitlines()
                     if x.strip()]
        paths = [f"{d}/conf/config.yaml"] + providers
        reads = p.read_files(paths, limit_each=max_bytes, total_limit=max_bytes * 2,
                             purpose="读取 mihomo 配置（脱敏前的原文）")
        out["config_path"] = f"{d}/conf/config.yaml"
        out["files"] = [{"path": r["path"], "size": r["size"],
                         "readable": r["exists"], "truncated": r["truncated"]}
                        for r in reads]
        out["text"] = join_texts(reads, max_bytes)
        out["summary"] = summarize_config("mihomo-yaml",
                                          {r["path"]: r["text"] for r in reads})
        out["evidence"] = p.evidence()
        return out


# =========================================================================== Sing-box
class SingBoxClientAdapter(_Base):
    client_id = "sing-box"
    candidate_dirs = ["/opt/sb-client", "/root/catmi/sb-client", "/etc/sing-box-client"]
    env_dirs = "PCC_SINGBOX_CLIENT_DIRS"
    service = "sb-client.service"
    LAN_SERVICE = "sb-client-sub.service"
    markers = ("conf", "core")
    binaries = ("sing-box",)

    def probe(self) -> ClientSnapshot:
        p = Probe(self.ex, self.client_id)
        self.last_probe = p
        snap = ClientSnapshot(client_id=self.client_id)
        loc = self._locate(p)
        d = loc["dir"]
        snap.install_dir = d
        if not d:
            snap.status = STATUS_NOT_INSTALLED
            snap.installed = False
            snap.fail_field("install_dir", "候选目录与 systemd ExecStart 指向的目录都不存在")
            snap.evidence = p.evidence()
            return snap
        snap.installed = True

        unit = self._fill_service(p, snap)
        facts = p.facts(self._facts_script(d),
                        purpose=f"读取 sing-box 客户端项目事实（{d}）")

        snap.project_version = (facts.get("VERSION") or "").strip()[:80]
        if not snap.project_version:
            snap.fail_field("project_version",
                            f"{d} 下没有 VERSION/manifest 文件（原项目未写项目版本）")
        snap.engine_version = (facts.get("ENGINE") or "").strip()[:120]
        if not snap.engine_version:
            snap.fail_field("engine_version", f"{d}/core/sing-box 与 PATH 中的 sing-box 都执行失败")

        conf_files = [x.strip() for x in (facts.get("CONF_FILES") or "").splitlines()
                      if x.strip()]
        node_files = [x.strip() for x in (facts.get("NODES") or "").splitlines()
                      if x.strip().endswith(".json")]
        subs_path = f"{d}/subscriptions.json"
        reads = p.read_files(conf_files + [subs_path], limit_each=262144,
                             total_limit=1048576,
                             purpose="读取 sing-box 配置片段与订阅注册表")
        by_path = {item["path"]: item for item in reads}
        conf_texts = {path: (by_path.get(path) or {}).get("text") or ""
                      for path in conf_files}
        summary = summarize_config("singbox-json", conf_texts)

        cfg_ok = any(conf_texts.values())
        snap.config_path = f"{d}/conf" if cfg_ok else ""
        p.config_path = snap.config_path
        if not cfg_ok:
            snap.fail_field("config_path", f"{d}/conf/*.json 都不存在或不可读")
        # 配置刷新时间：所有片段里最新的 mtime
        mtimes = []
        for line in (facts.get("CONF_STAT") or "").splitlines():
            parts = line.split()
            if parts and parts[0].isdigit():
                mtimes.append(float(parts[0]))
        snap.config_mtime = max(mtimes) if mtimes else None
        snap.node_source = f"{d}/nodes/*.json（每个节点一个文件，.meta/.txt 是伴随文件）"

        # ---- 节点：nodes/*.json（CC 上是 48 个，之前的实现把 144 个文件都数进去了）
        nodes = []
        for name in node_files:
            full = name if name.startswith("/") else f"{d}/nodes/{name}"
            base = os.path.basename(full)
            base = base[len("node-"):] if base.startswith("node-") else base
            nodes.append({"name": base.rsplit(".", 1)[0], "source": full,
                          "protocol": "", "status": ""})
        snap.nodes = nodes
        snap.node_count = len(nodes)
        if not nodes:
            snap.fail_field("node_count", f"{d}/nodes/*.json 为空")

        # ---- 订阅（原项目 key 是 "subs"，不是 "subscriptions"）
        subs_raw = (by_path.get(subs_path) or {}).get("text") or ""
        subs: list[dict] = []
        if subs_raw:
            try:
                doc = json.loads(subs_raw)
                seq = doc.get("subs") if isinstance(doc, dict) else doc
                for s in (seq or [])[:100]:
                    if not isinstance(s, dict):
                        continue
                    subs.append({
                        "name": str(s.get("name") or s.get("prefix") or ""),
                        "url_masked": mask_url(str(s.get("url") or "")),
                        "nodes": s.get("nodes"),
                        "added_at": s.get("added_at"),
                        "kind": s.get("kind"),
                    })
            except Exception:
                snap.subscription_result = "subscriptions.json 解析失败"
        else:
            snap.subscription_result = "subscriptions.json 不存在或为空"
        snap.subscriptions = subs
        snap.subscription_count = len(subs)
        snap.subscription_refreshed_at = self._ts(facts.get("SUBS_MTIME"))

        snap.inbounds = self._inbounds(p, unit, summary.get("listeners") or [])

        # ---- 日志
        snap.log_hint = (f"journalctl -u {self.service} -n 200；"
                         f"分发服务日志 {d}/share-state/sub.log")
        snap.log_lines = [x for x in (facts.get("SUBLOG") or "").splitlines()
                          if x.strip()][-5:]

        snap.lan = self._lan(p, d, facts)
        snap.notes = list(p.notes)
        sources = sum(1 for v in (snap.engine_version, cfg_ok or 0, snap.node_count) if v)
        self._set_status(snap, sources)
        snap.evidence = p.evidence()
        return snap

    # ------------------------------------------------------------------ LAN
    def _lan(self, p: Probe, d: str, facts: dict[str, str]) -> LanDistribution:
        unit = p.unit(self.LAN_SERVICE)
        lan = LanDistribution(supported=False,
                              paths_tried=[f"{d}/share-state/sub-token",
                                           f"{d}/share-state/sub.log"])
        if not unit["loaded"]:
            lan.notes = f"未检测到 {self.LAN_SERVICE}（原项目局域网分发未安装）"
            return lan
        lan.supported = True
        lan.service = self.LAN_SERVICE
        lan.status = unit["active"] or "unknown"
        lan.config_path = f"{d}/share-state/sub_server.py"
        lan.log_hint = f"journalctl -u {self.LAN_SERVICE} -n 200"
        lan.pid = unit["main_pid"] or None
        lan.refreshed_at = self._ts(facts.get("SHARE_MTIME"))

        # 端口/令牌直接来自单元自己的 ExecStart 参数（比猜端口可靠）
        port = _arg_int(unit.get("exec_start") or "", "--port")
        token_file = _arg_str(unit.get("exec_start") or "", "--token-file") \
            or f"{d}/share-state/sub-token"
        if port:
            lan.port = port
        net = p.net()
        row = next((r for r in net["listeners"]
                    if lan.pid and lan.pid in (r.get("pids") or [])), {})
        if row:
            lan.bind, lan.port = row.get("bind") or "", row.get("port") or lan.port
        elif lan.port:
            p.notes.append(f"分发端口 {lan.port} 当前没有监听（单元状态 {lan.status}）")

        token = (facts.get("SHARE_TOKEN") or "").strip()
        if token:
            lan.token_masked = mask_token(token)
            lan.token = token
            lan.token_path = token_file
        else:
            lan.notes = f"{token_file} 不存在或为空，无法给出局域网订阅链接"
        if lan.port:
            tok = lan.token_masked or "<token>"
            lan.path = "/sub/{token}"
            lan.url_masked = f"http://<LAN-IP>:{lan.port}/sub/{tok}"
            lan.notes = ((lan.notes + "；") if lan.notes else "") + \
                f"手机/Windows 的 TUN 订阅用 /sub/<token>/tun"
        if not lan.notes:
            lan.notes = "由原项目 share-state/sub_server.py 提供；响应按请求实时合并 conf/，无需手动刷新"
        return lan

    @staticmethod
    def _facts_script(d: str) -> str:
        q = shlex.quote
        parts = [
            'printf "@@HOSTNAME@@%s\\n" "$(hostname 2>/dev/null)"',
            f'printf "@@DIR@@%s\\n" {q(d)}',
            f'printf "@@VERSION@@%s\\n" "$(head -n 1 {q(d)}/VERSION 2>/dev/null)"',
            'for b in ' + q(d) + '/core/sing-box /usr/local/bin/sing-box /usr/bin/sing-box; do '
            'if [ -x "$b" ]; then '
            'printf "@@ENGINE@@%s\\n" "$("$b" version 2>/dev/null | head -n 1)"; '
            'printf "@@ENGINE_BIN@@%s\\n" "$b"; break; fi; done',
            f'printf "@@CONF_FILES@@\\n"; ls -1 {q(d)}/conf/*.json 2>/dev/null | head -n 50',
            f'printf "@@CONF_STAT@@\\n"; stat -c "%Y %s %n" {q(d)}/conf/*.json 2>/dev/null '
            f'| head -n 50',
            f'printf "@@NODES@@\\n"; ls -1 {q(d)}/nodes 2>/dev/null | head -n 600',
            f'printf "@@SUBS_MTIME@@%s\\n" "$(stat -c %Y {q(d)}/subscriptions.json 2>/dev/null)"',
            f'printf "@@SHARE_TOKEN@@%s\\n" "$(cat {q(d)}/share-state/sub-token 2>/dev/null)"',
            f'printf "@@SHARE_MTIME@@%s\\n" "$(stat -c %Y {q(d)}/share-state/sub-token 2>/dev/null)"',
            f'printf "@@SUBLOG@@\\n"; tail -n 5 {q(d)}/share-state/sub.log 2>/dev/null',
        ]
        return "; ".join(parts) + "; exit 0"

    def config_preview(self, max_bytes: int = 65536) -> dict:
        p = Probe(self.ex, self.client_id)
        loc = self._locate(p)
        d = loc["dir"]
        out = {"client_id": self.client_id, "install_dir": d, "config_path": "",
               "kind": "singbox-json", "files": [], "text": "", "summary": {},
               "notes": [], "evidence": {}}
        if not d:
            out["notes"].append("安装目录不存在，无法读取配置")
            out["evidence"] = p.evidence()
            return out
        facts = p.facts(f'printf "@@CONF_FILES@@\\n"; ls -1 {shlex.quote(d)}/conf/*.json '
                        f'2>/dev/null | head -n 50', purpose="列出 sing-box 配置片段")
        conf_files = [x.strip() for x in (facts.get("CONF_FILES") or "").splitlines()
                      if x.strip()]
        reads = p.read_files(conf_files, limit_each=max_bytes,
                             total_limit=max_bytes * 2,
                             purpose="读取 sing-box 配置片段（脱敏前的原文）")
        out["config_path"] = f"{d}/conf"
        out["files"] = [{"path": r["path"], "size": r["size"],
                         "readable": r["exists"], "truncated": r["truncated"]}
                        for r in reads]
        out["text"] = join_texts(reads, max_bytes)
        out["summary"] = summarize_config("singbox-json",
                                          {r["path"]: r["text"] for r in reads})
        out["notes"] = _explain_singbox_counts(reads)
        out["evidence"] = p.evidence()
        return out


# =========================================================================== Hysteria2
class Hysteria2ClientAdapter(_Base):
    client_id = "hysteria2"
    candidate_dirs = ["/root/catmi/hy2_client", "/etc/hysteria-client", "/root/hy2"]
    env_dirs = "PCC_HYSTERIA2_CLIENT_DIRS"
    service = "hysteria-client.service"
    markers = ("current.yaml",)
    binaries = ("hysteria", "hysteria2")

    def probe(self) -> ClientSnapshot:
        p = Probe(self.ex, self.client_id)
        self.last_probe = p
        snap = ClientSnapshot(client_id=self.client_id)
        unit = self._fill_service(p, snap)          # 单元先读：里面写着二进制与配置路径
        loc = self._locate(p)
        d = loc["dir"]
        snap.install_dir = d
        if not d:
            snap.status = STATUS_NOT_INSTALLED
            snap.installed = False
            snap.fail_field("install_dir", "候选目录与 systemd ExecStart 指向的目录都不存在")
            snap.evidence = p.evidence()
            return snap
        snap.installed = True

        # 单元里 ExecStart 的 -c 参数就是真正在用的配置文件
        bin_path, cfg_from_unit = _hysteria_exec(unit)
        cfg_path = cfg_from_unit or f"{d}/current.yaml"
        facts = p.facts(self._facts_script(d, cfg_path),
                        purpose=f"读取 hysteria2 客户端项目事实（{d}）")

        snap.project_version = (facts.get("VERSION") or "").strip()[:80]
        if not snap.project_version:
            snap.fail_field("project_version", f"{d} 下没有 VERSION 文件（原项目未写项目版本）")

        # hysteria 的 version 输出先打 ASCII banner，必须整段 grep
        engine_bin = bin_path or (facts.get("BINARY") or "").strip()
        if engine_bin:
            snap.engine_version = _hysteria_version(p, engine_bin)
        if not snap.engine_version:
            snap.fail_field("engine_version",
                            f"读不到 hysteria 内核版本（二进制={engine_bin or '未找到'}）")

        node_files = [x.strip() for x in (facts.get("NODES") or "").splitlines()
                      if x.strip()]
        reads = p.read_files([cfg_path] + node_files[:100], limit_each=65536,
                             total_limit=262144,
                             purpose="读取 hysteria2 当前配置与节点文件")
        by_path = {item["path"]: item for item in reads}
        cfg_text = (by_path.get(cfg_path) or {}).get("text") or ""
        snap.config_path = cfg_path if cfg_text else ""
        p.config_path = snap.config_path
        if not cfg_text:
            snap.fail_field("config_path", f"{cfg_path} 不存在或不可读")
        snap.config_mtime = self._ts(facts.get("CURRENT_MTIME"))
        summary = summarize_config("hysteria-yaml", {cfg_path: cfg_text}) \
            if cfg_text else {"listeners": [], "notes": ["配置读取失败"]}

        nodes = []
        for path in node_files:
            text = (by_path.get(path) or {}).get("text") or ""
            name = os.path.basename(path).rsplit(".", 1)[0]
            status = "active" if (cfg_text and text and text.strip() == cfg_text.strip()) else ""
            nodes.append({"name": name, "source": path, "protocol": "hysteria2",
                          "status": status})
        snap.nodes = nodes
        snap.node_count = len(nodes)
        snap.node_source = f"{d}/nodes/*.yaml"
        if not nodes:
            snap.fail_field("node_count", f"{d}/nodes/*.yaml 为空")
        snap.subscription_result = ("原项目 Hysteria2 客户端没有 URL 订阅能力"
                                    "（只有 URI 导入 + nodes/*.yaml）")
        snap.subscription_count = 0

        # 入站：这套客户端把 socks5/http 绑在 LAN IP 上；服务不在跑就只能是声明值
        snap.inbounds = self._inbounds(p, unit, summary.get("listeners") or [])
        snap.log_hint = f"journalctl -u {self.service} -n 200（该单元日志进 journald）"

        # 局域网：确认没有「配置分发」能力，但入站确实绑在 LAN 上，必须写清楚
        declared_lan = [ib for ib in (summary.get("listeners") or [])
                        if str(ib.get("bind") or "") not in ("", "127.0.0.1", "::1")]
        lan = LanDistribution(supported=False)
        if declared_lan:
            ports = ", ".join(f"{ib.get('bind')}:{ib.get('port')}" for ib in declared_lan)
            lan.notes = (f"原项目没有局域网配置分发（不虚构）；"
                         f"但配置把入站绑在 LAN 上（{ports}），服务在跑时局域网可直接用这两个端口")
        else:
            lan.notes = "原项目 Hysteria2 客户端没有局域网分发功能（已审计确认，不虚构）"
        snap.lan = lan

        snap.notes = list(p.notes)
        sources = sum(1 for v in (snap.engine_version, cfg_text, snap.node_count) if v)
        self._set_status(snap, sources)
        snap.evidence = p.evidence()
        return snap

    @staticmethod
    def _facts_script(d: str, cfg_path: str) -> str:
        q = shlex.quote
        parts = [
            'printf "@@HOSTNAME@@%s\\n" "$(hostname 2>/dev/null)"',
            f'printf "@@DIR@@%s\\n" {q(d)}',
            f'printf "@@VERSION@@%s\\n" "$(head -n 1 {q(d)}/VERSION 2>/dev/null)"',
            f'printf "@@CURRENT_MTIME@@%s\\n" "$(stat -c %Y {q(cfg_path)} 2>/dev/null)"',
            f'printf "@@NODES@@\\n"; ls -1 {q(d)}/nodes/*.yaml 2>/dev/null | head -n 200',
            'printf "@@BINARY@@%s\\n" "$(command -v hysteria 2>/dev/null '
            '|| command -v hysteria2 2>/dev/null)"',
        ]
        return "; ".join(parts) + "; exit 0"

    def config_preview(self, max_bytes: int = 65536) -> dict:
        p = Probe(self.ex, self.client_id)
        unit = p.unit(self.service) if self.service else {}
        _bin, cfg_from_unit = _hysteria_exec(unit or {})
        loc = self._locate(p)
        d = loc["dir"]
        out = {"client_id": self.client_id, "install_dir": d, "config_path": "",
               "kind": "hysteria-yaml", "files": [], "text": "", "summary": {},
               "notes": [], "evidence": {}}
        cfg_path = cfg_from_unit or (f"{d}/current.yaml" if d else "")
        if not cfg_path:
            out["notes"].append("找不到 current.yaml（安装目录与单元 ExecStart 都没有）")
            out["evidence"] = p.evidence()
            return out
        reads = p.read_files([cfg_path], limit_each=max_bytes,
                             total_limit=max_bytes,
                             purpose="读取 hysteria2 当前配置（脱敏前的原文）")
        out["config_path"] = cfg_path
        out["files"] = [{"path": r["path"], "size": r["size"],
                         "readable": r["exists"], "truncated": r["truncated"]}
                        for r in reads]
        out["text"] = join_texts(reads, max_bytes)
        out["summary"] = summarize_config("hysteria-yaml",
                                          {r["path"]: r["text"] for r in reads})
        out["evidence"] = p.evidence()
        return out


# --------------------------------------------------------------------------- 工具
def _explain_singbox_counts(reads: list[dict]) -> list[str]:
    """当「配置里的节点类出站」多于 nodes/*.json 时，把差集说清楚（不猜原因）。

    CC 实测：90-outbounds.json 有 56 个出站（48 节点 + 3 个 <prefix>-shadowtls01-TLS-out
    内层出站 + 5 个分组），而 nodes/ 只有 48 个 .json —— 差异是派生内层出站，不是丢节点。
    """
    tags: set[str] = set()
    for item in reads:
        try:
            doc = json.loads(item.get("text") or "")
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        for ob in doc.get("outbounds") or []:
            if isinstance(ob, dict) and ob.get("type") not in ("selector", "urltest"):
                tags.add(str(ob.get("tag") or ""))
    notes: list[str] = []
    if tags:
        notes.append(f"配置里共有 {len(tags)} 个节点类出站（含派生内层出站），"
                     f"nodes/ 目录的文件数是节点数")
    return notes


def _arg_int(exec_start: str, flag: str) -> int | None:
    m = re.search(re.escape(flag) + r"[ =](\d{1,5})", exec_start or "")
    return int(m.group(1)) if m else None


def _arg_str(exec_start: str, flag: str) -> str:
    """从 ExecStart 里取一个参数值（可能是 ``--token-file /a/b`` 或 ``--token-file=/a/b``）。"""
    text = exec_start or ""
    m = re.search(re.escape(flag) + r"[= ]([^\s;\"]+)", text)
    if m:
        return m.group(1)
    # 结构化输出里可能只剩 argv 列表，按位置取
    return ""


def _hysteria_exec(unit: dict) -> tuple[str, str]:
    """从 hysteria-client.service 的 ExecStart 解出 (内核二进制, -c 配置路径)。"""
    paths = unit.get("exec_paths") or []
    binary = ""
    cfg = ""
    for p in paths:
        if p.endswith(".yaml") or p.endswith(".yml") or p.endswith(".json"):
            if not cfg:
                cfg = p
        elif not binary and ("hysteria" in os.path.basename(p)
                             or p in ("/usr/local/bin/hysteria",)):
            binary = p
    if not binary:
        for p in paths:
            if "hysteria" in p:
                binary = p
                break
    # 兜底：ExecStart 文本里第一个绝对路径通常是二进制
    if not binary and paths:
        binary = paths[0]
    return binary, cfg


def _hysteria_version(p: Probe, binary: str) -> str:
    try:
        r = p.run([binary, "version"], purpose=f"读取 hysteria 内核版本 {binary}")
    except Exception:
        return ""
    text = (getattr(r, "stdout", "") or "") + (getattr(r, "stderr", "") or "")
    m = re.search(r"[Vv]ersion[:\s]+(v?[0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z.\-]*)", text)
    if m:
        return m.group(1)[:40]
    m = re.search(r"\b(v[0-9]+\.[0-9]+\.[0-9]+)\b", text)
    return m.group(1)[:40] if m else ""
