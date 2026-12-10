"""内核卸载编排（`core.uninstall.*` 的唯一实现）。

背景（2026-12-07 用户决策）：卸载**不再提供"保留客户端文件 / 保留节点文件"
选项**。用户原话：
    "删除这个选项，不要去保留什么客户端的文件……我的服务都没了，客户端也
     连不上，保留它干什么？"
所以这里的语义只有一种：**彻底删除**（内核 + 服务单元 + 配置 + 内核自己的
证书 + 生成的客户端产物）。

为什么需要 PCC 这一层：
  * 四个内核的原生卸载器口径不一致 —— xray 的 `--keep-data`、mihomo 的菜单
    1/2 档、sing-box 客户端的 `[y/N] 是否删目录`、hy2 的"保留面板与内核二进制"
    都会**故意留东西**。这些"保留"有的必要（公共分享服务、外部证书），有的
    纯属鸡肋（服务都没了还留着 conf/out/节点）。
  * 只有 hy2 会在 /tmp 打备份；mihomo / sing-box 完全不备份。PCC 统一在
    `/root/pcc-uninstall-backup-<ts>/` 打一份**重建真正用得上**的配置 + 证书包
    （默认不保留在系统目录里，但备份里一定有，并给出恢复命令）。

边界（与"PCC 不自己生成/修改配置"一致）：
  * 删除动作**仍然调用内核自己的卸载入口**（xray/mihomo/sing-box/hy2）；
  * 内核脚本跑完后，PCC 只清**本文件逐条列出的**残留，并把每一项写进任务
    结果 `pcc_cleanup[]`。绝不 `rm -rf` 一个没列出来的路径，也不扫全表。
  * 脚本退出码非 0（用户取消 / 前置校验失败）时**不做任何追加清理**，避免
    "用户取消了，PCC 却接着删"。
  * 脚本不存在（半删状态）时走 fallback：按同一份显式清单收干净，并在结果里
    说明"内核卸载脚本缺失，以下由 PCC 清理"。
"""
from __future__ import annotations

import errno
import glob
import json
import os
import shutil
import tarfile
import time

from . import proc

#: 系统路径前缀。生产环境为空；单元测试把它指到临时目录，避免碰真实系统。
SYSTEM_ROOT = ""

#: 备份根目录（需求指定：/root/pcc-uninstall-backup-<ts>/）。
BACKUP_ROOT = "/root"
BACKUP_PREFIX = "pcc-uninstall-backup-"

#: 四个内核统一的一句话文案（清单、UI、任务结果共用同一份，避免三处漂移）。
UNINSTALL_NOTE = ("卸载会删除内核程序、服务单元、配置、证书和生成的客户端配置；"
                  "会先自动打包备份到 /root/pcc-uninstall-backup-<ts>/。")

#: 每个 (内核, 角色) 的卸载配方。
#:
#: 字段：
#:   label          给人看的内核名
#:   install_dir    探测不到时的兜底安装目录
#:   scripts        内核自己的卸载入口（按顺序在安装目录里找）
#:   args           传给入口的参数（**不再有 --keep-data / --keep-nodes**）
#:   stdin          入口是菜单时喂进去的按键（只有脚本自己文档化的路径）
#:   env            需要传给脚本的环境变量（值里的 {install_dir} 会替换）
#:   units          本内核的 systemd 单元（精确名字，不用通配）
#:   config_items   相对安装目录的"配置/产物"目录（备份用，不删二进制）
#:   certs          相对安装目录父目录的证书目录（备份用）
#:   abs_backup     绝对路径备份项（/etc/hysteria 这类）
#:   abs_extra      内核脚本不删、但属于本内核的绝对路径（PCC 追加清理）
#:   unit_backups   内核脚本会留下的单元备份文件（PCC 一并清掉）
#:   keep           真正不能删的东西（别人的/共用的），写进影响预览
KERNELS: dict[tuple[str, str], dict] = {
    ("xray", "server"): {
        "label": "Xray 服务端",
        "install_dir": "/root/catmi/xray",
        "scripts": ["uninstall_xray.sh"],
        "args": ["--yes"],                 # 不带 --keep-data：连 conf/out 一起删
        "stdin": None,
        "env": {"XRAY_BASE": "{install_dir}", "XRAY_SERVICE": "xrayls"},
        "units": ["xrayls.service"],
        "config_items": ["conf", "out", "share", "share-state", ".panel",
                         "install_info.env", "config.json"],
        "certs": ["certs"],
        "abs_backup": [],
        "abs_extra": ["/etc/xrayls", "/usr/local/bin/xrayls"],
        "unit_backups": ["{parent}/xrayls.service.uninstall-bak"],
        "keep": [
            "只被引用、不属于本内核的证书（/root/catmi/certs、/etc/letsencrypt、"
            "Cloudflare Origin CA）—— 已打包进备份，原文件不动",
            "nginx 站点文件本身（只摘带 xray-core 标记的 location 段）",
            "同目录下的其它内核、备份与用户文件",
            "公共分享服务 proxy-share-service 及其记录（M/SB/X 共用）",
            "本次自动备份 /root/pcc-uninstall-backup-<ts>/",
        ],
    },
    ("xray", "client"): {
        "label": "Xray 客户端",
        "install_dir": "/opt/xray-browser-dialer",
        "scripts": ["uninstall-xray-client.sh", "Client/uninstall-xray-client.sh"],
        "args": ["--yes"],                 # 不带 --keep-nodes：节点配置一起删
        "stdin": None,
        "env": {"XBD_PREFIX": "{install_dir}"},
        "units": ["xray-client.service", "xbd-share.service",
                  "chromium-browser-dialer.service", "browser-dialer-panel.service",
                  "browser-dialer-health.service", "browser-dialer-health.timer"],
        "config_items": ["nodes", "config", "lib", "bin", "VERSION"],
        "certs": ["certs"],
        "abs_backup": [],
        "abs_extra": ["/usr/local/bin/xbd", "/etc/profile.d/proxy.sh",
                      "/var/lib/xbd-proxy",
                      "/etc/systemd/system/docker.service.d/http-proxy.conf"],
        "unit_backups": [],
        "keep": [
            "/etc/xray、/usr/local/etc/xray、/usr/local/share/xray",
            "/usr/local/bin/xray（系统 Xray 二进制）",
            "xray.service、xrayls.service（系统自带 / 服务端那套）",
            "mihomo 及其配置、其它用户服务",
            "防火墙默认策略与路由表",
            "本次自动备份 /root/pcc-uninstall-backup-<ts>/",
        ],
    },
    ("mihomo", "server"): {
        "label": "Mihomo 服务端",
        "install_dir": "/root/catmi/mihomo",
        "scripts": ["src/server.sh", "server.sh"],
        "args": ["uninstall"],
        "stdin": "3\nDELETE\n",            # 3 = 彻底删除；DELETE = 脚本自己的确认词
        "env": {"SRV_ROOT": "{install_dir}"},
        "units": ["mihomo.service", "mihomo-share.service"],
        "config_items": ["conf", "out", "share", "settings.env", ".secret",
                         ".fw-ports", "cdn_bindings.tsv"],
        "certs": ["certs"],
        "abs_backup": [],
        "abs_extra": [],
        "unit_backups": [],
        "keep": [
            "公共基础服务 proxy-share-service（M/SB/X 共用，删了会断另外两个内核的链接）",
            "本机其它 mihomo 实例（unit 归属校验不通过就不碰）",
            "只被引用、不属于本内核的证书 —— 已打包进备份，原文件不动",
            "防火墙默认策略、路由表、ssh/系统端口",
            "本次自动备份 /root/pcc-uninstall-backup-<ts>/",
        ],
    },
    ("mihomo", "client"): {
        "label": "Mihomo 客户端",
        "install_dir": "/root/catmi/mihomo-client",
        "scripts": ["src/client.sh", "client.sh"],
        "args": ["uninstall"],
        "stdin": "2\nDELETE\n",            # 2 = 彻底删除；DELETE = 确认词
        "env": {"CLI_ROOT": "{install_dir}"},
        "units": ["mihomo-client.service", "mihomo-client-share.service"],
        "config_items": ["conf", "out", "nodes", "share", "settings.env", ".secret",
                         ".fw-ports"],
        "certs": ["certs"],
        "abs_backup": [],
        "abs_extra": [],
        "unit_backups": [],
        "keep": [
            "本机其它 mihomo 实例、公共分享服务 proxy-share-service",
            "只被引用、不属于本内核的证书 —— 已打包进备份，原文件不动",
            "防火墙默认策略与路由表",
            "本次自动备份 /root/pcc-uninstall-backup-<ts>/",
        ],
    },
    ("sing-box", "server"): {
        "label": "Sing-box 服务端",
        "install_dir": "/root/catmi/sing-box",
        "scripts": ["conf/uninstall.sh", "src/conf/uninstall.sh"],
        # 必须带 --force 才会调用 do_uninstall（脚本末尾无论如何都会进 menu()）。
        # 但 --force 只赋值不读：确认、防火墙、CDN、删目录四问一个都少不了。
        "args": ["--force"],
        # 依次回答：yes 确认 / y 清防火墙 / y 清 CDN / y 删目录。
        # 备注：上游 `--force` 只赋值不读（FORCE 从未使用）、`--wipe` 完全没实现，
        # 所以只能喂 stdin；这是脚本自己文档化的 yes 确认，不是 PCC 猜的。
        "stdin": "yes\ny\ny\ny\n",
        "env": {"SB_ROOT": "{install_dir}"},
        "units": ["sing-box.service", "sing-box-share.service"],
        # 不含 backup/：那是历史归档，可能几十 MB，备份包只收重建要用的
        "config_items": ["config", "conf", "out", "cert", ".fw-ports"],
        "certs": ["certs"],
        "abs_backup": [],
        "abs_extra": [],
        "unit_backups": [],
        "keep": [
            "公共基础服务 proxy-share-service 及其数据（M/SB/X 共用）",
            "只被引用、不属于本内核的外部证书（/etc/letsencrypt、CF Origin CA）"
            " —— 已打包进备份，原文件不动",
            "systemd 上的其它服务（xray / caddy / nginx / docker 等）",
            "/usr/local/bin/sb-client 若与本机无关则不动",
            "本次自动备份 /root/pcc-uninstall-backup-<ts>/",
        ],
    },
    ("sing-box", "client"): {
        "label": "Sing-box 客户端",
        "install_dir": "/opt/sb-client",
        "scripts": ["client.sh", "src/client/client.sh", "src/client.sh"],
        "args": ["uninstall"],
        "stdin": "yes\ny\n",               # yes = 确认；y = 连目录一起删
        "env": {"CLIENT_ROOT": "{install_dir}"},
        "units": ["sb-client.service", "sb-client-adhoc.service"],
        "config_items": ["conf", "nodes", "core", "share-state", "ui"],
        "certs": ["certs"],
        "abs_backup": [],
        "abs_extra": ["/usr/local/bin/sb-client", "/etc/sb-client.env"],
        "unit_backups": [],
        "keep": [
            "本机其它服务（xray / mihomo / docker 等）与其它代理目录",
            "只被引用、不属于本内核的证书 —— 已打包进备份，原文件不动",
            "本次自动备份 /root/pcc-uninstall-backup-<ts>/",
        ],
    },
    ("hysteria2", "server"): {
        "label": "Hysteria2 服务端",
        "install_dir": "/root/catmi/hy2",
        "scripts": ["hy2-panel-b.sh"],
        "args": [],
        # 主菜单 4) 系统与内核 → 4) 卸载全部 → y；再回主菜单按 0 退出。
        "stdin": "4\n4\ny\n\n0\n",
        "env": {"INSTALL_DIR": "{install_dir}", "TERM": "xterm"},
        "units": ["hysteria-server.service", "hysteria-server@.service",
                  "hysteria-client.service", "hysteria-relayclient.service"],
        "config_items": ["nodes", "out", "certmeta"],
        "certs": ["certmeta"],
        "abs_backup": ["/etc/hysteria"],
        # 上游只停不禁删这些单元、也不删内核二进制/面板/客户端目录 —— 全部由
        # PCC 逐条追加清理（见 impact 与本文件 abs_extra）。
        "abs_extra": ["/usr/local/bin/hysteria", "/root/catmi/hy2_client",
                      "/etc/hysteria"],
        "unit_backups": [],
        "keep": [
            "外部 nginx / Cloudflare Origin CA 证书（本内核只引用过路径）",
            "公共分享服务 proxy-share-service（M/SB/X 共用）",
            "其它内核与 systemd 服务",
            "上游自己打到 /tmp/hysteria-uninstall-bak/ 的备份（PCC 会再收进"
            " /root 备份包，/tmp 这份原样保留）",
            "本次自动备份 /root/pcc-uninstall-backup-<ts>/",
        ],
    },
}

#: HY2 实例单元是模板展开的（hysteria-server@<节点>.service），单独处理。
HY2_INSTANCE_GLOB = "hysteria-server@*.service"


# --------------------------------------------------------------------------- 小工具
def _sys(path: str) -> str:
    """系统路径 → 测试可重定向的路径。"""
    if not SYSTEM_ROOT:
        return path
    return os.path.join(SYSTEM_ROOT, path.lstrip("/"))


def _truth(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _run(argv: list[str], log_cb, timeout: int = 900,
         env_extra: dict | None = None, stdin_data: str | None = None) -> dict:
    return proc.run_stream(argv, log_cb, timeout=timeout, env_extra=env_extra,
                           stdin_data=stdin_data)


def _capture(argv: list[str], timeout: int = 20) -> tuple[int, str]:
    return proc.capture(argv, timeout=timeout)


#: PCC 的 unit 用 `ReadWritePaths=` 给内核安装器开的目录（install.sh 会预先创建）。
#: 沙箱内能清空里面的内容，但**删不掉目录本身**：它的父目录 /etc 仍是只读，
#: rmdir 会 EROFS/EACCES（目录是 bind mount 时是 EBUSY）。这不是卸载失败。
#: Argo（隧道）的两个目录也在同一张表里：PCC 的 unit 现在会为它们开 ReadWritePaths，
#: 沙箱内同样删不掉目录本身（R1 真机 2026-12-10 加）。
SANDBOX_KERNEL_DIRS = ("/etc/hysteria", "/etc/mihomo", "/etc/sing-box",
                       "/etc/argo", "/var/lib/argo")


def _empty_bind_mount(path: str) -> bool:
    """空目录，且是 PCC 沙箱开的可写目录（或确实是挂载点）→ 只能保留外壳。"""
    try:
        if not (os.path.isdir(path) and not os.listdir(path)):
            return False
        real = os.path.realpath(path)
        if real in {os.path.realpath(p) for p in SANDBOX_KERNEL_DIRS}:
            return True
        return bool(os.path.ismount(path))
    except OSError:
        return False


def _remove_path(path: str) -> str:
    """删一个**明确列出**的路径。返回 removed / already_gone / kept_mountpoint / failed。"""
    try:
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)
            return "removed"
        if os.path.isdir(path):
            try:
                shutil.rmtree(path)
            except OSError as e:
                if e.errno in (errno.EBUSY, errno.EROFS, errno.EACCES) \
                        and _empty_bind_mount(path):
                    return "kept_mountpoint"
                raise
            return "removed"
        return "already_gone"
    except Exception:                       # noqa: BLE001 - 交给调用方逐条报告
        return "failed"


def _service_name(unit: str) -> str:
    return unit[:-8] if unit.endswith(".service") else unit


def _stop_units(units: list[str], log_cb) -> list[dict]:
    """删单元文件**之前**先停服务。

    为什么必须做：`systemctl disable/store` 不会因为单元文件被删就结束正在跑的
    进程。RN 真机实测：uninstall 只删了 /etc/systemd/system/mihomo.service，
    mihomo/xrayls 进程仍在跑（systemd 里显示 `not-found active running`），
    并继续占用端口 —— 用户以为卸干净了，实际内核还在。
    """
    out: list[dict] = []
    for unit in units:
        name = _service_name(unit)
        for action in ("stop", "disable"):
            code, _out = _capture(["systemctl", action, name], timeout=20)
            if action == "stop" and code != 0:
                # 单元可能本来就没在跑（inactive / not-found）：不算失败
                continue
            if action == "disable" and code != 0:
                continue
            out.append({"unit": name, "action": action})
    if out:
        log_cb("meta", "先停服务再删单元：" + ", ".join(
            f"{i['action']} {i['unit']}" for i in out))
    return out


def _remove_unit(unit: str) -> list[dict]:
    """移除单元文件与残留 wants 链接（不碰别的单元）。"""
    out: list[dict] = []
    name = unit if unit.endswith(".service") else unit + ".service"
    for d in ("/etc/systemd/system/multi-user.target.wants",
              "/etc/systemd/system/timers.target.wants",
              "/etc/systemd/system/sockets.target.wants"):
        link = _sys(os.path.join(d, name))
        if os.path.islink(link) or os.path.exists(link):
            out.append({"path": link, "result": _remove_path(link),
                        "note": "单元 wants 链接"})
    path = _sys(os.path.join("/etc/systemd/system", name))
    out.append({"path": path, "result": _remove_path(path),
                "note": "systemd 单元文件"})
    return out


def _failed_units() -> list[str]:
    code, out = _capture(["systemctl", "list-units", "--failed",
                          "--no-legend", "--plain"], timeout=20)
    if code != 0:
        return []
    names = []
    for line in (out or "").splitlines():
        parts = line.split()
        if parts and parts[0].endswith(".service"):
            names.append(parts[0].lstrip("●*").strip())
    return names


def _unit_files() -> set[str]:
    code, out = _capture(["systemctl", "list-unit-files", "--no-legend"], timeout=20)
    if code != 0:
        return set()
    names = set()
    for line in (out or "").splitlines():
        parts = line.split()
        if parts:
            names.add(parts[0])
    return names


def _pathspec(spec: dict, install_dir: str) -> dict:
    base = os.path.dirname(install_dir.rstrip("/")) if install_dir else "/root/catmi"
    return {
        "install_dir": install_dir,
        "parent": base,
        "env": {k: v.format(install_dir=install_dir) for k, v in
                (spec.get("env") or {}).items()},
        "unit_backups": [p.format(parent=base) for p in spec.get("unit_backups") or []],
    }


def _find_script(spec: dict, install_dir: str) -> str:
    for rel in spec.get("scripts") or []:
        if not rel:
            continue
        path = os.path.join(install_dir, rel) if install_dir else ""
        if path and os.path.isfile(path):
            return path
    return ""


def _paths(project_id: str, role: str) -> dict:
    """复用探测层的真实路径；探测失败时退回清单兜底。"""
    try:
        from . import builtins as _bi
        got = _bi._paths(project_id, role) or {}
    except Exception:                       # noqa: BLE001 - 探测失败也要能卸
        got = {}
    return {
        "install_dir": str(got.get("install_dir") or "").rstrip("/"),
        "config_path": str(got.get("config_path") or "").rstrip("/"),
        "service": str(got.get("service") or ""),
    }


# --------------------------------------------------------------------------- 备份
def _backup_items(pid: str, role: str, spec: dict, install_dir: str,
                  config_path: str) -> list[str]:
    items: list[str] = []

    def add(path: str) -> None:
        if not path:
            return
        path = path.rstrip("/") or "/"
        if os.path.exists(path) and path not in items:
            items.append(path)

    if install_dir:
        for rel in spec.get("config_items") or []:
            add(os.path.join(install_dir, rel))
        # 有些配置探测结果和清单不同（例如 xray 的 conf 目录），都收进来
        if config_path and not config_path.startswith(install_dir + "/") \
                and config_path != install_dir:
            add(config_path)
        base = os.path.dirname(install_dir.rstrip("/"))
        for rel in spec.get("certs") or []:
            add(os.path.join(base, rel))
    for p in spec.get("abs_backup") or []:
        add(_sys(p))
    base = os.path.dirname(install_dir.rstrip("/")) if install_dir else ""
    for p in spec.get("unit_backups") or []:
        add(p.format(parent=base))
    return items


def _make_backup(pid: str, role: str, spec: dict, install_dir: str,
                 config_path: str, units: list[str], log_cb) -> dict:
    """在 /root/pcc-uninstall-backup-<ts>/ 打一份可解压的配置+证书包。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = os.path.join(BACKUP_ROOT, BACKUP_PREFIX + stamp)
    n = 1
    while os.path.exists(base):
        base = os.path.join(BACKUP_ROOT, f"{BACKUP_PREFIX}{stamp}-{n}")
        n += 1
    os.makedirs(base, mode=0o700, exist_ok=True)

    items = _backup_items(pid, role, spec, install_dir, config_path)
    log_cb("meta", f"自动备份目录: {base}")
    if items:
        log_cb("meta", "备份内容: " + ", ".join(items))
    else:
        log_cb("meta", "没有可备份的配置/证书路径（可能已经处于半删状态）")

    # 单元文件也留一份纯文本，方便重建时对照
    units_dir = os.path.join(base, "units")
    copied_units = []
    os.makedirs(units_dir, exist_ok=True)
    for unit in units:
        src = _sys(os.path.join("/etc/systemd/system",
                                unit if unit.endswith(".service") else unit + ".service"))
        if os.path.isfile(src):
            try:
                shutil.copy2(src, os.path.join(units_dir, os.path.basename(src)))
                copied_units.append(src)
            except OSError:
                pass

    archive = os.path.join(base, f"{pid}-{role}.tar.gz")
    wrote = False
    try:
        with tarfile.open(archive, "w:gz") as tf:
            for it in items:
                tf.add(it, arcname=it.lstrip("/"))
        wrote = os.path.isfile(archive) and os.path.getsize(archive) > 0
    except Exception as e:                  # noqa: BLE001
        log_cb("stderr", f"备份打包失败: {e}")

    meta = {
        "project_id": pid, "role": role, "created_at": time.time(),
        "items": items, "units": copied_units,
        "archive": archive if wrote else "",
        "note": "卸载前自动备份（配置 / 证书 / 生成的节点与客户端产物）",
    }
    try:
        with open(os.path.join(base, "MANIFEST.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=1)
    except OSError:
        pass

    restore = _restore_hint(pid, role, archive, base, items)
    try:
        with open(os.path.join(base, "RESTORE.md"), "w", encoding="utf-8") as fh:
            fh.write(restore)
    except OSError:
        pass

    return {
        "dir": base,
        "archive": archive if wrote else "",
        "size": os.path.getsize(archive) if wrote else 0,
        "items": items,
        "units": copied_units,
        "restore": restore,
    }


def _restore_hint(pid: str, role: str, archive: str, base: str,
                  items: list[str]) -> str:
    lines = [
        f"# {pid}/{role} 卸载前备份",
        "",
        f"备份目录：`{base}`",
        "",
        "## 里面是什么",
        "",
        "只打包了**重建时真正有用**的东西：配置、证书、证书元数据、节点片段、",
        "生成的客户端产物。内核二进制没有打进来（可重新下载）。",
        "",
    ]
    if items:
        lines += ["- `" + i + "`" for i in items]
    else:
        lines += ["- （本次没有可备份的配置/证书路径）"]
    lines += [
        "",
        "## 怎么恢复",
        "",
        "```bash",
        f"tar -xzf {archive} -C /" if archive else "# 本次没有生成归档",
        "```",
        "",
        "解包后按对应内核的安装流程重装，再把上面的配置放回原路径；",
        "证书路径与 systemd 单元原文也在本目录 `units/` 里。",
        "",
        f"内核自己的备份（如果脚本打过）：xray 在安装目录旁 `xray-uninstall-backup-*.tar.gz`，",
        "Hysteria2 在 `/tmp/hysteria-uninstall-bak/`；PCC 会把能找到的一并收进本目录的",
        "`kernel-backup/` 子目录。",
        "",
    ]
    return "\n".join(lines)


def _collect_kernel_backups(backup: dict, install_dir: str, log_cb) -> list[str]:
    """把内核脚本自己打的备份收进 PCC 的备份目录（不删原件）。"""
    found: list[str] = []
    patterns = []
    if install_dir:
        patterns.append(os.path.join(os.path.dirname(install_dir.rstrip("/")),
                                     "xray-uninstall-backup-*.tar.gz"))
    patterns.append("/tmp/hysteria-uninstall-bak/*.tar.gz")
    dest = os.path.join(backup.get("dir") or "", "kernel-backup")
    for pat in patterns:
        for path in glob.glob(pat):
            if not os.path.isfile(path):
                continue
            found.append(path)
            try:
                os.makedirs(dest, mode=0o700, exist_ok=True)
                shutil.copy2(path, os.path.join(dest, os.path.basename(path)))
            except OSError:
                pass
    if found:
        log_cb("meta", "内核脚本自带的备份也已收进备份包: " + ", ".join(found))
    return found


# --------------------------------------------------------------------------- 执行
def _invoke_kernel(spec: dict, install_dir: str, log_cb) -> dict:
    script = _find_script(spec, install_dir)
    if not script:
        log_cb("meta", "内核卸载脚本不存在（安装已半删）；PCC 按显式清单完成剩余清理")
        return {"ran": False, "script": "", "exit_code": None,
                "reason": "内核卸载脚本缺失（半删状态）", "stdout_tail": []}
    env = {k: v.format(install_dir=install_dir) for k, v in
           (spec.get("env") or {}).items()}
    stdin_data = spec.get("stdin")
    log_cb("meta", f"调用内核自己的卸载入口: {script} "
                   f"{' '.join(spec.get('args') or [])}"
                   + ("（脚本化确认已由 PCC 代填）" if stdin_data else ""))
    res = _run(["bash", script] + list(spec.get("args") or []), log_cb,
               timeout=int(spec.get("timeout") or 900),
               env_extra=env, stdin_data=stdin_data)
    return {
        "ran": True, "script": script,
        "exit_code": res.get("exit_code"),
        "reason": res.get("error") or "",
        "stdout_tail": (res.get("stdout_tail") or [])[-40:],
    }


def _cleanup(pid: str, role: str, spec: dict, install_dir: str,
             config_path: str, units: list[str], log_cb) -> list[dict]:
    """追加清理：只动本函数逐条列出的路径。"""
    cleanup: list[dict] = []
    seen: set[str] = set()

    def drop(path: str, why: str) -> None:
        if not path:
            return
        if path in seen:
            return
        seen.add(path)
        if path == "/" or path.count("/") < 2:
            cleanup.append({"path": path, "result": "refused",
                            "note": "路径过短，拒绝删除"})
            return
        result = _remove_path(path)
        cleanup.append({"path": path, "result": result, "note": why})

    # 安装目录（内核脚本跑完后仍存在 = 它保留了面板/客户端文件，PCC 清掉）
    if install_dir:
        drop(install_dir, "安装目录（内核 / 面板 / 配置 / 客户端产物）")
    # 配置目录不在安装目录内时（HY2 的 /etc/hysteria）
    if config_path and config_path != install_dir and \
            not config_path.startswith((install_dir or "") + "/"):
        drop(config_path, "配置与证书副本")
    for p in spec.get("abs_extra") or []:
        drop(_sys(p), "内核脚本不删、但属于本内核的残留")
    for p in spec.get("unit_backups") or []:
        base_parent = os.path.dirname(install_dir.rstrip("/")) if install_dir else ""
        drop(p.format(parent=base_parent), "内核脚本留下的单元备份文件")
    for unit in units:
        cleanup.extend(_remove_unit(unit))
    # HY2 实例单元的 wants 链接（模板展开，逐个按登记名删）
    wants = _sys("/etc/systemd/system/multi-user.target.wants")
    for link in sorted(glob.glob(os.path.join(wants, HY2_INSTANCE_GLOB))):
        cleanup.append({"path": link, "result": _remove_path(link),
                        "note": "实例单元的 want 链接"})
    if cleanup:
        log_cb("meta", "PCC 追加清理（逐条）：")
        for item in cleanup:
            if item["result"] == "kept_mountpoint":
                log_cb("meta", f"  kept_mountpoint: {item['path']}  — 内容已清空；"
                               f"该空目录是 PCC 单元 ReadWritePaths 开的目录，"
                               f"父目录 /etc 只读所以沙箱内不能删（可手动 rmdir）")
            elif item["result"] != "already_gone":
                log_cb("meta", f"  {item['result']}: {item['path']}  — {item['note']}")
    return cleanup


def _expand_units(spec: dict) -> list[str]:
    units = list(spec.get("units") or [])
    if spec.get("_hy2_instances"):
        code, out = _capture(["systemctl", "list-units", HY2_INSTANCE_GLOB,
                              "--all", "--no-legend", "--plain"], timeout=20)
        if code == 0:
            for line in (out or "").splitlines():
                parts = line.split()
                if parts and parts[0].startswith("hysteria-server@") \
                        and parts[0] not in units:
                    units.append(parts[0])
    return units


def _verify(spec: dict, install_dir: str, abs_extra: list[str],
            units: list[str]) -> dict:
    files = _unit_files()
    remaining_units = [u for u in units if u in files]
    failed = _failed_units()
    ours = {u for u in units}
    our_failed = [u for u in failed if u in ours]
    paths = []
    if install_dir and os.path.exists(install_dir) and not _empty_bind_mount(install_dir):
        paths.append(install_dir)
    for p in abs_extra:
        path = _sys(p)
        if os.path.exists(path) and not _empty_bind_mount(path):
            paths.append(path)
    return {
        "ok": not remaining_units and not our_failed and not paths,
        "units_remaining": remaining_units,
        "failed_units_all": failed,
        "failed_units_ours": our_failed,
        "paths_remaining": paths,
    }


def run(params: dict, log_cb, progress_cb) -> dict:
    """builtin 入口。params: _project / _role（runner 自动注入）。"""
    pid = str(params.get("_project") or params.get("project_id") or "").strip()
    role = str(params.get("_role") or params.get("role") or "server").strip().lower()
    if role not in ("server", "client"):
        role = "server"
    spec = KERNELS.get((pid, role))
    if spec is None:
        raise RuntimeError(f"{pid}/{role} 没有登记卸载配方（core.uninstall 拒绝猜）")
    spec = dict(spec)
    spec["_hy2_instances"] = (pid == "hysteria2")

    paths = _paths(pid, role)
    install_dir = paths.get("install_dir") or spec.get("install_dir") or ""
    config_path = paths.get("config_path") or ""
    if pid == "hysteria2":
        config_path = config_path or "/etc/hysteria"
    units = _expand_units(spec)

    warnings: list[str] = []
    if install_dir and not os.path.isdir(install_dir):
        warnings.append(f"安装目录 {install_dir} 已不存在（半删状态），"
                        f"本次清理服务单元与登记残留")
    progress_cb(5, "自动备份")
    backup = _make_backup(pid, role, spec, install_dir, config_path, units, log_cb)

    progress_cb(35, "调用内核自己的卸载入口")
    kernel = _invoke_kernel(spec, install_dir, log_cb)

    if kernel.get("ran") and kernel.get("exit_code") not in (0, None):
        # 用户取消 / 前置校验失败：绝不"接着删"。
        log_cb("stderr", f"内核卸载入口退出码 {kernel.get('exit_code')}，"
                         f"按约定不做任何追加清理（避免用户取消后 PCC 继续删）")
        kernel_backups = _collect_kernel_backups(backup, install_dir, log_cb)
        verify = _verify(spec, install_dir, spec.get("abs_extra") or [], units)
        return {
            "ok": False, "project_id": pid, "role": role,
            "backup": backup, "kernel": kernel,
            "kernel_backups": kernel_backups, "pcc_cleanup": [],
            "verify": verify, "warnings": warnings,
            "error": "内核自己的卸载入口没有成功结束（可能被取消或前置校验失败）；"
                     "PCC 未做追加清理",
            "restore_hint": backup.get("restore", ""),
        }

    progress_cb(65, "清理内核脚本留下的残留")
    # 先停/禁用：内核脚本可能失败或不存在（半删状态），不能指望它停服务。
    stopped = _stop_units(units, log_cb)
    cleanup = _cleanup(pid, role, spec, install_dir, config_path, units, log_cb)
    kernel_backups = _collect_kernel_backups(backup, install_dir, log_cb)

    # 单元删完后 daemon-reload + reset-failed：failed 列表里不能留下它们。
    if any(item["result"] == "removed" for item in cleanup) or kernel.get("ran"):
        _capture(["systemctl", "daemon-reload"], timeout=30)
        for unit in units:
            _capture(["systemctl", "reset-failed", _service_name(unit)], timeout=10)
        if pid == "hysteria2":
            _capture(["systemctl", "reset-failed", "hysteria-server"], timeout=10)

    progress_cb(90, "验证清理结果")
    verify = _verify(spec, install_dir, spec.get("abs_extra") or [], units)
    if not verify["ok"]:
        warnings.append("卸载后仍有残留："
                        + ", ".join(verify["units_remaining"] + verify["paths_remaining"]))

    progress_cb(100, "完成")
    return {
        "ok": bool(verify["ok"]),
        "project_id": pid, "role": role,
        "backup": backup,
        "kernel": kernel,
        "kernel_backups": kernel_backups,
        "pcc_cleanup": cleanup,
        "stopped_units": stopped,
        "verify": verify,
        "warnings": warnings,
        "restore_hint": backup.get("restore", ""),
        "note": UNINSTALL_NOTE,
    }
