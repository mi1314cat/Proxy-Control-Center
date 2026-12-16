#!/usr/bin/env python3
"""安全回填 landing.proxies 的 tls_cert / sni（HTTPS 上游 pin）。

背景：landing 回源 TLS 现在严格校验（不 CERT_NONE），https 代理必须有节点证书
路径做 pin、有正确的 SNI。旧数据可能只有 scheme=https 没有 tls_cert。

本脚本：
  * 默认 **dry-run**，只打印计划；
  * 只改 settings['landing.proxies'] 这一个键，不删/不改任何证书文件；
  * `--apply` 前先用 SQLite backup API 备份数据库，并把旧 JSON 存同目录；
  * 任何一条无法安全解析（找不到证书/证书过期/读不出可校验的主机名）就整体
    不写（除非显式 --allow-partial，仍只写安全条目）；
  * 不打印 path（它是客户端入口口令），只打印脱敏标签。

用法：
  python3 scripts/landing_tls_backfill.py --db /var/lib/proxy-control-center/pcc.db
  python3 scripts/landing_tls_backfill.py --db ... --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import cert_preflight, landing  # noqa: E402


def _read_proxies(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT value FROM settings WHERE key=?", ("landing.proxies",)).fetchone()
    return None if row is None else row[0]


def _node_tls(project: str, node: str) -> tuple[str, str]:
    """从 PCC 的节点表/节点配置读真实证书路径与 SNI（只读）。"""
    tls_cert = sni = ""
    try:
        info = landing.node_proxy_info(project, node) or {}
        tls_cert = str(info.get("tls_cert") or "")
        sni = str(info.get("sni") or "")
    except Exception:                        # noqa: BLE001
        pass
    if not tls_cert or not sni:
        try:
            ex = landing._reader_node_extra(project, node) or {}
            if not tls_cert:
                cf = ex.get("cert_files") if isinstance(ex.get("cert_files"), list) else []
                tls_cert = str(cf[0]) if cf else ""
            if not sni:
                sni = str(ex.get("sni") or "")
        except Exception:                    # noqa: BLE001
            pass
    if tls_cert and not sni:
        try:
            sni = landing._tls_cert_default_name(tls_cert)
        except Exception:                    # noqa: BLE001
            sni = ""
    return tls_cert, sni


def _cert_error(path: str, sni: str) -> str:
    if not path:
        return "找不到节点证书路径"
    if not os.path.isfile(path):
        return f"证书文件不存在: {path}"
    try:
        fields = cert_preflight._parse_fields(path)
    except Exception:                        # noqa: BLE001
        fields = {}
    if not fields:
        return f"证书无法解析: {path}"
    now = time.time()
    nb, na = fields.get("not_before"), fields.get("not_after")
    if na is not None and na <= now:
        return f"证书已过期: {path}"
    if nb is not None and nb > now + 300:
        return f"证书尚未生效: {path}"
    if not sni:
        return "读不出可校验的 SNI（证书只有通配符/无具体 SAN 时需人工指定）"
    ok, why = cert_preflight.covered_by(fields, sni)
    if not ok:
        return f"SNI {sni} 不被证书覆盖: {why}"
    return ""


def _backup(conn: sqlite3.Connection, old_value: str) -> str:
    broot = os.environ.get("PCC_LANDING_TLS_BACKUP_DIR") or "/var/backups/pcc-landing-tls"
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    bdir = os.path.join(broot, stamp)
    os.makedirs(bdir, exist_ok=True)
    # 备份里含完整 DB 与 landing 路径口令，目录/文件只允许 root 读。
    try:
        os.chmod(broot, 0o700)
        os.chmod(bdir, 0o700)
    except OSError:
        pass
    # 用 SQLite backup API：服务运行中也能拿到一致快照（包含 WAL 内容）。
    dst = sqlite3.connect(os.path.join(bdir, "pcc.db"))
    try:
        conn.backup(dst)
        dst.commit()
    finally:
        dst.close()
    os.chmod(os.path.join(bdir, "pcc.db"), 0o600)
    proxies_path = os.path.join(bdir, "landing.proxies.json")
    with open(proxies_path, "w", encoding="utf-8") as fh:
        fh.write(old_value or "")
    os.chmod(proxies_path, 0o600)
    return bdir


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="回填 landing.proxies 的 tls_cert/sni")
    ap.add_argument("--db", default=os.environ.get(
        "PCC_DB", "/var/lib/proxy-control-center/pcc.db"))
    ap.add_argument("--apply", action="store_true", help="真正写入（默认 dry-run）")
    ap.add_argument("--allow-partial", action="store_true",
                    help="有无法安全解析的条目时仍写入可解析的条目")
    a = ap.parse_args(argv)

    if not os.path.isfile(a.db):
        print(f"[错误] 找不到数据库: {a.db}", file=sys.stderr)
        return 2
    conn = sqlite3.connect(a.db)
    conn.row_factory = sqlite3.Row
    try:
        raw = _read_proxies(conn)
        if raw is None:
            print("[信息] settings 里没有 landing.proxies，无需处理")
            return 0
        try:
            table = json.loads(raw) if raw else {}
        except ValueError:
            print("[错误] landing.proxies 不是合法 JSON，拒绝修改", file=sys.stderr)
            return 1
        if not isinstance(table, dict):
            print("[错误] landing.proxies 不是对象，拒绝修改", file=sys.stderr)
            return 1

        planned: list[tuple[str, dict]] = []
        problems: list[str] = []
        for raw_path, ent in table.items():
            if not isinstance(ent, dict):
                continue
            scheme = str(ent.get("scheme") or "http").lower()
            if scheme != "https":
                continue
            label = landing.proxy_log_path(str(raw_path)).rsplit("/", 1)[-1]
            need_cert = not str(ent.get("tls_cert") or "").strip()
            need_sni = not str(ent.get("sni") or "").strip()
            if not need_cert and not need_sni:
                continue
            project = str(ent.get("project") or "")
            node = str(ent.get("node") or "")
            tls_cert = str(ent.get("tls_cert") or "").strip()
            sni = str(ent.get("sni") or "").strip()
            got_cert, got_sni = _node_tls(project, node)
            if not tls_cert:
                tls_cert = got_cert
            if not sni:
                sni = got_sni
            err = _cert_error(tls_cert, sni)
            if err:
                problems.append(f"{label} {project}/{node}: {err}")
                continue
            new = dict(ent)
            new["tls_cert"] = tls_cert
            new["sni"] = sni
            planned.append((raw_path, new))

        for label_path, new in planned:
            label = landing.proxy_log_path(label_path).rsplit("/", 1)[-1]
            ent = table[label_path]
            changes = []
            if str(ent.get("tls_cert") or "") != new["tls_cert"]:
                changes.append("tls_cert")
            if str(ent.get("sni") or "") != new["sni"]:
                changes.append("sni")
            print(f"[计划] {label} {ent.get('project')}/{ent.get('node')} "
                  f"补 {','.join(changes) or '无'}（证书 {new['tls_cert']}，SNI {new['sni']}）")
        for p in problems:
            print(f"[无法回填] {p}")
        if problems and not a.allow_partial:
            print("[拒绝] 有条目无法安全解析；整体未写入（确认可忽略这些条目后再加 --allow-partial）",
                  file=sys.stderr)
            return 1
        if not planned:
            print("[信息] 没有需要且可安全回填的 https 条目")
            return 0
        if not a.apply:
            print(f"[dry-run] 将回填 {len(planned)} 条；加 --apply 才写入")
            return 0

        bdir = _backup(conn, raw)
        print(f"[备份] {bdir}")
        for raw_path, new in planned:
            table[raw_path] = new
        new_raw = json.dumps(table, ensure_ascii=False, sort_keys=True)
        conn.execute("UPDATE settings SET value=? WHERE key=?", (new_raw, "landing.proxies"))
        conn.commit()
        # 回读自检
        check = _read_proxies(conn)
        if check != new_raw:
            print("[错误] 回读不一致，迁移可能未生效", file=sys.stderr)
            return 1
        print(f"[完成] 已回填 {len(planned)} 条 landing.proxies https 记录（无需重启 landing，"
              f"每次请求现读 settings）")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
