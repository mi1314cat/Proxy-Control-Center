"""派发前的「真命令自检」：能力表可能撒谎，任务不能先派再失败。

## 为什么需要这个模块（RN 2026-12-11 删除审计 ❌-1）

mihomo 的 `kctl.sh capabilities` 无条件写：

    "server.node.remove": {"supported": true, "note": "编排 src/conf/<管理协议>.sh …"}

而实际删除要 `$ROOT/src/conf/<面板脚本>` 存在（vendor/kctl/mihomo/kctl.sh:1254-1261）。
审计现场那次安装**没有 `src/`**，于是：

    $ kctl.sh server node remove --name reality-99
    {"ok": false, "code": "UNSUPPORTED",
     "message": "没有可用的非交互删除入口: …"}

PCC 只看能力表 → `node.delete.machine` 能力闸门放行 → 建任务 → 任务必然 failed，
节点原地不动。用户看到的是"面板说能删、删了却没反应"。

本模块把判据收成两层，**都在派发之前**：

  1. **真命令**：`kctl version --json`（`kernelcli.call`，会带上 PCC 发现的安装根）
     —— 连安装根都认不出的 kctl（sing-box / hy2 的真实病）在这里就暴露；
     再重读一次 `kctl capabilities --json`（`refresh=True`，不吃 30s 缓存）。
  2. **能 stat 的关键文件**：上面那次现场唯一的确定判据。PCC 只登记
     **真机取证过** 的文件（`CRITERIA`，每条都写清依据 file:line），不猜、
     不按内核名写死业务逻辑；文件在、内核又拒绝时，内核自己的报错仍然是权威。

用法（派发/展示两处共用同一份判定，避免"按钮说能删、派发说不能")：

    verdict = preflight.check("mihomo", "server.node.remove", name="reality-99")
    verdict["usable"]   # False = 不要建任务
    verdict["reason"]   # 人话：缺哪个文件 / 内核怎么说

`strict_files=False` 是给**只读展示**（动作列表、能力卡）用的：跳过
`kctl version` 的实跑（那是一次进程调用，列表页不该每行跑一次），仍然做
文件 stat —— 文件缺失是纯本地判断，成本只有几次 `os.path.exists`。
"""
from __future__ import annotations

import glob
import os

from . import kernelcli

#: PCC 自己登记的真实判据。
#:
#: 键 = (project, kernel command)。值：
#:   files —— 必须存在的文件（相对安装根）
#:   dirs  —— 必须存在的目录（相对安装根）
#:   globs —— 至少要匹配到 1 个文件（相对安装根）
#:   note  —— 写给日志/报告的出处
#:
#: **只登记"能力表会撒谎、而文件判据确定"的条目**：
#:   * mihomo 的 capabilities 把 create/remove 写成无条件 supported，实际都依赖
#:     `src/`（vendor/kctl/mihomo/kctl.sh:1052、1254-1261）；
#:   * xray / sing-box 的 kctl 自己按文件算 supported（vendor/kctl/xray/kctl.sh:352-397、
#:     vendor/kctl/sing-box/kctl.sh:201-302），PCC 再抄一份只会漂移，因此不登记。
#: 没登记的 (project, command) = 只信内核能力表。
CRITERIA: dict[tuple[str, str], dict] = {
    ("mihomo", "server.node.create"): {
        "files": ["src/conf/all.sh"],
        "note": "kctl 的 create 编排 src/conf/all.sh --only <proto> --quick"
                "（vendor/kctl/mihomo/kctl.sh:1066-1144）；无 all.sh → UNSUPPORTED",
    },
    ("mihomo", "server.node.remove"): {
        "dirs": ["conf/config.d"],
        "globs": ["src/conf/*.sh"],
        "note": "kctl 的 remove 要 conf/config.d 与 src/conf/<单协议面板>.sh"
                "（vendor/kctl/mihomo/kctl.sh:1211-1261）；两者缺一 → UNSUPPORTED",
    },
}

#: mihomo 片段前缀 → 单协议面板脚本（取证自 vendor/kctl/mihomo/kctl.sh:925-938
#: 的 `_m_node_del_script`）。PCC 抄这一份**只用于派发前的文件存在性判断**：
#: 真正的删除仍然由 kctl 执行，它才是权威。
MIHOMO_DEL_SCRIPTS = {
    "reality": "Reality.sh",
    "trojan": "Trojan.sh",
    "vless": "VLESS.sh",
    "hysteria2": "hysteria2.sh",
    "tuicv5": "TUIC.sh",
    "anytls": "AnyTLS.sh",
    "snell": "Snell.sh",
    "mieru": "Mieru.sh",
    "sudoku": "Sudoku.sh",
}

#: 动作 id → 内核能力命令（删/建节点这两族）。
ACTION_COMMANDS = {
    "node.delete": "server.node.remove",
    "node.delete.machine": "server.node.remove",
    "node.create": "server.node.create",
    "node.create.machine": "server.node.create",
    "node.batch_create": "server.node.create",
    "node.batch_create.batch": "server.node.create",
}


def command_for_action(action_id: str) -> str:
    """动作 id → kctl 能力名（认不出返回空串）。"""
    aid = str(action_id or "").strip()
    if aid in ACTION_COMMANDS:
        return ACTION_COMMANDS[aid]
    # `node.create.params` 之类派生动作归到 create
    if aid.startswith("node.create"):
        return "server.node.create"
    if aid.startswith("node.delete"):
        return "server.node.remove"
    return ""


def _root(project: str) -> str:
    """该内核在本机的安装根（只读；找不到返回空串）。"""
    try:
        return kernelcli.install_root(project)
    except Exception:  # noqa: BLE001 —— 定位失败只是少一条判据
        return ""


def mihomo_fragment_prefix(name: str) -> str:
    """`reality-99.yaml` / `vless-01` → `reality` / `vless`（kctl 的取法）。"""
    base = os.path.basename(str(name or "").strip())
    if base.endswith(".yaml"):
        base = base[:-5]
    elif base.endswith(".yml"):
        base = base[:-4]
    head, _, tail = base.rpartition("-")
    if head and len(tail) == 2 and tail.isdigit():
        return head
    return base


def _check_files(project: str, command: str, root: str,
                 name: str = "") -> tuple[bool, str, list[dict]]:
    """按 `CRITERIA` 做文件判据；返回 (ok, reason, checked)。"""
    crit = CRITERIA.get((project, command))
    if not crit:
        return True, "", []
    if not root:
        return False, (f"{project} 的安装根没有找到（kctl 也不认）；"
                       f"删/建节点前请先确认内核装在哪"), []
    checked: list[dict] = []
    missing: list[str] = []
    for rel in crit.get("files") or []:
        path = os.path.join(root, rel)
        there = os.path.isfile(path)
        checked.append({"path": path, "exists": there})
        if not there:
            missing.append(path)
    for rel in crit.get("dirs") or []:
        path = os.path.join(root, rel)
        there = os.path.isdir(path)
        checked.append({"path": path, "exists": there})
        if not there:
            missing.append(path)
    for pat in crit.get("globs") or []:
        path = os.path.join(root, pat)
        hits = glob.glob(path)
        checked.append({"pattern": path, "matches": len(hits)})
        if not hits:
            missing.append(path)
    if missing:
        return False, (f"kctl 的能力表声明 supported，但实际要用的文件不存在："
                       f"{'、'.join(missing)}（{crit.get('note') or ''}）"), checked
    return True, "", checked


def node_files_check(project: str, name: str, root: str) -> tuple[bool, str, list[dict]]:
    """**按节点**的真实判据：mihomo 的删除入口是"单协议面板脚本"。

    没有对应脚本的片段（vmess-* / ss / vless-ws 这类复合前缀）kctl 一定回
    UNSUPPORTED（vendor/kctl/mihomo/kctl.sh:1254-1261），所以这里提前判死，
    而不是建一个必然失败的任务。
    """
    if project != "mihomo" or not name:
        return True, "", []
    if not root:
        return False, "mihomo 的安装根没有找到，无法确认删除入口", []
    # 只有"片段名形状"（`<proto>-NN[.yaml]`）才判得出管理协议；listener **tag**
    # （例如 emoji 名字）要由 kctl 自己反查片段，PCC 不猜 —— 猜错会把合法 tag 判死。
    base = os.path.basename(str(name).strip())
    if base.endswith(".yaml"):
        base = base[:-5]
    elif base.endswith(".yml"):
        base = base[:-4]
    ok, why, checked = _mihomo_fragment_check(base, root, name)
    if ok is None:
        return True, "", checked
    return ok, why, checked


def _mihomo_fragment_check(base: str, root: str, name: str):
    """片段名 → 单协议面板脚本是否存在（返回 (ok|None, reason, checked)）。"""
    import re as _re
    m = _re.match(r"^(?P<pre>.+)-(?P<n>[0-9]{2})$", base)
    if not m:
        return None, "", []
    pre = m.group("pre")
    script = MIHOMO_DEL_SCRIPTS.get(pre) or ""
    path = os.path.join(root, "src", "conf", script) if script else ""
    there = bool(path) and os.path.isfile(path)
    checked = [{"path": path or f"src/conf/<{pre or '?'} 的面板脚本>",
                "exists": there}]
    if not script:
        return False, (f"片段 {name} 的管理协议是「{pre}」，kctl 的删除只认"
                       f"{'、'.join(sorted(MIHOMO_DEL_SCRIPTS))} 的单协议面板脚本；"
                       f"这个协议没有非交互删除入口，只能在原生菜单里删"), checked
    if not there:
        return False, (f"kctl 的能力表声明 supported，但删除要用的面板脚本不存在："
                       f"{path}（mihomo 服务端组件没装全：缺 src/）"), checked
    return True, "", checked


def has_kctl(project: str) -> bool:
    """本机有没有这个内核的 kctl.sh。

    调用方用它决定"要不要跑派发自检"：没有 kctl 时能力闸门本身就会判不支持
    （`kernelcli.capabilities` 读不到 → 能力表为空），这里再起一次自检只是
    重复同一个结论。有 kctl 才是"能力表可能撒谎"的场景。
    """
    try:
        return bool(kernelcli.find_kctl(project))
    except Exception:  # noqa: BLE001
        return False


def check(project: str, command: str, *, name: str = "",
          probe: bool = True, refresh: bool = False) -> dict:
    """派发前的完整自检。

    返回：
      {project, command, usable, reason, kctl, root, declared,
       checked:[{path, exists}], probe:{ok, detail}}

    * `usable=False` → 调用方**不要建任务**，把 `reason` 原样给用户；
    * `probe=True`（默认）会真跑一次 `kctl version --json`：连安装根都认不出的
      kctl 在这里就暴露（对应审计 P0-3 的 sing-box / hy2）。
    """
    pid = str(project or "").strip()
    cmd = str(command or "").strip()
    out: dict = {"project": pid, "command": cmd, "usable": False, "reason": "",
                 "kctl": "", "root": "", "declared": None, "checked": [],
                 "probe": {}}
    if not pid or not cmd:
        out["reason"] = "没有项目或能力名，无法自检"
        return out
    kctl = kernelcli.find_kctl(pid)
    out["kctl"] = kctl
    root = _root(pid)
    out["root"] = root
    if not kctl:
        # `probe=False` 是**只读展示/能力闸门**用的：没有 kctl 时能力表本来就是
        # 空的（`capabilities()` 读不到 → 未声明 → 上面已判不支持），这里不该
        # 再拿"没 kctl"当结论 —— 那会让"能力表说 supported + 文件齐"的测试桩
        # 也变成不可用。有登记的 CRITERIA 时仍然按文件判（那是纯本地事实）。
        if probe:
            out["reason"] = (f"本机没有 {pid} 的 kctl.sh"
                             f"（内核未安装或装在非标准目录），非交互入口不可用")
            return out
        if (pid, cmd) not in CRITERIA and not name:
            out["usable"] = True
            return out
        ok, why, checked = _check_files(pid, cmd, root)
        out["checked"] = checked
        if not ok:
            out["reason"] = why
            return out
        ok, why, checked2 = node_files_check(pid, name, root) if name else (True, "", [])
        out["checked"] = out["checked"] + checked2
        out["usable"] = bool(ok)
        if not ok:
            out["reason"] = why
        return out
    # ---- ① 真命令：kctl version（同时验证它认不认安装根）
    if probe:
        try:
            doc = kernelcli.call(pid, "version", timeout=20)
            meta = doc.get("meta") or {}
            out["probe"] = {"ok": True, "root": str(meta.get("root") or ""),
                            "root_valid": meta.get("root_valid")}
            if meta.get("root_valid") is False:
                out["reason"] = (f"kctl 认不出 {pid} 的安装根（期望 {root or '未知'}）："
                                 f"version 回 root={meta.get('root') or '(空)'}")
                return out
        except kernelcli.CliError as e:
            out["probe"] = {"ok": False, "code": e.code, "message": e.message}
            if e.code in ("UNSUPPORTED", "INVALID_ARGUMENT"):
                # 老 kctl / 精简适配层可能没有 `version --json` 子命令：这不是
                # "根不对"，只是这一个子命令没实现。继续用**能力表**这条真命令
                # 做自检（下面 ② 会 refresh=True 重跑 `capabilities --json`）。
                out["probe"]["skipped"] = "该 kctl 不实现 version 子命令"
            else:
                out["reason"] = (f"kctl 自检失败（{e.code}）：{e.message}；"
                                 f"连安装根都认不出的 kctl 调不动，先修安装/根路径")
                return out
        except Exception as e:  # noqa: BLE001 —— 自检异常按不可用处理（宁可不派）
            out["probe"] = {"ok": False, "message": f"{type(e).__name__}: {e}"}
            out["reason"] = f"kctl 自检异常：{type(e).__name__}: {e}"
            return out
    # ---- ② 内核自己的能力表（refresh=True 时不读 30s 缓存）
    try:
        spec = kernelcli.command_spec(pid, cmd, refresh=refresh)
    except Exception:  # noqa: BLE001
        spec = {}
    out["declared"] = None if spec == {} else bool(spec.get("supported"))
    if not spec.get("supported"):
        out["reason"] = ("这套内核没有声明「非交互入口」"
                         + (f"（内核说明：{spec.get('reason')}）" if spec.get("reason")
                            else "（能力表里没有这条命令）"))
        return out
    # ---- ③ 能 stat 的关键文件（审计现场唯一的确定判据）
    ok, why, checked = _check_files(pid, cmd, root)
    out["checked"] = checked
    if not ok:
        out["reason"] = why
        return out
    ok, why, checked2 = node_files_check(pid, name, root) if name else (True, "", [])
    out["checked"] = out["checked"] + checked2
    if not ok:
        out["reason"] = why
        return out
    out["usable"] = True
    return out
