#!/usr/bin/env python3
"""一次性拉取客户端（零依赖，仅标准库）。

用途：内网客户端机用**一条一次性密钥**把四个代理内核（Xray / Mihomo /
Sing-box / Hysteria2）的客户端配置一次拉下来。密钥「拉一次即作废」，
重复使用会被服务端拒绝（410 already_used）。

它不安装守护进程、不注册任何 Agent，也不改动任何内核的配置：
只把文件落地，并打印各原项目自己的导入方式（apply_hint）。

用法：
  pcc-pull --server https://1.2.3.4:8788 --key <一次性密钥>
  pcc-pull --key <密钥> --kernels xray,mihomo --out /root/pull
  pcc-pull --key <密钥> --pin <sha256指纹>      # 固定自签证书
  pcc-pull --server ... --key ... --apply        # 额外放进各内核项目的 out/

退出码：0 成功；2 参数/环境错误；3 网络或 TLS 错误；
        4 服务端拒绝（密钥无效/已用/未就绪）；5 落地失败。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CLIENT_ENV = os.environ.get("PCC_CLIENT_ENV", "/etc/proxy-control-center-client/client.env")
USER_AGENT = "pcc-pull/0.1 (+proxy-control-center)"
DEFAULT_OUT = os.environ.get("PCC_PULL_DIR", "/var/lib/pcc-client")

# 每个内核的落地文件名与「放进原项目 out/ 目录」时的子目录
LAYOUT = {
    "xray": {"name": "xray-uris.txt", "apply_dir": "/root/catmi/xray/out"},
    "mihomo": {"name": "mihomo-proxies.yaml", "apply_dir": "/root/catmi/mihomo/out"},
    "sing-box": {"name": "sing-box-client.json", "apply_dir": "/root/catmi/sing-box/out"},
    "hysteria2": {"name": "hysteria2-uris.txt", "apply_dir": "/root/catmi/hy2/nodes"},
}


class PullError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- env
def load_env_file(path: str = CLIENT_ENV) -> dict:
    """读取 KEY=VALUE 形式的客户端配置（注释、空行忽略）。"""
    out: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def resolve_server(cli_value: str, env: dict) -> str:
    url = (cli_value or os.environ.get("PCC_SERVER_URL") or env.get("PCC_SERVER_URL") or "").strip()
    if not url:
        raise PullError(2, "缺少服务端地址：用 --server，或设置 PCC_SERVER_URL / client.env")
    if not url.startswith(("http://", "https://")):
        raise PullError(2, f"服务端地址必须以 http:// 或 https:// 开头：{url}")
    return url.rstrip("/")


# --------------------------------------------------------------------------- TLS
def norm_pin(pin: str) -> str:
    return pin.replace(":", "").replace(" ", "").strip().lower()


def make_ssl_context(pin: str = "", insecure: bool = False) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    if pin:
        want = norm_pin(pin)

        def _check(conn, cert, errcount, depth, ok):  # noqa: ANN001
            if not ok:
                return False
            der = conn.getpeercert(binary_form=True) or b""
            got = hashlib.sha256(der).hexdigest()
            if got != want:
                raise PullError(3, f"证书指纹不匹配：期望 {want}，实际 {got}")
            return True
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        ctx.set_verify(ssl.CERT_REQUIRED if not insecure else ssl.CERT_NONE, _check)
    return ctx


# --------------------------------------------------------------------------- HTTP
def http_get_json(url: str, ctx: ssl.SSLContext | None, timeout: int = 60) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:2000]
        hint = ""
        try:
            j = json.loads(body)
            hint = j.get("message") or j.get("error") or ""
        except Exception:
            hint = body.strip()
        raise PullError(4, f"服务端拒绝（HTTP {e.code}）：{hint or '无说明'}")
    except urllib.error.URLError as e:
        raise PullError(3, f"连接失败：{e.reason}")
    except ssl.SSLError as e:
        raise PullError(3, f"TLS 失败：{e}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise PullError(3, f"服务端返回的不是 JSON（Content-Type={ctype}）")
    if not isinstance(data, dict) or "kernels" not in data:
        raise PullError(3, "服务端返回的包格式不正确（缺少 kernels）")
    return data


# --------------------------------------------------------------------------- bundle
def kernel_files(bundle: dict, out_dir: str, bundle_id: str) -> list[tuple[str, str]]:
    """把包里的每个内核转成 (落地路径, 内容) 列表。"""
    files: list[tuple[str, str]] = []
    kernels = bundle.get("kernels") or {}
    for kid, entry in kernels.items():
        if not isinstance(entry, dict):
            continue
        content = entry.get("content") or ""
        if not content:
            continue
        layout = LAYOUT.get(kid) or {"name": f"{kid}.txt"}
        files.append((os.path.join(out_dir, layout["name"]), content))
    if files:
        files.append((os.path.join(out_dir, f"bundle-{bundle_id or int(time.time())}.json"),
                      json.dumps(bundle, ensure_ascii=False, indent=2) + "\n"))
    return files


def write_files(files: list[tuple[str, str]], mode: int = 0o600) -> list[str]:
    written = []
    for path, content in files:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        written.append(path)
    return written


def apply_dirs(bundle: dict) -> list[tuple[str, str, str]]:
    """--apply 时每个内核的目标目录（只放文件，不改配置、不重启服务）。"""
    out = []
    for kid, entry in (bundle.get("kernels") or {}).items():
        layout = LAYOUT.get(kid)
        if not layout:
            continue
        target = os.environ.get(f"PCC_PULL_APPLY_DIR_{kid.upper().replace('-', '_')}") \
            or layout.get("apply_dir")
        if not target or not os.path.isdir(target):
            continue
        out.append((kid, target, os.path.join(target, layout["name"])))
    return out


# --------------------------------------------------------------------------- main
def pull(server: str, key: str, kernels: list[str], out_dir: str,
         pin: str, insecure: bool, apply: bool, timeout: int = 60) -> dict:
    url = f"{server}/api/pull/{urllib.parse.quote(key)}"
    if kernels:
        url += "?kernels=" + urllib.parse.quote(",".join(kernels))
    ctx = make_ssl_context(pin, insecure) if server.startswith("https://") else None
    bundle = http_get_json(url, ctx, timeout=timeout)

    bid = str(bundle.get("bundle_id") or "")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target_dir = out_dir if out_dir else os.path.join(DEFAULT_OUT, f"pull-{stamp}")
    files = kernel_files(bundle, target_dir, bid)
    if not files:
        raise PullError(5, "包里没有任何可落地的客户端配置")
    written = write_files(files)

    applied: list[str] = []
    if apply:
        for _kid, _dir, path in apply_dirs(bundle):
            src = next((w for w in written if os.path.basename(w) == os.path.basename(path)), None)
            if not src:
                continue
            with open(src, "r", encoding="utf-8") as fh:
                content = fh.read()
            write_files([(path, content)])
            applied.append(path)
    return {"bundle": bundle, "dir": target_dir, "written": written, "applied": applied}


def render(result: dict) -> str:
    bundle = result["bundle"]
    lines = []
    lines.append(f"包 ID      : {bundle.get('bundle_id', '?')}")
    lines.append(f"来自主机   : {bundle.get('host', '?')}")
    lines.append(f"落地目录   : {result['dir']}")
    lines.append("")
    for kid, entry in (bundle.get("kernels") or {}).items():
        fmt = (entry or {}).get("format", "?")
        cnt = (entry or {}).get("count", "?")
        layout = LAYOUT.get(kid) or {"name": f"{kid}.txt"}
        lines.append(f"  {kid:<10} {cnt} 项  {fmt}")
        lines.append(f"    文件 : {os.path.join(result['dir'], layout['name'])}")
        hint = (entry or {}).get("apply_hint")
        if hint:
            lines.append(f"    导入 : {hint}")
    skipped = bundle.get("skipped") or {}
    if skipped:
        lines.append("")
        for kid, why in skipped.items():
            lines.append(f"  跳过 {kid}: {why}")
    if result["applied"]:
        lines.append("")
        lines.append("已放入原项目目录（只放文件，未改配置、未重启服务）：")
        for p in result["applied"]:
            lines.append(f"  {p}")
    lines.append("")
    lines.append("密钥已作废：这条链接不能再用，需要时请重新生成。")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="pcc-pull", add_help=True,
                                 description="用一次性密钥拉取四个内核的客户端配置")
    ap.add_argument("--server", default="", help="控制中心地址，如 https://1.2.3.4:8788")
    ap.add_argument("--key", default="", help="一次性拉取密钥")
    ap.add_argument("--kernels", default="", help="只拉指定内核，逗号分隔（默认全部）")
    ap.add_argument("--out", default="", help=f"落地目录（默认 {DEFAULT_OUT}/pull-<时间>）")
    ap.add_argument("--pin", default="", help="固定服务端证书 SHA256 指纹")
    ap.add_argument("--insecure", action="store_true", help="跳过 TLS 校验（仅实验环境）")
    ap.add_argument("--apply", action="store_true",
                    help="额外放进各内核原始项目的 out/ 目录（存在才放）")
    ap.add_argument("--timeout", type=int, default=60)
    args = ap.parse_args(argv)

    if not args.key:
        print("错误：缺少 --key（一次性密钥），用法：pcc-pull --server URL --key 密钥",
              file=sys.stderr)
        return 2
    try:
        server = resolve_server(args.server, load_env_file())
        kernels = [k.strip() for k in args.kernels.split(",") if k.strip()]
        result = pull(server, args.key, kernels, args.out, args.pin,
                      args.insecure, args.apply, args.timeout)
    except PullError as e:
        print(f"错误：{e}", file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return 130
    print(render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
