# -*- coding: utf-8 -*-
"""四内核客户端配置应用引擎：导入 → 校验 → 原子替换 → 回滚。"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

try:
    import yaml as _yaml  # type: ignore
except Exception:  # noqa: BLE001
    _yaml = None  # type: ignore


KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")


@dataclass
class ApplyResult:
    kernel: str
    ok: bool
    stage: str
    message: str
    backup_path: str = ""
    changed: list[str] = field(default_factory=list)
    validation: dict = field(default_factory=dict)
    rolled_back: bool = False


class CommandRunner(Protocol):
    def run(self, argv: list[str], timeout: int = 60) -> tuple[int, str, str]:
        ...


def redact(content: str) -> str:
    if not content:
        return content
    secret_key = r"(?:password|auth|pinsha256|obfs[-_]?password)"
    text = re.sub(
        r"^(\s*[A-Za-z0-9_.\-]*" + secret_key + r"[A-Za-z0-9_.\-]*\s*[:=]\s*).*$",
        r"\1***",
        content,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    text = re.sub(
        r'("[^"]*' + secret_key + r'[^"]*"\s*:\s*)"[^"]*"',
        r'\1"***"',
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r'("[^"]*' + secret_key + r'[^"]*"\s*:\s*)([^,\}\]\n]+)',
        r"\1***",
        text,
        flags=re.IGNORECASE,
    )
    return text


def _bin(info: dict, default: str) -> str:
    install_dir = info.get("install_dir") or ""
    cand = os.path.join(install_dir, "bin", default) if install_dir else ""
    if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
        return cand
    alt = {"xray": "xray", "mihomo": "mihomo",
           "sing-box": "sing-box", "hysteria2": "hysteria"}
    return alt.get(default, default)


def _is_dir_config(path: str) -> bool:
    if not path:
        return False
    if os.path.isdir(path):
        return True
    base = os.path.basename(path)
    return "." not in base


def _runtime_config_dir(kernel: str, info: dict) -> str:
    """从 systemd 单元推导内核**真正**使用的配置目录/文件。

    背景（实测）：mihomo-client 实际是 `-d /root/catmi/mihomo-client/conf`，
    xray 实际是 `-config .../runtime/xray-client.json`；
    而早期常量里的路径写成了 `.../mihomo-client/config.yaml`、`.../config/`，
    于是"同步成功"但内核根本没读到 —— 属于假成功，必须拦下来。
    """
    import re
    import subprocess
    unit = (info.get("unit") or "").strip()
    if not unit:
        return ""
    try:
        out = subprocess.run(["systemctl", "cat", unit], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    line = next((l for l in out.stdout.splitlines() if l.startswith("ExecStart=")), "")
    if not line:
        return ""
    toks = line.split()
    for i, tok in enumerate(toks):
        for flag in ("-d", "-D", "-C", "-config", "-c", "--config", "-confdir"):
            if tok == flag and i + 1 < len(toks):
                return toks[i + 1]
            if tok.startswith(flag + "="):
                return tok.split("=", 1)[1]
    return ""


def _is_under(path: str, parent: str) -> bool:
    try:
        path = os.path.abspath(path)
        parent = os.path.abspath(parent)
        return path == parent or path.startswith(parent.rstrip("/") + "/")
    except (OSError, ValueError):
        return False


def _target_file(kernel: str, info: dict) -> str:
    cfg = info.get("config") or ""
    if _is_dir_config(cfg):
        name = "config.json" if kernel in ("xray", "sing-box") else "config.yaml"
        return os.path.join(cfg, name)
    return cfg


def _parse_yaml(text: str):
    if _yaml is not None:
        try:
            doc = _yaml.safe_load(text)
        except Exception:  # noqa: BLE001
            return None
        if doc is None:
            return {}
        return doc if isinstance(doc, dict) else None
    out = {}
    for line in (text or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace():
            continue
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        k = k.strip()
        v = v.strip()
        if k:
            out[k] = v
    return out


def _parse_json(text: str):
    try:
        doc = json.loads(text)
    except Exception:  # noqa: BLE001
        return None
    return doc if isinstance(doc, dict) else None


def _format_validate(kernel: str, content: str, fmt: str) -> str:
    text = content or ""
    if not text.strip():
        return "内容为空"
    if kernel in ("xray", "sing-box"):
        if _parse_json(text) is None:
            return "不是合法 JSON"
        return ""
    if _parse_yaml(text) is None:
        return "不是合法 YAML"
    return ""


def _split_hy2(content: str):
    mihomo_lines = []
    hysteria_lines = []
    in_proxies = False
    for line in content.splitlines():
        if line and not line[0].isspace() and line.strip() and not line.lstrip().startswith("#"):
            key = line.split(":", 1)[0].strip() if ":" in line else ""
            in_proxies = (key == "proxies")
        if in_proxies:
            mihomo_lines.append(line)
        else:
            hysteria_lines.append(line)
    mihomo_content = "\n".join(mihomo_lines).strip()
    if not mihomo_content:
        mihomo_content = "proxies: []"
    hysteria_content = "\n".join(hysteria_lines).strip()
    return mihomo_content + "\n", hysteria_content + "\n"


def _hy2_static_validate(content: str):
    if "hysteria2://" in content:
        return False, "需要完整 client.yaml，不能直接应用 URI"
    doc = _parse_yaml(content)
    if not isinstance(doc, dict):
        return False, "YAML 解析失败"
    if "server" not in doc or not str(doc.get("server") or "").strip():
        return False, "缺少必需字段 server"
    if "auth" not in doc or not str(doc.get("auth") or "").strip():
        return False, "缺少必需字段 auth"
    server = str(doc.get("server") or "").strip()
    if ":" not in server:
        return False, "server 端口格式非法（应为 host:port 或 host:start-end）"
    host, _, portpart = server.rpartition(":")
    if not host:
        return False, "server 主机为空"
    if "-" in portpart:
        a, _, b = portpart.partition("-")
        if not (a.isdigit() and b.isdigit()):
            return False, "server 端口范围非法"
    else:
        if not portpart.isdigit():
            return False, "server 端口非法"
    text = content
    if "sni" not in text.lower() and "ech" not in text.lower():
        return False, "缺少 tls.sni 或 tls.ech"
    return True, "ok"


class ClientApplier:
    def __init__(self, runner: CommandRunner, paths: dict[str, dict], *,
                 backup_root: str, dry_run: bool = False, wait_seconds: float = 0):
        self.runner = runner
        self.paths = paths or {}
        self.backup_root = backup_root
        self.dry_run = dry_run
        self.wait_seconds = wait_seconds

    def validate(self, kernel: str, content: str, *, fmt: str = "",
                 dry_run=None) -> ApplyResult:
        return self._validate(kernel, content, fmt=fmt)

    def apply(self, kernel: str, content: str, *, fmt: str = "",
              dry_run=None) -> ApplyResult:
        use_dry = self.dry_run if dry_run is None else bool(dry_run)
        if use_dry:
            return self._validate(kernel, content, fmt=fmt)
        return self._apply(kernel, content, fmt=fmt)

    def rollback(self, kernel: str) -> ApplyResult:
        return self._rollback(kernel, backup_path="", restart=True)

    def _validate(self, kernel: str, content: str, *, fmt: str = "") -> ApplyResult:
        if kernel not in KERNELS:
            return ApplyResult(kernel=kernel, ok=False, stage="validate",
                               message=f"未知内核: {kernel}")
        info = self.paths.get(kernel) or {}
        if kernel == "hysteria2" and "hysteria2://" in (content or ""):
            return ApplyResult(kernel=kernel, ok=False, stage="validate",
                               message="需要完整 client.yaml，不能直接应用 URI",
                               validation={"cmd": "", "ok": False,
                                           "detail": "需要完整 client.yaml，不能直接应用 URI"})
        fmt_err = _format_validate(kernel, content, fmt)
        if fmt_err:
            return ApplyResult(kernel=kernel, ok=False, stage="validate",
                               message=fmt_err,
                               validation={"cmd": "", "ok": False, "detail": fmt_err})
        if kernel == "hysteria2":
            ok, reason = _hy2_static_validate(content)
            detail = "内核不支持 --check，仅做静态校验"
            if not ok:
                detail = f"{detail}: {reason}"
            validation = {"cmd": "static", "ok": ok, "detail": detail}
            if not ok:
                return ApplyResult(kernel=kernel, ok=False, stage="validate",
                                   message=reason, validation=validation)
            return ApplyResult(kernel=kernel, ok=True, stage="validate",
                               message="静态校验通过", validation=validation)
        target = _target_file(kernel, info)
        # 防呆：目标路径必须落在这个内核**真正**读取的配置目录里，
        # 否则写入会被内核忽略（假成功），宁可失败也不静默写错地方。
        real = _runtime_config_dir(kernel, info)
        if real:
            real_parent = real if os.path.isdir(real) else os.path.dirname(real)
            if not _is_under(target, real_parent):
                return ApplyResult(
                    kernel=kernel, ok=False, stage="preflight",
                    message=(f"写入路径与内核实际配置目录不一致，已阻止："
                             f"目标 {target}，内核实际读取 {real}。"
                             "该内核的导入需要接入它自己的生成器（xbd / client.sh），"
                             "PCC 不会绕过它直接写原始配置。"),
                    validation={"cmd": "preflight", "ok": False,
                                "detail": f"target={target} runtime={real}"})
        parent = os.path.dirname(os.path.abspath(target))
        os.makedirs(parent, exist_ok=True)
        tmp = os.path.join(parent, f".pcc-tmp-{uuid.uuid4().hex}")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(content)
            ok, detail, cmd = self._native_validate(kernel, info, tmp, content)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        validation = {"cmd": cmd, "ok": ok, "detail": detail}
        if not ok:
            return ApplyResult(kernel=kernel, ok=False, stage="validate",
                               message=detail or "校验失败", validation=validation)
        return ApplyResult(kernel=kernel, ok=True, stage="validate",
                           message="校验通过", validation=validation)

    def _native_validate(self, kernel, info, tmp_path, content):
        binname = {"xray": "xray", "mihomo": "mihomo",
                   "sing-box": "sing-box"}.get(kernel, kernel)
        binary = _bin(info, binname)
        cfg = info.get("config") or ""
        if kernel == "xray":
            if _is_dir_config(cfg):
                argv = [binary, "run", "-test", "-confdir", cfg]
            else:
                argv = [binary, "run", "-test", "-c", tmp_path]
        elif kernel == "mihomo":
            confdir = cfg if _is_dir_config(cfg) else os.path.dirname(cfg) or "."
            argv = [binary, "-t", "-d", confdir]
        elif kernel == "sing-box":
            argv = [binary, "check", "-c", tmp_path]
        else:
            argv = []
        if not argv:
            return True, "ok", ""
        rc, out, err = self.runner.run(argv, timeout=60)
        detail = (err or out or "").strip()
        if not detail:
            detail = "ok" if rc == 0 else "校验失败"
        return rc == 0, detail, " ".join(argv)

    def _apply(self, kernel: str, content: str, *, fmt: str = "") -> ApplyResult:
        if kernel not in KERNELS:
            return ApplyResult(kernel=kernel, ok=False, stage="validate",
                               message=f"未知内核: {kernel}")
        info = self.paths.get(kernel) or {}
        if kernel == "hysteria2" and "hysteria2://" in (content or ""):
            return ApplyResult(kernel=kernel, ok=False, stage="validate",
                               message="需要完整 client.yaml，不能直接应用 URI",
                               validation={"cmd": "", "ok": False,
                                           "detail": "需要完整 client.yaml，不能直接应用 URI"})
        fmt_err = _format_validate(kernel, content, fmt)
        if fmt_err:
            return ApplyResult(kernel=kernel, ok=False, stage="validate",
                               message=fmt_err,
                               validation={"cmd": "", "ok": False, "detail": fmt_err})
        if kernel == "hysteria2":
            ok, reason = _hy2_static_validate(content)
            detail = "内核不支持 --check，仅做静态校验"
            if not ok:
                detail = f"{detail}: {reason}"
            validation = {"cmd": "static", "ok": ok, "detail": detail}
            if not ok:
                return ApplyResult(kernel=kernel, ok=False, stage="validate",
                                   message=reason, validation=validation)
        else:
            validation = None

        target = _target_file(kernel, info)
        # 防呆：目标路径必须落在这个内核**真正**读取的配置目录里，
        # 否则写入会被内核忽略（假成功），宁可失败也不静默写错地方。
        real = _runtime_config_dir(kernel, info)
        if real:
            real_parent = real if os.path.isdir(real) else os.path.dirname(real)
            if not _is_under(target, real_parent):
                return ApplyResult(
                    kernel=kernel, ok=False, stage="preflight",
                    message=(f"写入路径与内核实际配置目录不一致，已阻止："
                             f"目标 {target}，内核实际读取 {real}。"
                             "该内核的导入需要接入它自己的生成器（xbd / client.sh），"
                             "PCC 不会绕过它直接写原始配置。"),
                    validation={"cmd": "preflight", "ok": False,
                                "detail": f"target={target} runtime={real}"})
        parent = os.path.dirname(os.path.abspath(target))
        os.makedirs(parent, exist_ok=True)

        tmp = os.path.join(parent, f".pcc-tmp-{uuid.uuid4().hex}")
        backup_path = ""
        changed = [target]
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(content)
            if kernel != "hysteria2":
                ok, detail, cmd = self._native_validate(kernel, info, tmp, content)
                validation = {"cmd": cmd, "ok": ok, "detail": detail}
                if not ok:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    return ApplyResult(kernel=kernel, ok=False, stage="validate",
                                       message=detail or "校验失败",
                                       validation=validation)
            if os.path.exists(target):
                os.makedirs(self.backup_root, exist_ok=True)
                kernel_backup_dir = os.path.join(self.backup_root, kernel.replace("/", "_"))
                os.makedirs(kernel_backup_dir, exist_ok=True)
                ts = time.strftime("%Y%m%dT%H%M%S")
                backup_path = os.path.join(
                    kernel_backup_dir, f"{ts}-{os.path.basename(target)}")
                shutil.copyfile(target, backup_path)
                os.chmod(backup_path, 0o600)
            if kernel == "hysteria2":
                nodes_dir = info.get("nodes_dir") or os.path.join(
                    info.get("install_dir") or parent, "nodes")
                os.makedirs(nodes_dir, exist_ok=True)
                mihomo_content, hysteria_content = _split_hy2(content)
                node_name = "pcc-import"
                mihomo_path = os.path.join(nodes_dir, f"{node_name}.mihomo.yaml")
                hysteria_path = os.path.join(nodes_dir, f"{node_name}.hysteria.yaml")
                with open(mihomo_path, "w", encoding="utf-8") as f:
                    f.write(mihomo_content)
                with open(hysteria_path, "w", encoding="utf-8") as f:
                    f.write(hysteria_content)
                tmp = os.path.join(parent, f".pcc-tmp-{uuid.uuid4().hex}")
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(hysteria_content)
                changed = [target, mihomo_path, hysteria_path]
            os.replace(tmp, target)
            tmp = ""
        except Exception as e:  # noqa: BLE001
            try:
                if tmp and os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return ApplyResult(kernel=kernel, ok=False, stage="write",
                               message=f"{type(e).__name__}: {e}",
                               validation=validation or {},
                               backup_path=backup_path)
        tmp = ""

        unit = info.get("unit") or ""
        if unit:
            rc, out, err = self.runner.run(
                ["systemctl", "restart", unit], timeout=60)
            if rc != 0:
                rb = self._rollback(kernel, backup_path=backup_path, restart=True)
                return ApplyResult(kernel=kernel, ok=False, stage="rollback",
                                   message=(err or out or "重启失败"),
                                   backup_path=backup_path, changed=changed,
                                   validation=validation or {},
                                   rolled_back=rb.rolled_back)
            if self.wait_seconds:
                time.sleep(self.wait_seconds)
            rc2, out2, err2 = self.runner.run(
                ["systemctl", "is-active", unit], timeout=60)
            if rc2 != 0 or "active" not in (out2 or ""):
                rb = self._rollback(kernel, backup_path=backup_path, restart=True)
                return ApplyResult(kernel=kernel, ok=False, stage="rollback",
                                   message=(err2 or out2 or "服务未 active"),
                                   backup_path=backup_path, changed=changed,
                                   validation=validation or {},
                                   rolled_back=rb.rolled_back)
        return ApplyResult(kernel=kernel, ok=True, stage="done",
                           message="应用成功",
                           backup_path=backup_path, changed=changed,
                           validation=validation or {})

    def _rollback(self, kernel, backup_path="", restart=True) -> ApplyResult:
        info = self.paths.get(kernel) or {}
        target = _target_file(kernel, info)
        bp = backup_path
        if not bp:
            kernel_backup_dir = os.path.join(self.backup_root, kernel.replace("/", "_"))
            if os.path.isdir(kernel_backup_dir):
                cands = sorted(
                    (os.path.join(kernel_backup_dir, n)
                     for n in os.listdir(kernel_backup_dir)),
                    key=lambda p: os.path.getmtime(p), reverse=True)
                if cands:
                    bp = cands[0]
        restored = False
        if bp and os.path.exists(bp):
            parent = os.path.dirname(os.path.abspath(target))
            os.makedirs(parent, exist_ok=True)
            tmp = os.path.join(parent, f".pcc-tmp-{uuid.uuid4().hex}")
            try:
                shutil.copyfile(bp, tmp)
                os.replace(tmp, target)
                restored = True
            except Exception:  # noqa: BLE001
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        unit = info.get("unit") or ""
        if restart and unit:
            try:
                self.runner.run(["systemctl", "restart", unit], timeout=60)
            except Exception:  # noqa: BLE001
                pass
        return ApplyResult(kernel=kernel, ok=restored, stage="rollback",
                           message="已回滚" if restored else "无备份可回滚",
                           backup_path=bp, rolled_back=restored)
