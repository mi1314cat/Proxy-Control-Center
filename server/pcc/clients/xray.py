"""Xray 客户端 Adapter（按 CC 真实布局重写）。

事实来源全部是原项目自己的产物（只读，不解析不生成配置）：
  * `<dir>/VERSION`                         项目版本
  * `<dir>/bin/xray version`                内核版本（再退 /usr/local/bin/xray 等）
  * `<dir>/nodes/*.json`                    已导入节点（**不含** nodes/current 符号链接）
  * `<dir>/nodes/current` → 当前节点         （单出站模式的真实指针）
  * `<dir>/runtime/multi.actual`            单/多出站模式
  * `<dir>/runtime/xray-client.json`        正在运行的配置（监听/出站/规则来源）
  * `<dir>/runtime/subs.json`               订阅注册表（lib/subs.py 定义的真实路径）
  * `<dir>/runtime/share/*.json`            局域网分发令牌（文件名即 token，内容只取次数元数据）
  * `<dir>/config/panel.port.tmp`           xbd 面板端口（不与会话分发面混淆）
  * systemd `xray-client.service`           真正在跑的单元（旧名 xray-browser-dialer.service 只做兼容）
  * systemd `xbd-share.service` + `lib/share_server.py`   局域网分发
  * `ss -lntup` + 单元进程树                 本地入站（按 pid 归属，不按进程名猜）
"""
from __future__ import annotations

import json
import os
import shlex

from .base import (STATUS_NOT_INSTALLED, STATUS_OK, STATUS_UNVERIFIED,
                   ClientSnapshot, LanDistribution)
from .probe import (Probe, dirs_from_env, join_texts, listeners_of, mask_token,
                    merge_listeners, unit_pids)
from .redact import summarize_config

CANDIDATE_DIRS = [
    "/opt/xray-browser-dialer",
    "/root/catmi/xray-client",
    "/etc/xray-client",
    "/usr/local/xray-client",
]
ENV_DIRS = "PCC_XRAY_CLIENT_DIRS"
UNIT = "xray-client.service"
ALT_UNITS = ("xray-browser-dialer.service",)
LAN_UNIT = "xbd-share.service"
BINARIES = ("xray",)


class XrayClientAdapter:
    client_id = "xray"

    def __init__(self, executor, install_dir: str = "",
                 candidate_dirs: list[str] | None = None):
        self.ex = executor
        self.install_dir = install_dir
        self.candidate_dirs = list(candidate_dirs or dirs_from_env(ENV_DIRS, CANDIDATE_DIRS))
        self.last_probe: Probe | None = None

    # ------------------------------------------------------------------ probe
    def probe(self) -> ClientSnapshot:
        p = Probe(self.ex, self.client_id)
        self.last_probe = p
        snap = ClientSnapshot(client_id=self.client_id)

        if self.install_dir:
            loc = {"dir": self.install_dir, "how": "explicit",
                   "tried": [self.install_dir], "binary": ""}
            p.tried_paths.extend(loc["tried"])
        else:
            loc = p.resolve_install(
                self.candidate_dirs, unit=UNIT, markers=("VERSION", "nodes"),
                binaries=BINARIES,
                purpose="xray 客户端安装目录定位（候选目录 → 单元 ExecStart → PATH）")
            p.tried_paths.extend(loc["tried"])
        d = loc["dir"]
        snap.install_dir = d

        if not d:
            if loc.get("binary"):
                snap.installed = True
                snap.status = STATUS_UNVERIFIED
                snap.engine_version = self._bin_version(p, loc["binary"])
                snap.fail_field("install_dir",
                                f"未找到安装目录（PATH 中只有 {loc['binary']}），配置/节点无法读取")
            else:
                snap.status = STATUS_NOT_INSTALLED
                snap.installed = False
                snap.fail_field("install_dir", "候选目录与 systemd ExecStart 指向的目录都不存在")
            p.notes.append(f"安装目录定位方式：{loc['how'] or '失败'}，尝试过 {len(loc['tried'])} 个路径")
            snap.evidence = p.evidence()
            return snap

        snap.installed = True
        p.notes.append(f"安装目录定位方式：{loc['how']}")

        # ---- 单元（真正在跑的那个）
        unit = p.unit(UNIT)
        if not unit["loaded"]:
            for alt in ALT_UNITS:
                u = p.unit(alt)
                if u["loaded"]:
                    unit = u
                    p.notes.append(f"{UNIT} 不存在，回退到旧单元 {alt}")
                    break
        snap.service_name = unit["name"] if unit["loaded"] else ""
        snap.service_status = (unit["active"] or "unknown") if unit["loaded"] else "n/a"
        snap.service_sub_state = unit["sub"] if unit["loaded"] else ""
        snap.service_pid = unit["main_pid"] or None
        if not unit["loaded"]:
            snap.fail_field("service", f"{UNIT} 不存在（FragmentPath 为空）")

        # ---- 原项目自己的文件
        facts = p.facts(self._facts_script(d),
                        purpose=f"读取 xray 客户端项目事实（{d}）")
        snap.project_version = (facts.get("VERSION") or "").strip()[:80]
        if not snap.project_version:
            snap.fail_field("project_version", f"{d}/VERSION 不存在或为空")
        snap.config_mtime = _to_ts(facts.get("CONFIG_MTIME"))
        snap.engine_version = (facts.get("ENGINE") or "").strip()[:120]
        if not snap.engine_version:
            snap.fail_field("engine_version", f"{d}/bin/xray 及 PATH 中的 xray 都执行失败")

        node_paths = [x.strip() for x in (facts.get("NODES") or "").splitlines() if x.strip()]
        current = os.path.basename((facts.get("NODECURRENT") or "").strip())
        multi = (facts.get("MULTI") or "").strip()
        p.notes.append(f"出站模式：{multi or '未知（runtime/multi.actual 缺失）'}")

        cfg_path = f"{d}/runtime/xray-client.json"
        subs_path = f"{d}/runtime/subs.json"
        share_files = [x.strip() for x in (facts.get("SHARE") or "").splitlines() if x.strip()]
        share_json = [f for f in share_files if f.endswith(".json")]

        # ---- 一次把所有配置/节点/订阅读回来（1 次 SSH）
        read_list = [cfg_path, subs_path]
        read_list += node_paths[:60]
        if share_json:
            read_list.append(f"{d}/runtime/share/{share_json[0]}")
        reads = p.read_files(read_list, limit_each=8192, total_limit=524288,
                             purpose="读取 xray 运行配置 / 节点 / 订阅 / 分发元数据")
        by_path = {item["path"]: item for item in reads}

        # ---- 配置摘要（监听/出站/规则）
        cfg_text = (by_path.get(cfg_path) or {}).get("text") or ""
        # 只有真的读到了才填 config_path；读不到就留空并记 field_error，不能拿目录名充数
        snap.config_path = cfg_path if cfg_text else ""
        p.config_path = snap.config_path
        summary = summarize_config("xray-json", {cfg_path: cfg_text}) if cfg_text else {
            "listeners": [], "notes": ["运行配置读取失败"]}
        if not cfg_text:
            snap.fail_field("config_path", f"{cfg_path} 不存在或不可读")
        snap.node_source = f"{d}/nodes/*.json"

        # ---- 入站：配置声明 + 真实监听（按单元进程树认领）
        net = p.net()
        pids = unit_pids(unit["main_pid"] or 0, net["ppid"])
        live = listeners_of(net["listeners"], pids)
        snap.inbounds = merge_listeners(summary.get("listeners") or [], live)
        if not unit["main_pid"]:
            p.notes.append("单元没有主进程（未运行），入站只能取自配置文件声明值")

        # ---- 节点
        nodes = []
        for path in node_paths:
            item = by_path.get(path) or {}
            name = os.path.basename(path).rsplit(".", 1)[0]
            proto = ""
            try:
                doc = json.loads(item.get("text") or "")
                if isinstance(doc, dict):
                    name = str(doc.get("name") or name)
                    proto = str(doc.get("protocol") or "")
            except Exception:
                snap.fail_field("nodes", f"{path} 不是合法 JSON，节点名退化为文件名")
            status = "active" if (current and os.path.basename(path) == current) else ""
            nodes.append({"name": name, "source": path, "protocol": proto,
                          "status": status})
        snap.nodes = nodes
        snap.node_count = len(node_paths)
        if current and not any(n["status"] == "active" for n in nodes):
            snap.fail_field("active_node", f"nodes/current → {current} 不在节点列表里")

        # ---- 订阅（lib/subs.py 的真实路径 runtime/subs.json）
        subs_item = by_path.get(subs_path) or {}
        subs = []
        if subs_item.get("exists"):
            try:
                doc = json.loads(subs_item.get("text") or "")
                seq = doc.get("subs") if isinstance(doc, dict) else doc
                for s in (seq or [])[:100]:
                    if not isinstance(s, dict):
                        continue
                    subs.append({
                        "name": str(s.get("name") or s.get("id") or ""),
                        "url_masked": _mask_url(str(s.get("url") or "")),
                        "nodes": s.get("nodes"),
                        "added_at": s.get("added_at"),
                    })
            except Exception:
                snap.subscription_result = "runtime/subs.json 解析失败"
        else:
            snap.subscription_result = "runtime/subs.json 不存在：该项目没有导入过订阅"
        snap.subscriptions = subs
        snap.subscription_count = len(subs)

        # ---- 日志
        snap.log_hint = f"journalctl -u {snap.service_name or UNIT} -n 200；" \
                        f"或 {d}/logs/error-normal.log"
        snap.log_lines = [x for x in (facts.get("ERRLOG") or "").splitlines() if x.strip()][-5:]

        # ---- 局域网分发
        snap.lan = self._lan(p, d, share_files, by_path)
        snap.lan.refreshed_at = snap.config_mtime

        # ---- 面板端口（不属分发面，但同项目会占一个 LAN 端口，必须提示清楚）
        panel = (facts.get("PANEL_PORT") or "").strip()
        if panel:
            port = _port_of(panel)
            if port:
                live_hit = [row for row in net["listeners"] if row.get("port") == port]
                who = ",".join(live_hit[0].get("processes") or []) if live_hit else ""
                p.notes.append(
                    f"xbd 面板端口 {port}（{'在听，进程 ' + who if live_hit else '未在听'}），"
                    f"那是 Web 面板，不是局域网配置分发面")

        snap.status = STATUS_OK
        snap.notes = list(p.notes)
        snap.evidence = p.evidence()
        return snap

    # ------------------------------------------------------------------ 局域网分发
    def _lan(self, p: Probe, d: str, share_files: list[str], by_path: dict) -> LanDistribution:
        lan = LanDistribution(supported=False)
        base_tried = [f"{d}/runtime/share", f"{d}/runtime/share-token", f"{d}/share-token"]
        lan.paths_tried = base_tried
        unit = p.unit(LAN_UNIT)
        if not unit["loaded"]:
            lan.notes = f"未检测到 {LAN_UNIT}（原项目的局域网分发没有安装）"
            return lan

        lan.supported = True
        lan.service = LAN_UNIT
        lan.status = unit["active"] or "unknown"
        lan.config_path = f"{d}/lib/share_server.py"
        lan.log_hint = f"journalctl -u {LAN_UNIT} -n 200"
        lan.pid = unit["main_pid"] or None

        # 端口：只认该单元主进程的监听项（不能按 python3 猜，机器上有 5 个 python3 分发面）
        net = p.net()
        row = {}
        for cand in net["listeners"]:
            if lan.pid and lan.pid in (cand.get("pids") or []):
                row = cand
                break
        if row:
            lan.bind, lan.port = row.get("bind") or "", row.get("port")
        else:
            # 退一步：读分发进程自己的环境变量（原项目就是这么传端口的）
            env_facts = p.facts(self._proc_env_script(lan.pid, d),
                                purpose=f"读取分发进程 {lan.pid} 的端口/token 环境变量")
            host = (env_facts.get("SHARE_HOST") or "").strip()
            port = _port_of(env_facts.get("SHARE_PORT") or "")
            if port:
                lan.bind, lan.port = host or lan.bind, port
            else:
                lan.notes = (f"{LAN_UNIT} 在跑但读不到监听端口"
                             f"（ss 里没有 pid={lan.pid} 的条目，/proc 环境变量也取不到）")

        # token：原项目把令牌存在 runtime/share/<token>.json（文件名即 token）
        tok_json = [f for f in share_files if f.endswith(".json")]
        if tok_json:
            token = tok_json[0].rsplit(".", 1)[0]
            lan.token_masked = mask_token(token)
            lan.token_path = f"{d}/runtime/share/{tok_json[0]}"
            meta_item = by_path.get(lan.token_path) or {}
            try:
                meta = json.loads(meta_item.get("text") or "")
                if isinstance(meta, dict):
                    used = meta.get("used_count", meta.get("uses"))
                    maxu = meta.get("max_uses")
                    bits = []
                    if used is not None and maxu is not None:
                        bits.append(f"已用 {used}/{maxu}")
                    elif used is not None:
                        bits.append(f"已用 {used} 次")
                    if meta.get("last_used_at"):
                        bits.append(f"最近使用 {meta['last_used_at']}")
                    if meta.get("expires_at"):
                        bits.append(f"到期 {meta['expires_at']}")
                    if bits:
                        lan.last_request = "；".join(str(b) for b in bits)
            except Exception:
                p.notes.append("分发令牌元数据不是合法 JSON，只给出脱敏后的令牌指纹")
            if len(tok_json) > 1:
                lan.notes = f"共 {len(tok_json)} 个分发令牌，这里只展示第一个"
        else:
            lan.notes = ("没有已生成的分发令牌：runtime/share 不存在或为空。"
                         "原项目只有用户主动 `xbd share new` 时才建目录并写令牌")

        # 运行态自检：进程 cwd 是否已被删除（换过目录/重装过项目会这样）
        if lan.pid:
            cwd = (p.facts(f'printf "@@CWD@@%s\\n" "$(readlink /proc/{int(lan.pid)}/cwd 2>/dev/null)"',
                           purpose=f"读取分发进程 {lan.pid} 的 cwd").get("CWD") or "").strip()
            if cwd.endswith(" (deleted)"):
                extra = (f"分发进程 pid={lan.pid} 的 cwd 已被删除（{cwd}）：进程还活着、端口还在听，"
                         f"但它用的状态目录（runtime/share）已经不存在，"
                         f"`/share/<token>` 会 404。重启该单元才会恢复（本工具不替你重启）")
                lan.notes = f"{lan.notes}；{extra}" if lan.notes else extra

        if lan.bind and lan.port:
            host = lan.bind if lan.bind not in ("0.0.0.0", "*", "::") else "<LAN-IP>"
            lan.url = (f"http://{host}:{lan.port}/share/{lan.token_masked}"
                       if lan.token_masked else f"http://{host}:{lan.port}/share/<token>")
        if not lan.notes:
            lan.notes = "由原项目 lib/share_server.py 提供；令牌只发给局域网设备导入"
        return lan

    @staticmethod
    def _proc_env_script(pid: int | None, d: str) -> str:
        if not pid:
            return 'printf "@@SHARE_HOST@@\\n"'
        env = f'tr "\\0" "\\n" < /proc/{int(pid)}/environ 2>/dev/null'
        return ("; ".join([
            f'printf "@@SHARE_HOST@@%s\\n" "$({env} | sed -n "s/^SHARE_HOST=//p" | head -n 1)"',
            f'printf "@@SHARE_PORT@@%s\\n" "$({env} | sed -n "s/^SHARE_PORT=//p" | head -n 1)"',
        ]) + "; exit 0")

    # ------------------------------------------------------------------ 脚本
    @staticmethod
    def _facts_script(d: str) -> str:
        q = shlex.quote
        cfg = f"{d}/runtime/xray-client.json"
        parts = [
            'printf "@@HOSTNAME@@%s\\n" "$(hostname 2>/dev/null)"',
            f'printf "@@DIR@@%s\\n" {q(d)}',
            f'if [ -f {q(d)}/VERSION ]; then '
            f'printf "@@VERSION@@%s\\n" "$(head -n 1 {q(d)}/VERSION 2>/dev/null)"; fi',
            f'printf "@@CONFIG_MTIME@@%s\\n" "$(stat -c %Y {q(cfg)} 2>/dev/null)"',
            f'printf "@@NODES@@\\n"; '
            f'find {q(d)}/nodes -maxdepth 1 -type f -name "*.json" 2>/dev/null | head -n 500',
            f'printf "@@NODECURRENT@@%s\\n" "$(readlink {q(d)}/nodes/current 2>/dev/null)"',
            f'printf "@@MULTI@@%s\\n" "$(head -n 1 {q(d)}/runtime/multi.actual 2>/dev/null)"',
            f'printf "@@SHARE@@\\n"; '
            f'ls -1 {q(d)}/runtime/share 2>/dev/null | head -n 50',
            f'printf "@@PANEL_PORT@@%s\\n" "$(head -n 1 {q(d)}/config/panel.port.tmp 2>/dev/null)"',
            'for b in ' + q(d) + '/bin/xray /usr/local/bin/xray /usr/bin/xray; do '
            'if [ -x "$b" ]; then '
            'printf "@@ENGINE@@%s\\n" "$("$b" version 2>/dev/null | head -n 1)"; '
            'printf "@@ENGINE_BIN@@%s\\n" "$b"; break; fi; done',
            f'printf "@@ERRLOG@@\\n"; tail -n 5 {q(d)}/logs/error-normal.log 2>/dev/null',
        ]
        return "; ".join(parts) + "; exit 0"

    # ------------------------------------------------------------------ 配置预览
    def config_preview(self, max_bytes: int = 65536) -> dict:
        """只读配置预览：真正在跑的 runtime 配置 + 订阅注册表（不含节点文件里的密钥）。"""
        p = Probe(self.ex, self.client_id)
        if self.install_dir:
            d = self.install_dir
        else:
            d = p.resolve_install(
                self.candidate_dirs, unit=UNIT, markers=("VERSION", "nodes"),
                binaries=BINARIES,
                purpose="xray 安装目录定位（配置预览）")["dir"]
        out = {"client_id": self.client_id, "install_dir": d, "config_path": "",
               "kind": "xray-json", "files": [], "text": "", "summary": {},
               "notes": [], "evidence": {}}
        if not d:
            out["notes"].append("安装目录不存在，无法读取配置")
            out["evidence"] = p.evidence()
            return out
        cfg = f"{d}/runtime/xray-client.json"
        paths = [cfg, f"{d}/runtime/subs.json"]
        reads = p.read_files(paths, limit_each=max_bytes,
                             total_limit=max_bytes * 2,
                             purpose="读取 xray 运行配置与订阅注册表（脱敏前原文）")
        out["config_path"] = cfg
        out["files"] = [{"path": r["path"], "size": r["size"],
                         "readable": r["exists"], "truncated": r["truncated"]}
                        for r in reads]
        out["text"] = join_texts(reads, max_bytes)
        out["summary"] = summarize_config("xray-json",
                                          {r["path"]: r["text"] for r in reads})
        out["evidence"] = p.evidence()
        return out

    # ------------------------------------------------------------------ 小工具
    @staticmethod
    def _bin_version(p: Probe, binary: str) -> str:
        r = p.run([binary, "version"], purpose=f"读取内核版本 {binary}")
        lines = (Probe.text(r) or "").strip().splitlines()
        return lines[0][:120] if lines else ""


def _to_ts(value) -> float | None:
    try:
        v = float(str(value).strip())
    except Exception:
        return None
    return v if v > 0 else None


def _port_of(text: str) -> int | None:
    if not text:
        return None
    import re
    m = re.search(r"(\d{2,5})", str(text))
    return int(m.group(1)) if m else None


def _mask_url(url: str) -> str:
    from .probe import mask_url as _m
    return _m(url)
