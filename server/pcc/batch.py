"""四核一键全协议部署：编排器（Server 角色）。

职责边界（严格）：
  * PCC **不生成**任何协议配置，也**不重写**四个项目的批量脚本。
  * 本模块只做：探测原生入口 → 规划端口/证书 → 顺序调用原生脚本 → 逐个校验 → 汇总。
  * 任一内核失败**不影响**已成功的其它内核；默认不覆盖已有节点。

已知的上游限制（Phase 0/1 实测，不做隐瞒）：
  * Xray:  RN 上安装目录里没有 `conf/batch.sh`（只有生成的 json），
           需要先从源码缓存取脚本；且批量入口**没有**证书路径参数。
  * Sing-box: `conf/batch.sh:258` 无条件重置 `SB_BATCH_CERT_CRT/KEY/DOMAIN`，
           外部注入的证书会被丢弃；只能由它自己的扫描器选择，PCC 事后核验。
  * Mihomo: 支持 `CERTS_DIR`，可用临时目录精确指定证书（不改动原证书）。
  * Hysteria2: 本机只有 curl 包装器，没有可编排的全协议入口 → 跳过。
"""
from __future__ import annotations

import os
import pwd
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Callable

from . import role
from .config import CONFIG
from .util import ApiError

#: 各内核安装目录候选
INSTALL_DIRS: dict[str, list[str]] = {
    "xray": ["/root/catmi/xray", "/opt/xray", "/usr/local/etc/xray"],
    "mihomo": ["/root/catmi/mihomo", "/opt/mihomo", "/etc/mihomo"],
    "sing-box": ["/root/catmi/sing-box", "/opt/sb-client", "/etc/sing-box"],
    "hysteria2": ["/root/catmi/hy2", "/etc/hysteria", "/opt/hysteria"],
}

#: 源码缓存（由 PCC 的 project_sync 维护），用于补齐本机缺失的原生脚本
SOURCE_CACHE = "/var/lib/proxy-control-center/projects"

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")


# --------------------------------------------------------------------------- 数据模型
@dataclass
class KernelPlan:
    kernel: str
    available: bool = False
    reason: str = ""
    script: str = ""
    argv: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    stdin_data: str = ""
    timeout: int = 1800
    install_dir: str = ""
    port_start: int | None = None
    port_end: int | None = None
    cert_mode: str = "none"          # real | none
    cert_path: str = ""
    key_path: str = ""
    cert_domain: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass
class DeployPlan:
    base_port: int
    ok: bool = False
    reason: str = ""
    cert: dict | None = None
    kernels: list[KernelPlan] = field(default_factory=list)
    allocations: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    generated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "base_port": self.base_port, "ok": self.ok, "reason": self.reason,
            "cert": self.cert, "allocations": self.allocations,
            "warnings": self.warnings, "generated_at": self.generated_at,
            "kernels": [
                {"kernel": k.kernel, "available": k.available, "reason": k.reason,
                 "script": k.script, "argv": k.argv, "install_dir": k.install_dir,
                 "port_start": k.port_start, "port_end": k.port_end,
                 "cert_mode": k.cert_mode, "cert_path": k.cert_path,
                 "cert_domain": k.cert_domain, "notes": k.notes,
                 "env": {kk: vv for kk, vv in k.env.items() if not _is_secret(kk)}}
                for k in self.kernels
            ],
        }


@dataclass
class KernelResult:
    kernel: str
    ok: bool = False
    stage: str = ""
    message: str = ""
    exit_code: int | None = None
    validation: dict = field(default_factory=dict)
    duration: float = 0.0
    stdout_tail: str = ""

    def to_dict(self) -> dict:
        return {
            "kernel": self.kernel, "ok": self.ok, "stage": self.stage,
            "message": self.message, "exit_code": self.exit_code,
            "validation": self.validation, "duration": round(self.duration, 1),
            "stdout_tail": self.stdout_tail[-2000:],
        }


def _is_secret(key: str) -> bool:
    return any(t in key.upper() for t in ("KEY", "SECRET", "PASS", "TOKEN"))


# --------------------------------------------------------------------------- 探测
def _first_dir(paths: list[str]) -> str:
    for p in paths:
        if os.path.isdir(p):
            return p
    return ""


def _dir_for(kernel: str) -> str:
    """安装目录解析：允许用环境变量覆盖，便于测试与将来迁移布局。"""
    override = os.environ.get(f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR", "")
    if override and os.path.isdir(override):
        return override
    return _first_dir(INSTALL_DIRS.get(kernel, []))


#: 运行时从网络取脚本再执行 = 下载壳，不能当作"审计过的本地脚本"
_WRAPPER_RE = re.compile(
    r"^\s*(?:bash|sh)\s*<\(\s*(?:curl|wget)"      # bash <(curl ...)
    r"|^\s*(?:curl|wget)[^\n|]{0,300}\|\s*(?:bash|sh)\b",  # curl ... | bash
    re.MULTILINE)


def _is_wrapper(path: str) -> bool:
    """判断脚本是不是"下载壳"（只有一行 curl|bash，真正的逻辑在远端）。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(16384)
    except OSError:
        return False
    if len(head) > 4096:
        return False          # 体积大的脚本基本不可能是纯壳
    for line in head.splitlines():
        st = line.strip()
        if st.startswith("#"):
            continue          # 注释里提到 curl|bash 不算
        if _WRAPPER_RE.search(line):
            return True
    return False


def _script_in(directory: str, rel_candidates: list[str]) -> str:
    for rel in rel_candidates:
        p = os.path.join(directory, rel)
        if os.path.isfile(p):
            return p
    return ""


def detect(kernel: str) -> dict:
    """返回该内核的全协议入口可用性。"""
    d = _dir_for(kernel)
    out = {"kernel": kernel, "install_dir": d, "script": "", "available": False,
           "state": "not_installed", "reason": "", "source": "local", "notes": []}

    if not d:
        out["state"] = "not_installed"
        out["reason"] = (f"本机未安装 {kernel}（找不到 {INSTALL_DIRS.get(kernel)}）；"
                         "需先运行该项目的安装脚本")
        return out

    if kernel == "mihomo":
        s = _script_in(d, ["src/conf/all.sh", "conf/all.sh"])
        if s and _is_wrapper(s):
            out["reason"] = f"{s} 是 curl 下载壳，不是本地脚本"
            return out
        out["script"] = s
        out["available"] = bool(s)
        if not s:
            out["state"] = "no_entry"
            out["reason"] = f"已安装但缺少全协议入口：{d} 下没有 src/conf/all.sh"
        else:
            out["state"] = "ready"
        return out

    if kernel == "sing-box":
        s = _script_in(d, ["sing-box.sh", "conf/batch.sh", "src/conf/batch.sh"])
        if s and _is_wrapper(s):
            out["reason"] = f"{s} 是 curl 下载壳，不是本地脚本"
            return out
        out["script"] = s
        out["available"] = bool(s)
        if not s:
            out["state"] = "no_entry"
            out["reason"] = f"已安装但缺少全协议入口：{d} 下没有 sing-box.sh / conf/batch.sh"
        else:
            out["state"] = "ready"
        return out

    if kernel == "xray":
        s = _script_in(d, ["conf/batch.sh"])
        if s and _is_wrapper(s):
            out["reason"] = f"{s} 是 curl 下载壳，不是本地脚本"
            return out
        if s:
            out["script"] = s
            out["available"] = True
            out["state"] = "ready"
            return out
        cached = os.path.join(SOURCE_CACHE, "xray", "conf", "batch.sh")
        if os.path.isfile(cached) and _is_wrapper(cached):
            out["reason"] = f"源码缓存里的 {cached} 是 curl 下载壳，拒绝执行"
            return out
        if os.path.isfile(cached):
            out["script"] = cached
            out["available"] = True
            out["state"] = "ready"
            out["source"] = "cache"
            out["notes"].append("使用源码缓存里的 conf/batch.sh（安装目录中不存在）")
            return out
        out["state"] = "no_entry"
        out["reason"] = ("已安装但缺少全协议入口：安装目录里没有 conf/batch.sh，"
                         "源码缓存也没有。需先执行「同步原项目源码」把脚本取到 "
                         f"{SOURCE_CACHE}/xray")
        return out

    if kernel == "hysteria2":
        cand = _script_in(d, ["hy2-panel-b.sh"])
        if cand:
            out["script"] = cand
            out["available"] = True
            out["notes"].append("HY2 只有单协议，且脚本是全交互菜单；不参与批量")
        else:
            wrapper = _script_in(d, ["hy2-panel.sh"])
            if wrapper:
                try:
                    with open(wrapper, "r", encoding="utf-8", errors="replace") as fh:
                        head = fh.read(400)
                except OSError:
                    head = ""
                if "curl" in head:
                    out["reason"] = "本机的 hy2-panel.sh 是 curl 下载壳，不是本地脚本"
        if not out["reason"]:
            out["reason"] = "HY2 没有可编排的全协议入口（单协议 + 纯交互）"
        out["available"] = False
        out["state"] = "no_entry" if d else "not_installed"
        return out

    out["reason"] = f"未知内核: {kernel}"
    return out


# --------------------------------------------------------------------------- 证书
def _certs_dir_for(cert: dict) -> tuple[str, list[str]]:
    """为某个证书建一个只含它的**持久**目录（软链），供原生脚本的扫描器命中。

    为什么不能用 /tmp：实测 Mihomo 会把 ``CERTS_DIR`` 里的**路径**写进生成的配置。
    如果那是临时目录、部署后删除，配置就会指向不存在的文件（重启即坏）。
    所以这里放在 PCC 自己的数据目录下，路径长期有效。

    仍然**不改动、不复制、不移动**原证书，只做软链。
    """
    crt = cert.get("cert_path") or ""
    key = cert.get("key_path") or ""
    domain = cert.get("domain") or ""
    if not (crt and key and domain):
        return "", []
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", domain)[:80] or "cert"
    d = os.path.join(CONFIG.data_dir, "certs", safe)
    notes = []
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        c1 = os.path.join(d, f"cert-{domain}.crt")
        k1 = os.path.join(d, f"key-{domain}.key")
        for link, target in ((c1, crt), (k1, key)):
            if os.path.islink(link) or os.path.exists(link):
                os.unlink(link)
            os.symlink(target, link)
        notes.append(f"证书目录 {d}（软链到原证书，未修改原件；持久路径，配置引用不会失效）")
        return d, notes
    except OSError as e:
        return "", [f"准备证书目录失败: {e}"]


# --------------------------------------------------------------------------- 规划
def plan(base_port: int, kernels: list[str], cert: dict | None,
         *, span: int = 400, occupied: set[int] | None = None,
         server_name: str = "") -> DeployPlan:
    """生成部署计划（纯计算 + 只读探测，不改变任何状态）。"""
    if not role.is_server():
        raise ApiError(403, "role_mismatch", "一键部署只能在 Server 角色下执行")
    try:
        base_port = int(base_port)
    except (TypeError, ValueError):
        raise ApiError(400, "bad_base_port", "基础端口必须是数字")
    if not (1 <= base_port <= 65535):
        raise ApiError(400, "bad_base_port", "基础端口必须在 1..65535")

    wanted = [k for k in (kernels or list(KERNELS)) if k in KERNELS]
    if not wanted:
        raise ApiError(400, "no_kernel", "至少选择一个内核")

    p = DeployPlan(base_port=base_port)
    p.cert = cert if cert else None

    from . import ports as portplan

    # 端口规划：每个内核按协议位申请连续块
    needs = []
    spec = {
        "xray": ["reality", "trojan", "ss2022", ("hysteria2", "udp"), "xhttp"],
        "mihomo": ["vmess", "trojan", "ss", "socks", ("hysteria2", "udp")],
        "sing-box": ["vless", "vmess", "trojan", "ss", ("hysteria2", "udp"),
                     ("tuic", "udp")],
        "hysteria2": [("hysteria2", "udp")],
    }
    for k in wanted:
        needs.append(portplan.KernelPortNeed(k, spec.get(k, ["default"])))
    try:
        pp = portplan.plan(base_port, needs, occupied=occupied or set(), span=span)
    except Exception as e:  # noqa: BLE001
        p.reason = f"端口规划失败: {type(e).__name__}: {e}"
        return p
    p.allocations = [
        {"kernel": a.kernel, "slot": a.slot, "port": a.port, "proto": a.proto}
        for a in pp.allocations
    ]
    if not pp.ok:
        p.reason = pp.reason or "端口规划失败"
        p.warnings.append(p.reason)
        return p

    spans: dict[str, list[int]] = {}
    for a in pp.allocations:
        spans.setdefault(a.kernel, []).append(a.port)

    cert_dir, cert_notes = ("", [])
    if cert:
        cert_dir, cert_notes = _certs_dir_for(cert)
        if not cert_dir:
            p.warnings.extend(cert_notes)

    for k in wanted:
        kp = KernelPlan(kernel=k)
        det = detect(k)
        kp.install_dir = det["install_dir"]
        kp.script = det["script"]
        kp.available = det["available"]
        kp.reason = det["reason"]
        kp.notes.extend(det.get("notes") or [])
        ports_k = sorted(spans.get(k) or [])
        if ports_k:
            kp.port_start = ports_k[0]
            kp.port_end = ports_k[-1]

        if cert:
            kp.cert_mode = "real"
            kp.cert_path = cert.get("cert_path", "")
            kp.key_path = cert.get("key_path", "")
            kp.cert_domain = cert.get("domain", "")

        if kp.available:
            _fill_command(kp, cert_dir, cert_notes)
        p.kernels.append(kp)

    # 汇总提示
    unavailable = [k for k in p.kernels if not k.available]
    for k in unavailable:
        p.warnings.append(f"{k.kernel}: {k.reason}")
    if not cert:
        p.warnings.append("未选择证书：依赖 TLS 的协议形态将不会生成（不会创建自签证书）")
    # 服务器标识（节点名前缀）：多台服务器用同一套脚本时靠它区分节点名，
    # 避免两台服务器的节点同名、导入同一客户端后互相覆盖。
    name = (server_name or "").strip()[:32]
    if name:
        for kp in p.kernels:
            if not kp.available:
                continue
            if kp.kernel == "xray":
                kp.env["X_SERVER_NAME"] = name
                kp.env["XRAY_SERVER_NAME"] = name
            elif kp.kernel == "sing-box":
                kp.env["SB_SERVER_NAME"] = name
            elif kp.kernel == "mihomo":
                kp.notes.append(
                    "mihomo 的全协议脚本当前不接受外部服务器标识，"
                    "节点名按『旗帜+hostname』生成；需要区分请事后在面板改名")
    p.ok = bool([k for k in p.kernels if k.available])
    if not p.ok:
        p.reason = "没有任何可执行的内核"
    return p


def _fill_command(kp: KernelPlan, cert_dir: str, cert_notes: list[str]) -> None:
    """把计划翻译成该内核原生脚本的实际 argv/env。"""
    k = kp.kernel
    if k == "mihomo":
        kp.argv = ["bash", kp.script, "--quick"]
        kp.env = {
            "SRV_ROOT": kp.install_dir,
            "INSTALL_DIR": kp.install_dir,
            "ALL_PORT_BASE": str(kp.port_start or 29360),
            "ALL_PORT_RANGE": str(max(10, (kp.port_end or kp.port_start or 29360)
                                      - (kp.port_start or 29360) + 1)),
            "ALL_CERT_MODE": "real" if kp.cert_mode == "real" else "none",
        }
        if cert_dir:
            kp.env["CERTS_DIR"] = cert_dir
            kp.env["CERT_DIR"] = cert_dir
            kp.notes.extend(cert_notes)
            kp.notes.append("通过 CERTS_DIR 精确指定证书（不改动原证书）")
        else:
            kp.notes.append("未注入证书目录：由 Mihomo 自己的扫描器选择（会事后核验）")
        return

    if k == "sing-box":
        kp.argv = ["bash", kp.script, "batch"]
        kp.stdin_data = "2\n0\n"
        kp.env = {
            "SB_NONINTERACTIVE": "1",
            "SB_NO_RELOAD": "1",
            "SB_ROOT": kp.install_dir,
            "SB_BATCH_PORT_START": str(kp.port_start or 31000),
            "SB_BATCH_PORT_END": str(kp.port_end or kp.port_start or 31000),
            "SB_BATCH_CERT": "real" if kp.cert_mode == "real" else "self",
        }
        kp.notes.append("注意：batch.sh 会重置 SB_BATCH_CERT_CRT/KEY/DOMAIN，"
                        "证书由它自己的扫描器挑选；PCC 部署后核验实际使用的证书")
        return

    if k == "xray":
        kp.argv = ["bash", kp.script, "--auto"]
        kp.env = {
            "X_BATCH": "1",
            "X_BATCH_NO_RELOAD": "1",
            "XRAY_BASE": kp.install_dir,
            "X_BATCH_PORT_START": str(kp.port_start or 30000),
            "X_BATCH_PORT_END": str(kp.port_end or kp.port_start or 30000),
            "X_BATCH_NGINX_PROMPT": "0",
        }
        if kp.cert_domain:
            kp.env["X_BATCH_DOMAIN"] = kp.cert_domain
        kp.notes.append("Xray 批量入口没有证书路径参数；域名经 X_BATCH_DOMAIN 传入，"
                        "证书由 x_cert_ensure 之后修正，PCC 部署后核验")
        if kp.script and kp.script.startswith(SOURCE_CACHE):
            kp.notes.append("脚本来自源码缓存而非安装目录")
        return


# --------------------------------------------------------------------------- 执行
def _run(argv: list[str], env: dict, cwd: str, timeout: int,
         stdin_data: str = "", log: Callable | None = None) -> dict:
    full_env = dict(os.environ)
    full_env.update({k: str(v) for k, v in env.items()})
    t0 = time.time()
    try:
        proc = subprocess.run(argv, cwd=cwd or None, env=full_env,
                              input=(stdin_data or None), text=True,
                              capture_output=True, timeout=timeout)
        return {"ok": proc.returncode == 0, "code": proc.returncode,
                "stdout": proc.stdout or "", "stderr": proc.stderr or "",
                "duration": time.time() - t0}
    except subprocess.TimeoutExpired as e:
        return {"ok": False, "code": None, "stdout": (e.stdout or "") if isinstance(e.stdout, str) else "",
                "stderr": "timeout", "duration": time.time() - t0}
    except OSError as e:
        return {"ok": False, "code": None, "stdout": "", "stderr": str(e),
                "duration": time.time() - t0}


def _validate(kernel: str, install_dir: str, timeout: int = 300) -> dict:
    """调用各内核自己的校验器（只读）。"""
    cmds = {
        "xray": ["xray", "run", "-test", "-confdir", os.path.join(install_dir, "conf")],
        "mihomo": [os.path.join(install_dir, "mihomo"), "-t", "-d",
                   os.path.join(install_dir, "conf")],
        "sing-box": ["bash", os.path.join(install_dir, "sing-box.sh"), "check"],
    }
    argv = cmds.get(kernel)
    if not argv:
        return {"cmd": "", "ok": None, "detail": "该内核没有可用的校验命令"}
    exe = argv[0]
    if os.path.sep in exe and not os.path.isfile(exe):
        return {"cmd": " ".join(argv), "ok": None, "detail": f"校验器不存在: {exe}"}
    r = _run(argv, {}, install_dir, timeout)
    return {"cmd": " ".join(argv), "ok": r["ok"], "detail": (r["stderr"] or r["stdout"])[-600:]}


def execute(p: DeployPlan, *, timeout: int | None = None,
            log: Callable | None = None) -> list[KernelResult]:
    """顺序执行计划。任一内核失败不影响其它内核。"""
    if not role.is_server():
        raise ApiError(403, "role_mismatch", "一键部署只能在 Server 角色下执行")
    results: list[KernelResult] = []
    for kp in p.kernels:
        r = KernelResult(kernel=kp.kernel)
        if not kp.available:
            r.stage = "skipped"
            r.message = kp.reason
            results.append(r)
            continue
        # 每次执行前复验端口（部署期间可能被占用）
        try:
            from . import ports as portplan
            for port in range(kp.port_start or 0, (kp.port_end or 0) + 1):
                if port and not portplan.tcp_udp_free(port):
                    r.stage = "precheck"
                    r.message = f"端口 {port} 在执行前已被占用，跳过该内核"
                    results.append(r)
                    break
            else:
                port = None
        except Exception:  # noqa: BLE001  端口复验失败不阻断，交给原生脚本
            pass
        if r.stage == "precheck":
            continue

        if log:
            log(f"{kp.kernel}: 执行 {kp.script}")
        run = _run(kp.argv, kp.env, os.path.dirname(kp.script) or kp.install_dir,
                   timeout or kp.timeout, kp.stdin_data, log)
        r.exit_code = run["code"]
        r.duration = run["duration"]
        r.stdout_tail = (run["stdout"] or "") + "\n" + (run["stderr"] or "")

        if not run["ok"]:
            r.stage = "run"
            r.message = f"原生脚本退出码 {run['code']}"
            results.append(r)
            continue

        if log:
            log(f"{kp.kernel}: 校验配置")
        val = _validate(kp.kernel, kp.install_dir)
        r.validation = val
        if val.get("ok") is False:
            r.stage = "validate"
            r.ok = False
            r.message = "生成成功但配置校验失败"
            results.append(r)
            continue

        r.ok = True
        r.stage = "done"
        r.message = "已部署并通过校验" if val.get("ok") else "已部署（该校验器不可用）"
        results.append(r)
    return results


# --------------------------------------------------------------------------- 结果核验
def used_certificates(install_dir: str) -> list[str]:
    """扫描生成出来的配置里引用的证书路径，用于核验实际使用了哪张证书。"""
    found: set[str] = set()
    patterns = (r'"?certificate_path"?\s*[:=]\s*"?([^",\n]+)',
                r'"?cert(or)?_path"?\s*[:=]\s*"?([^",\n]+)',
                r'certificate:\s*"?([^\n"]+)"?')
    for root, _dirs, files in os.walk(install_dir):
        for name in files:
            if not name.endswith((".json", ".yaml", ".yml")):
                continue
            path = os.path.join(root, name)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read(20000)
            except OSError:
                continue
            for pat in patterns:
                for m in re.finditer(pat, text):
                    v = (m.group(m.lastindex or 1) or "").strip()
                    if v.startswith("/") and v not in found:
                        found.add(v)
    return sorted(found)


def cleanup_temp(paths: list[str]) -> None:
    """只清理历史遗留的**临时**证书目录；持久目录（data_dir/certs）必须保留，
    因为生成的配置会引用它们。"""
    for p in paths:
        if p and os.path.isdir(p) and p.startswith("/tmp/pcc-certs-"):
            shutil.rmtree(p, ignore_errors=True)
