#!/usr/bin/env python3
"""面板一致性检查：终端人类面板 ↔ Web（manifest 动作）↔ 内核 kctl。

## 为什么需要它

同一个功能现在有**两个壳**：

* 终端：内核仓库里的人类面板（xray `xray-panel.sh`、mihomo `src/server.sh`、
  sing-box `src/sing-box.sh`、hysteria2 `hy2-panel-b.sh`）；
* Web：PCC 的 manifest 动作（`manifests/projects/<k>.json`），经
  `kctl / script / builtin` 落到内核。

两个壳各写各的，名字/参数/默认值就会漂移。这个脚本把"漂移"变成一条可跑的
命令，而不是靠人记。

## 三个检查（一一对应三种漂移）

1. **missing_in_web**：`kctl capabilities --json` 里有、manifest 里找不到对应
   动作 → Web 少了按钮（或能力只藏在 PCC 的直连代码里，没有走 manifest）。
2. **stale_action**：动作**显式声明**的 kctl 子命令（`requires_capability`，
   或 `exec.program` 指向 `kctl.sh` 的 argv）在能力表里不存在 → Web 按钮指向
   一个已经不存在的命令。
3. **terminal_only**：终端菜单里有、kctl 没有 → 这部分**只能靠 pty**，不要
   再幻想在 Web 上用非交互路径做（要么补 kctl，要么明说是 pty 入口）。

## 怎么匹配（可解释，不猜）

* kctl 命令名 `server.node.create` → 子命令序列 `["server","node","create"]`；
  同时接受去掉角色前缀的 `["node","create"]`（manifest 的 builtin 名字习惯
  `node.create.machine`）。
* 动作侧的"可匹配文本"按来源分别成流，逐流做**按序子序列**匹配：
  `exec.program|args|path|steps`、`exec.name`（点号拆词）、`id`（弱证据）。
  子序列 = 命令里的词按顺序出现，中间允许夹参数（`--name`、`--json` 等），
  这样 `service.control {"op":"start"}` 能对上 `service.start`。
* 终端菜单项：抽取 `ui_menu N "文案"`、编号行（`1. 文案` / `${GREEN}1.${RESET}
  文案`）与（兜底）`case` 分支的处理函数名；用一张**中英术语表**做粗粒度
  对照，最后一段词（动作词）命中 + 另一个词命中才算覆盖，宁可漏报也不
  乱报。

## 用法

    python3 scripts/check_panel_parity.py
    python3 scripts/check_panel_parity.py --kernel-projects ../kernel-projects
    KERNEL_PROJECTS=/path/to/kernels python3 scripts/check_panel_parity.py
    python3 scripts/check_panel_parity.py --json          # 机器可读摘要
    python3 scripts/check_panel_parity.py --no-write       # 只打印，不写 md

退出码：`0` = 无漂移；`1` = 有漂移（含内核仓库缺失/能力表读不出）。
输出**只含命令名、菜单文案、动作 id**；绝对路径、IP、域名一律打码，不打印
任何真实服务器信息。完全离线：只读文件 + 本地跑一次 `kctl capabilities`，
不联网、不启动服务。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

#: 脚本所在仓库根（PCC）。
ROOT = Path(__file__).resolve().parent.parent

#: 四个内核：仓库目录名 / manifest / 人类面板候选（首个存在者胜）。
DEFAULT_KERNELS = {
    "xray": {
        "dir": "xray--core",
        "manifest": "xray.json",
        "panels": ("xray-panel.sh",),
    },
    "mihomo": {
        "dir": "mihomo--core",
        "manifest": "mihomo.json",
        # 服务端人类面板（客户端是 src/client.sh，不参与本检查）
        "panels": ("src/server.sh",),
    },
    "sing-box": {
        "dir": "sing-box-core",
        "manifest": "sing-box.json",
        "panels": ("src/sing-box.sh",),
    },
    "hysteria2": {
        "dir": "hysteria2-core",
        "manifest": "hysteria2.json",
        # hy2-panel-b.sh 是现役面板；hy2-panel.sh 是旧版，留作回退候选。
        "panels": ("hy2-panel-b.sh", "hy2-panel.sh"),
    },
}

#: 不算"功能命令"的元命令（对照表会因此看不见它们，也不该计漂移）。
META_COMMANDS = {"version", "status", "capabilities"}

#: 动作侧匹配用的角色词：命中了也只算"弱证据"。
ROLE_TOKENS = {"server", "client"}

#: 菜单侧的角色词：`service.control` 的 service 只是范围，不是功能词。
MENU_ROLE_TOKENS = {"server", "client", "service"}

#: 编号行的 ANSI/变量装饰（`${GREEN}`、`$CYAN`、`\e[32m`、真 ESC 字节）。
_ANSI_RE = re.compile(
    r"\$\{[A-Za-z_][A-Za-z0-9_]*\}"      # ${GREEN}
    r"|\$[A-Za-z_][A-Za-z0-9_]*"         # $GREEN
    r"|\\e\[[0-9;]*m"                    # \e[32m
    r"|\\033\[[0-9;]*m"                  # \033[32m
    r"|\x1b\[[0-9;]*m"                   # 真 ESC 序列
)

#: `ui_menu 1 "文案"`（xray / mihomo 的 UI 基座）。
_UI_MENU_RE = re.compile(r"\bui_menu\s+(\d{1,2})\s+[\"']([^\"']{1,120})[\"']")

#: 编号行 `  1. 文案` / `  1) 文案`（sing-box / hysteria2 的 echo 菜单）。
_NUMBERED_RE = re.compile(r"^\s*(\d{1,2})\s*[.)]\s*(\S[^\n]{0,110})$")

#: case 分支（菜单兜底用）：`1)  core_menu ;;`
_CASE_RE = re.compile(r"^\s*(\d{1,2})\s*\)\s*([A-Za-z_][\w.-]*)")

#: 退出/返回类条目不算功能。
_EXIT_ITEM_RE = re.compile(r"^(退出|返回|退出登录|返回主菜单|返回上一级|退出脚本|Quit|Exit|Back)")

#: 明显是代码而不是文案的行（case 分支体里 `3) printf '...'; read ...` 这种）。
_CODE_PREFIX_RE = re.compile(
    r"^(printf|echo|read|return|local|export|unset|eval|source|if|then|else|fi|for|"
    r"while|until|done|case|esac|shift|exit|set|bash|sh|python3?|awk|sed|grep|"
    r"systemctl|curl|wget|cat|ls|rm|cp|mv|mkdir|chmod|chown|test|true|false)\b"
)

#: 动作词（只表示"对某物做动作"，单独命中不足以判定"这个功能有 kctl 命令"）。
ACTION_TOKENS = {
    "create", "add", "remove", "delete", "export", "set", "upgrade", "install",
    "update", "uninstall", "start", "stop", "restart", "validate", "check",
    "apply", "list", "show", "probe", "free", "version", "panel",
}

#: 命中即算覆盖的"强动作词"（它们本身就是这个功能的全部，不需要第二个词佐证）。
STRONG_TOKENS = {"export", "upgrade", "install", "uninstall", "validate",
                 "check", "probe", "free", "panel"}

#: 协议/参数名条目：它们是 `server node create --proto` 的取值，不是独立功能。
_PROTO_CHOICE_RE = re.compile(
    r"^(vless|vmess|trojan|shadowsocks|ss|socks5?|http|hysteria2?|hy2|tuic|anytls|"
    r"mieru|naive|wireguard|wg|reality|mkcp|xhttp|tunnel)(?:$|[-_0-9（(])",
    re.IGNORECASE,
)

#: kctl 命令词 → 中文/英文关键词（终端菜单对照用）。
#:
#: 只收"动作词"和常见名词；`server` / `client` 这类角色词故意不收（它们几乎
#: 出现在每个菜单里，收进来等于全命中）。
TERM_KEYWORDS = {
    "node": ("节点",),
    "nodes": ("节点", "列表"),
    "create": ("添加", "新建", "创建", "生成", "导入"),
    "add": ("添加", "新建", "创建"),
    "import": ("导入", "拉取", "订阅"),
    "remove": ("删除", "移除", "摘除"),
    "delete": ("删除", "移除"),
    "export": ("导出", "客户端产物", "分享", "生成客户端"),
    "set": ("设置", "修改", "改"),
    "endpoint": ("地址", "端点", "域名"),
    "schema": ("表单",),
    "upgrade": ("更新", "升级", "安装", "内核"),
    "install": ("安装", "初始化", "内核"),
    "update": ("更新", "升级", "内核"),
    "uninstall": ("卸载",),
    "panel": ("面板", "脚本"),
    "service": ("服务",),
    "control": ("管理", "启动", "停止", "重启", "启停"),
    "start": ("启动", "开启", "管理", "服务"),
    "stop": ("停止", "关闭", "管理", "服务"),
    "restart": ("重启", "管理", "服务"),
    "status": ("状态",),
    "validate": ("校验", "检查", "验证"),
    "check": ("检查", "自检", "校验"),
    "config": ("配置",),
    "cert": ("证书",),
    "certs": ("证书",),
    "firewall": ("防火墙", "放行"),
    "port": ("端口",),
    "ports": ("端口",),
    "free": ("空闲", "自动挑选"),
    "relay": ("中继",),
    "probe": ("探测",),
    "shunt": ("分流", "规则", "路由"),
    "rule": ("规则",),
    "rules": ("规则",),
    "outbound": ("出站",),
    "lan": ("内网", "局域网", "代理设置"),
    "doctor": ("体检", "自检", "诊断"),
    "log": ("日志",),
    "logs": ("日志",),
    "dns": ("DNS", "dns"),
    "share": ("分享",),
    "auth": ("认证", "用户", "口令"),
    "user": ("用户",),
    "users": ("用户",),
    "apply": ("应用", "重载"),
    "list": ("列表", "列出", "查看", "订阅"),
    "show": ("查看", "显示", "列出"),
    "mapping": ("映射",),
    "server": (),          # 角色词：不参与关键词命中
    "client": (),
}

#: 打码：绝对路径（疑似内核安装目录）/ IPv4 / 域名。输出里只该有名字。
_ABS_PATH_RE = re.compile(
    r"(?<![\w.-])/(?:root|home|etc|opt|var|usr|tmp|srv|run|mnt|data|www)/[^\s\"'`，。；、)）\]】]*"
)
_IPV4_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_DOMAIN_RE = re.compile(
    r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|net|org|io|dev|xyz|top|cc|me|cn|co|site|online|app|link|info|biz|pro|"
    r"ru|de|jp|hk|tw|us|uk|fr|nl|sg|kr)\b",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- 基础


def sanitize(text: str) -> str:
    """把路径 / IP / 域名打码。报告是仓库产物，不能带任何真实环境信息。"""
    s = _ABS_PATH_RE.sub("<path>", str(text))
    s = _IPV4_RE.sub("<ip>", s)
    s = _DOMAIN_RE.sub("<domain>", s)
    return s


def _norm_token(tok: str) -> str:
    """归一化一个词：小写、去引号/前后标点、路径取 basename、去 flag 前缀。"""
    t = str(tok).strip().strip("\"'`,;:()[]{}")
    if "/" in t:
        t = t.rstrip("/").rsplit("/", 1)[-1]
    t = t.lstrip("-")
    return t.lower()


def _split_values(value) -> list[str]:
    """把 exec 里的一个值拆成词；dict/list 递归。"""
    out: list[str] = []
    if value is None:
        return out
    if isinstance(value, dict):
        for v in value.values():
            out.extend(_split_values(v))
        return out
    if isinstance(value, (list, tuple)):
        for v in value:
            out.extend(_split_values(v))
        return out
    for piece in re.split(r"\s+", str(value)):
        if piece:
            out.append(piece)
    return out


def _norm_stream(values) -> list[str]:
    return [t for t in (_norm_token(v) for v in _split_values(values)) if t]


# --------------------------------------------------------------------- capabilities


def load_capabilities(kernel_dir: Path) -> dict:
    """读取某个内核的能力表。

    正常路径 = 本地跑一次 `bash kctl.sh capabilities --json`（离线，几百毫秒）。
    失败（脚本不在 / 跑不起来 / 输出不是 JSON）→ 退回**静态解析** kctl.sh 里
    的 commands 字典，并标记 `source="static"`，让调用方知道结果可能不全。
    """
    kctl = kernel_dir / "kctl.sh"
    result = {
        "source": "kctl",
        "commands": {},
        "error": "",
        "kctl": str(kctl),
    }
    if not kctl.is_file():
        result["error"] = "kctl.sh 不存在"
    else:
        try:
            proc = subprocess.run(
                ["bash", str(kctl), "capabilities", "--json"],
                capture_output=True, text=True, timeout=60,
                cwd=str(kernel_dir),
                # 不继承 http(s)_proxy，保证"离线可跑"这条不被环境悄悄破坏。
                env={k: v for k, v in os.environ.items()
                     if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")},
            )
            doc = _parse_last_json(proc.stdout or "")
            data = (doc or {}).get("data") or {}
            commands = data.get("commands") or {}
            if isinstance(commands, dict) and commands:
                result["commands"] = commands
                return result
            result["error"] = "capabilities 输出里没有 data.commands"
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            result["error"] = f"kctl capabilities 失败: {type(exc).__name__}"

    # ---- 静态兜底：从 kctl.sh 的 commands 字典里抠键名
    if kctl.is_file():
        try:
            text = kctl.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        keys = set()
        for m in re.finditer(
            r'"([a-z][a-z0-9._-]{2,})"\s*:\s*'
            r'(?:\{\s*"supported"|\w+\s*[,}])',
            text,
        ):
            key = m.group(1)
            if key.split(".")[0] in ("server", "client", "service") or key in META_COMMANDS:
                keys.add(key)
        if keys:
            result["source"] = "static"
            result["commands"] = {k: {"supported": None} for k in sorted(keys)}
            result["error"] = result["error"] or "capabilities 不可用，已静态解析 kctl.sh"
            return result
    result["source"] = "none"
    return result


def _parse_last_json(text: str):
    """kctl 约定 stdout 只有一行 JSON；容忍人在前面多打了日志。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------------ manifest


def load_actions(manifest_path: Path) -> tuple[list[dict], str]:
    if not manifest_path.is_file():
        return [], f"manifest 不存在: {manifest_path.name}"
    try:
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], f"manifest 解析失败: {type(exc).__name__}"
    actions = doc.get("actions") or []
    if not isinstance(actions, list):
        return [], "manifest.actions 不是数组"
    return actions, ""


def action_streams(action: dict) -> list[tuple[str, list[str]]]:
    """一个动作的"可匹配词流"：每个来源单独成流，来源名进证据列。"""
    ex = action.get("exec") or {}
    streams: list[tuple[str, list[str]]] = []

    argv_like = []
    for field in ("program", "path"):
        argv_like.extend(_split_values(ex.get(field)))
    for field in ("args", "steps"):
        argv_like.extend(_split_values(ex.get(field)))
    if argv_like:
        streams.append(("exec.argv", _norm_stream(argv_like)))

    name = ex.get("name")
    if name:
        # builtin 名字用点号分词：`node.create.machine` → node create machine
        streams.append(("exec.name", _norm_stream(str(name).replace(".", " "))))

    if ex.get("env"):
        streams.append(("exec.env", _norm_stream(list((ex.get("env") or {}).keys()))))

    aid = str(action.get("id") or "")
    if aid:
        streams.append(("action.id", _norm_stream(aid.replace(".", " "))))

    return [(src, toks) for src, toks in streams if toks]


def command_variants(command: str) -> list[list[str]]:
    """`server.node.create` → [server node create] + [node create]。

    去角色前缀的短名只有**至少两个词**时才用：`client.list` 不能退化成
    `[list]`，否则 `share.list` 这种同名尾巴会被误判成已覆盖。
    """
    tokens = [t for t in command.split(".") if t]
    variants = [tokens]
    if len(tokens) > 2 and tokens[0] in ROLE_TOKENS:
        variants.append(tokens[1:])
    return variants


def _is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    """按序子序列匹配（中间允许夹参数）。单字命令退化为"含该词"。"""
    if not needle:
        return False
    if len(needle) == 1:
        return needle[0] in haystack
    it = iter(haystack)
    return all(tok in it for tok in needle)


def match_commands_to_actions(actions: list[dict], commands: dict) -> list[dict]:
    """检查 1：kctl 命令 → manifest 动作（找不到 = missing_in_web）。"""
    prepared = []
    for act in actions:
        streams = action_streams(act)
        gates = []
        rc = str(act.get("requires_capability") or "").strip()
        if rc:
            gates.append(rc)
        prepared.append({
            "id": str(act.get("id") or "?"),
            "streams": streams,
            "gates": gates,
        })

    rows = []
    for command in sorted(commands):
        if command in META_COMMANDS:
            continue
        variants = command_variants(command)
        evidence = ""
        for act in prepared:
            if command in act["gates"]:
                evidence = f'{act["id"]} · requires_capability'
                break
            for src, toks in act["streams"]:
                if any(_is_subsequence(v, toks) for v in variants):
                    evidence = f'{act["id"]} · {src}'
                    break
            if evidence:
                break
        supported = (commands.get(command) or {}).get("supported")
        rows.append({
            "command": command,
            "supported": supported,
            "matched": bool(evidence),
            "evidence": evidence,
        })
    return rows


def check_stale_actions(actions: list[dict], commands: dict) -> list[dict]:
    """检查 2：动作显式声明的 kctl 子命令是否还存在。

    只认**显式声明**，不猜：
      * `requires_capability`；
      * `exec.program` 指向 `kctl.sh` 的 argv（取第一个 flag 之前的部分当命令）。
    """
    keys = set(commands)
    rows = []
    seen = set()
    for act in actions:
        aid = str(act.get("id") or "?")
        rc = str(act.get("requires_capability") or "").strip()
        if rc and rc not in keys and (aid, rc) not in seen:
            seen.add((aid, rc))
            rows.append({"action": aid, "declares": rc,
                         "via": "requires_capability"})
        ex = act.get("exec") or {}
        prog = str(ex.get("program") or "")
        if prog and _basename(prog).lower() in ("kctl", "kctl.sh"):
            argv = [str(a) for a in (ex.get("args") or []) if isinstance(a, str)]
            words = []
            for tok in argv:
                if tok.startswith("-"):
                    break
                words.extend(_split_values(tok))
            if words:
                key = ".".join(_norm_token(w) for w in words if _norm_token(w))
                if key and key not in keys and (aid, key) not in seen:
                    seen.add((aid, key))
                    rows.append({"action": aid, "declares": key, "via": "exec.argv"})
    return rows


def _basename(path: str) -> str:
    return str(path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


# --------------------------------------------------------------------- terminal menu


def extract_menu_items(panel_path: Path) -> tuple[list[dict], str]:
    """抽取终端菜单项文案。

    三种写法都收：
      1. `ui_menu 1 "添加节点 ..."`（xray / mihomo）；
      2. 编号行 `1. 安装 / 内核`，含 `${GREEN}1.${RESET} ...` 这类 ANSI 装饰
         （sing-box / hysteria2 的 echo 菜单）；
      3. 兜底：`case` 分支的 `1)  handler` 处理函数名（没有文案的菜单）。
    """
    try:
        text = panel_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], f"面板读取失败: {type(exc).__name__}"

    items: list[dict] = []
    seen = set()

    def add(text_value: str, source: str, line_no: int) -> None:
        label = re.sub(r"\s+", " ", _ANSI_RE.sub("", text_value)).strip(" .:：-—")
        if not label or len(label) < 2 or len(label) > 80:
            return
        if _EXIT_ITEM_RE.match(label):
            return
        if _CODE_PREFIX_RE.match(label):
            return
        if _PROTO_CHOICE_RE.match(label):
            return
        if any(ch in label for ch in ("$(", "${", ";;", "||", "&&")):
            return
        key = label.lower()
        if key in seen:
            return
        seen.add(key)
        items.append({"text": label, "source": source, "line": line_no})

    handlers: list[dict] = []
    for line_no, raw in enumerate(text.splitlines(), 1):
        stripped = raw.lstrip()
        if stripped.startswith("#"):
            continue

        for m in _UI_MENU_RE.finditer(raw):
            if int(m.group(1)) != 0:
                add(m.group(2), "ui_menu", line_no)

        # echo -e "...\n...\n" 里的字面量换行要先摊平再按行认
        expanded = raw.replace("\\n", "\n") if ("echo" in raw or "printf" in raw) else raw
        for frag in expanded.split("\n"):
            frag = _ANSI_RE.sub("", frag)
            m = _NUMBERED_RE.match(frag)
            if not m:
                continue
            if ";;" in frag or "=$(" in frag or frag.rstrip().endswith("\\"):
                continue
            num, label = int(m.group(1)), m.group(2)
            if num == 0:
                continue
            # 只认"像文案"的行：含中日韩字符，或至少 3 个字母的非代码文本。
            if not re.search(r"[\u4e00-\u9fff]", label) and not re.match(r"^[A-Za-z][A-Za-z0-9 /()+._-]{2,}$", label):
                continue
            add(label, "menu-line", line_no)

        m = _CASE_RE.match(raw)
        if m and int(m.group(1)) != 0:
            handlers.append({"text": m.group(2), "line": line_no})

    # 没有文案菜单（只有 case 分支）时才用处理函数名兜底。
    if not items and handlers:
        for h in handlers:
            add(h["text"].replace("_", " "), "case-branch", h["line"])

    if not items:
        return [], "没有抽到菜单项（面板布局可能变了）"
    items.sort(key=lambda x: (x["line"], x["text"]))
    return items, ""


def _term_hit(token: str, text: str) -> bool:
    """命令词是否在菜单文案里露出（中文关键词或英文原词）。"""
    for kw in TERM_KEYWORDS.get(token, ()):
        if kw.isascii():
            if re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE):
                return True
        elif kw in text:
            return True
    if token.isascii() and re.search(rf"\b{re.escape(token)}\b", text, re.IGNORECASE):
        return True
    return False


def match_menu_to_commands(items: list[dict], commands: dict) -> list[dict]:
    """检查 3：终端菜单项 → kctl 命令（对不上的 = terminal_only，只能靠 pty）。

    粗粒度规则（宁可漏报，不冤枉 kctl）：
      * 去掉角色词（server / client / service）后剩下的词里，
        **任何一个"名词"命中**菜单文案 → 算这个功能有 kctl 命令；
      * 只命中"动作词"（添加/删除/启动/校验/导出…）时，要求 ≥2 个词同时命中，
        免得"服务管理"被 `server.node.remove` 之类误判成已覆盖。
    """
    sig_commands = []
    for command in sorted(commands):
        if command in META_COMMANDS:
            continue
        tokens = [t for t in command.split(".") if t]
        sig = [t for t in tokens if t not in MENU_ROLE_TOKENS] or tokens
        sig_commands.append((command, sig))

    rows = []
    for item in items:
        text = item["text"]
        covered = ""
        for command, sig in sig_commands:
            hits = [t for t in sig if _term_hit(t, text)]
            if not hits:
                continue
            if any(t not in ACTION_TOKENS for t in hits):      # 命中名词 → 覆盖
                covered = command
                break
            if any(t in STRONG_TOKENS for t in hits):          # 强动作词 → 覆盖
                covered = command
                break
            if len(sig) == 1 or len(hits) >= 2:                # 单字命令 / 双词佐证
                covered = command
                break
        rows.append({**item, "covered": covered, "terminal_only": not covered})
    return rows


# ------------------------------------------------------------------------- 检查编排


def check_kernel(name: str, spec: dict, pcc_root: Path,
                 kernel_base: Path) -> dict:
    """跑一个内核的三个检查，返回结构化结果（不打印、不写文件）。"""
    kdir = kernel_base / spec["dir"]
    out = {
        "kernel": name,
        "kernel_dir": str(kdir),
        "commands": [],
        "caps_source": "none",
        "errors": [],
        "notes": [],
        "missing": [],
        "stale": [],
        "menu_items": [],
        "terminal_only": [],
        "counts": {},
    }
    if not kdir.is_dir():
        out["errors"].append(f"内核仓库不存在: {spec['dir']}")
        out["counts"] = {"commands": 0, "covered": 0, "missing": 0,
                         "stale": 0, "menu": 0, "terminal_only": 0}
        return out

    caps = load_capabilities(kdir)
    out["caps_source"] = caps["source"]
    if caps["error"]:
        # 静态解析成功时，kctl 跑不起来只是"降级"，不是漂移；记成提示。
        if caps["source"] == "static" and caps["commands"]:
            out["notes"].append(caps["error"] + "（已静态解析）")
        else:
            out["errors"].append(caps["error"])
    if not caps["commands"]:
        out["errors"].append("能力表为空（无法完成检查）")
        out["counts"] = {"commands": 0, "covered": 0, "missing": 0,
                         "stale": 0, "menu": 0, "terminal_only": 0}
        return out

    actions, man_err = load_actions(pcc_root / "manifests" / "projects" / spec["manifest"])
    if man_err:
        out["errors"].append(man_err)

    forward = match_commands_to_actions(actions, caps["commands"])
    out["commands"] = forward
    out["missing"] = [r for r in forward if not r["matched"]]
    out["stale"] = check_stale_actions(actions, caps["commands"])

    panel_path = None
    for candidate in spec["panels"]:
        p = kdir / candidate
        if p.is_file():
            panel_path = p
            break
    if panel_path is None:
        out["errors"].append("找不到人类面板脚本: " + " / ".join(spec["panels"]))
    else:
        items, menu_err = extract_menu_items(panel_path)
        if menu_err:
            out["errors"].append(menu_err)
        menu_rows = match_menu_to_commands(items, caps["commands"])
        out["menu_items"] = menu_rows
        out["terminal_only"] = [r for r in menu_rows if r["terminal_only"]]

    out["counts"] = {
        "commands": len(forward),
        "covered": len(forward) - len(out["missing"]),
        "missing": len(out["missing"]),
        "stale": len(out["stale"]),
        "menu": len(out["menu_items"]),
        "terminal_only": len(out["terminal_only"]),
    }
    return out


def has_drift(results: list[dict]) -> bool:
    return any(r["counts"].get("missing") or r["counts"].get("stale")
               or r["counts"].get("terminal_only") or r["errors"] for r in results)


# ---------------------------------------------------------------------------- 输出


def _md_table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |",
           "|" + "|".join("---" for _ in header) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(c).replace("|", "\\|") for c in row) + " |")
    return "\n".join(out)


def render_markdown(results: list[dict], meta: dict) -> str:
    lines = [
        "# 面板一致性检查（终端 ↔ Web）",
        "",
        "> 由 `scripts/check_panel_parity.py` 生成。表里只有命令名、菜单文案和",
        "> 动作 id；绝对路径 / IP / 域名已打码。",
        "",
        f"- 生成时间（UTC）：`{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}`",
        f"- 内核仓库根：`{meta.get('kernel_base_label', '../kernel-projects')}`",
        f"- 结论：**{'有漂移' if meta['drift'] else '无漂移'}**"
        f"（missing_in_web {meta['totals']['missing']} · "
        f"stale_action {meta['totals']['stale']} · "
        f"terminal_only {meta['totals']['terminal_only']}）",
        "",
        "## 总览",
        "",
    ]
    rows = []
    for r in results:
        c = r["counts"]
        rows.append([
            r["kernel"],
            c["commands"], c["covered"], c["missing"], c["stale"],
            c["menu"], c["terminal_only"],
            r["caps_source"] + (" ⚠️" if r["errors"] else ""),
        ])
    lines.append(_md_table(
        ["内核", "kctl 命令", "有 Web 动作", "missing_in_web", "stale_action",
         "终端菜单项", "terminal_only", "能力表来源"], rows))
    lines.append("")

    for r in results:
        c = r["counts"]
        lines += [f"## {r['kernel']}", ""]
        if r["errors"]:
            lines += ["> ⚠️ " + "；".join(sanitize(e) for e in r["errors"]), ""]
        for note in r.get("notes") or []:
            lines += [f"> ℹ️ {sanitize(note)}", ""]

        lines += ["### missing_in_web（kctl 有、manifest 找不到动作）", ""]
        if r["missing"]:
            rows = [[f'`{m["command"]}`',
                     {True: "是", False: "否", None: "未知"}[m["supported"]],
                     _missing_hint(m)]
                    for m in r["missing"]]
            lines += [_md_table(["kctl 命令", "本机 supported", "说明"], rows), ""]
        else:
            lines += ["无。", ""]

        lines += ["### stale_action（动作声明了不存在的 kctl 子命令）", ""]
        if r["stale"]:
            rows = [[f'`{s["action"]}`', f'`{s["declares"]}`', s["via"]]
                    for s in r["stale"]]
            lines += [_md_table(["动作", "声明的命令", "声明位置"], rows), ""]
        else:
            lines += ["无。", ""]

        lines += ["### terminal_only（终端菜单有、kctl 没有 → 只能靠 pty）", ""]
        if r["terminal_only"]:
            rows = [[sanitize(t["text"]), f'{t["source"]}:{t["line"]}']
                    for t in r["terminal_only"]]
            lines += [_md_table(["终端菜单项", "位置"], rows), ""]
        else:
            lines += ["无。", ""]

        lines += ["<details><summary>已覆盖的终端菜单项（"
                  f"{c['menu'] - c['terminal_only']} 条）</summary>", ""]
        covered = [t for t in r["menu_items"] if t["covered"]]
        if covered:
            lines += [_md_table(["终端菜单项", "对应 kctl 命令"],
                                [[sanitize(t["text"]), f'`{t["covered"]}`'] for t in covered]), ""]
        else:
            lines += ["无。", ""]
        lines += ["</details>", ""]

    lines += [
        "## 怎么读这张表",
        "",
        "1. `missing_in_web`：内核能做、Web 没有按钮 → 先加 **manifest 动作**"
        "（不是先写前端按钮）。",
        "2. `stale_action`：Web 按钮指向了已经不存在的 kctl 子命令 → 动作要改或删。",
        "3. `terminal_only`：终端有、kctl 没有 → 这部分**保留 pty 入口**，"
        "不要在 Web 上做非交互替代（除非先补 kctl 命令）。",
        "",
        "修的顺序永远是：**kctl 命令 → manifest 动作 → Web 按钮**；终端菜单只是"
        "入口之一。详见 `docs/PANEL-PARITY.md`。",
        "",
    ]
    return "\n".join(lines)


def render_stdout(results: list[dict], meta: dict) -> str:
    head = ["内核", "kctl", "覆盖", "missing", "stale", "菜单", "only"]
    width = [10, 5, 5, 8, 6, 5, 5]
    def fmt(cells):
        return "  ".join(str(c).ljust(w) if i < 2 else str(c).rjust(w)
                         for i, (c, w) in enumerate(zip(cells, width)))
    lines = ["", fmt(head), fmt(["-" * w for w in width])]
    for r in results:
        c = r["counts"]
        lines.append(fmt([r["kernel"], c["commands"], c["covered"], c["missing"],
                          c["stale"], c["menu"], c["terminal_only"]]))
    lines.append("")
    for r in results:
        if r["errors"]:
            for e in r["errors"]:
                lines.append(f"[{r['kernel']}] 错误: {sanitize(e)}")
        for note in r.get("notes") or []:
            lines.append(f"[{r['kernel']}] 提示: {sanitize(note)}")
        if r["missing"]:
            lines.append(f"[{r['kernel']}] missing_in_web: "
                         + ", ".join(m["command"] for m in r["missing"]))
        if r["stale"]:
            lines.append(f"[{r['kernel']}] stale_action: "
                         + ", ".join(f'{s["action"]}→{s["declares"]}' for s in r["stale"]))
        if r["terminal_only"]:
            lines.append(f"[{r['kernel']}] terminal_only(pty): "
                         + " / ".join(sanitize(t["text"]) for t in r["terminal_only"]))
    lines.append("")
    lines.append("结论: " + ("有漂移，退出码 1" if meta["drift"] else "无漂移，退出码 0"))
    return "\n".join(lines)


# ---------------------------------------------------------------------------- main


def _kernel_base_label(base: Path) -> str:
    name = base.name or ""
    if not name or name == "kernel-projects":
        return "<kernel-projects>"
    return f"<kernel-projects>/{name}"


def _missing_hint(row: dict) -> str:
    """missing_in_web 的"下一步"提示：按 supported 与命令形状分三类。"""
    command = row["command"]
    if row["supported"] is False:
        return "本机也不支持（未装客户端/组件）：Web 侧留 pty 入口即可"
    if command.endswith((".nodes", ".schema", ".create.params", ".export")):
        return "数据/只读类：确认由 manifest 动作还是 PCC 直连提供；直连就补 requires_capability"
    return "功能类：先补 manifest 动作，再在前端出按钮"


def _resolve_kernel_base(pcc_root: Path, explicit: str) -> Path:
    """定位四个内核仓库的父目录。

    顺序：`--kernel-projects` / `KERNEL_PROJECTS` → `<pcc>/../kernel-projects`
    （任务书里的默认）→ `<pcc>/../../kernel-projects`（本机实际布局：
    `pcc/proxy-control-center` 与 `kernel-projects` 是兄弟目录）。第一个
    **真的含内核目录**的候选胜；都不含时返回默认候选，让上层如实报错。
    """
    if explicit:
        return Path(explicit).expanduser().resolve()
    candidates = [
        pcc_root.parent / "kernel-projects",
        pcc_root.parent.parent / "kernel-projects",
    ]
    for cand in candidates:
        if any((cand / spec["dir"]).is_dir() for spec in DEFAULT_KERNELS.values()):
            return cand.resolve()
    return candidates[0].resolve()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="面板一致性检查（终端面板 ↔ manifest 动作 ↔ kctl）")
    ap.add_argument("--pcc-root", default=str(ROOT),
                    help="PCC 仓库根（默认脚本所在仓库）")
    ap.add_argument("--kernel-projects", default="",
                    help="四个内核仓库的父目录（默认 <pcc>/../kernel-projects，"
                         "也可用 KERNEL_PROJECTS 指定）")
    ap.add_argument("--out", default="",
                    help="markdown 输出路径（默认 <pcc-root>/panel-parity.md）")
    ap.add_argument("--no-write", action="store_true", help="只打印，不写 markdown")
    ap.add_argument("--json", action="store_true", help="打印机器可读摘要")
    ap.add_argument("--quiet", action="store_true", help="只输出结论行")
    args = ap.parse_args(argv)

    pcc_root = Path(args.pcc_root).resolve()
    kernel_base = _resolve_kernel_base(
        pcc_root, args.kernel_projects or os.environ.get("KERNEL_PROJECTS", ""))

    results = []
    for name, spec in DEFAULT_KERNELS.items():
        env_dir = os.environ.get(f"KERNEL_PROJECTS_{name.upper().replace('-', '_')}")
        if env_dir:
            # 单核覆盖：KERNEL_PROJECTS_XRAY=/path/to/xray--core
            results.append(check_kernel(name, {**spec, "dir": "."},
                                        pcc_root, Path(env_dir).expanduser()))
            continue
        results.append(check_kernel(name, spec, pcc_root, kernel_base))

    drift = has_drift(results)
    totals = {
        "missing": sum(r["counts"].get("missing", 0) for r in results),
        "stale": sum(r["counts"].get("stale", 0) for r in results),
        "terminal_only": sum(r["counts"].get("terminal_only", 0) for r in results),
    }
    meta = {
        "drift": drift,
        "totals": totals,
        "kernel_base_label": _kernel_base_label(kernel_base),
        "pcc_root": str(pcc_root),
    }

    if args.json:
        print(json.dumps({
            "drift": drift,
            "totals": totals,
            "kernels": [{
                "kernel": r["kernel"],
                "counts": r["counts"],
                "caps_source": r["caps_source"],
                "errors": [sanitize(e) for e in r["errors"]],
                "notes": [sanitize(n) for n in r.get("notes") or []],
                "missing": [m["command"] for m in r["missing"]],
                "stale": [s["declares"] for s in r["stale"]],
                "terminal_only": [sanitize(t["text"]) for t in r["terminal_only"]],
            } for r in results],
        }, ensure_ascii=False, indent=2))
    elif not args.quiet:
        print(render_stdout(results, meta))
    else:
        print("panel-parity: " + ("DRIFT" if drift else "OK")
              + f" (missing={totals['missing']} stale={totals['stale']}"
              f" terminal_only={totals['terminal_only']})")

    if not args.no_write:
        out_path = Path(args.out) if args.out else (pcc_root / "panel-parity.md")
        try:
            out_path.write_text(render_markdown(results, meta), encoding="utf-8")
            if not args.quiet and not args.json:
                print(f"已写出 {sanitize(out_path.name)}")
        except OSError as exc:
            print(f"写 markdown 失败: {sanitize(str(exc))}", file=sys.stderr)
            return 1

    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
