#!/usr/bin/env python3
"""仓库级隐私门禁：禁止把「用户服务器的真实信息」提交进本仓库。

红线（详见 ``docs/00-repo-hygiene.md``）：
本仓库会被推到 GitHub，**不得**出现用户服务器的真实 IP / 内网地址 / IPv6 段 /
域名 / 主机名 / SSH 端口等任何真实信息。真机地址、口令、SSH 别名这类东西属于
交接材料，一律放**仓库外**（例如 ``/root/deepseek/handoff/HANDOFF.md``）。

用法::

    python3 scripts/check_no_env_leak.py            # 默认：git 视角（含新增未忽略文件）
    python3 scripts/check_no_env_leak.py --all      # 连 .gitignore 里的文件也扫
    python3 scripts/check_no_env_leak.py --verbose  # 额外打印每一类该怎么替换
    python3 scripts/check_no_env_leak.py --paths docs install.sh

退出码：0 = 干净；1 = 有命中；2 = 环境错误（不是仓库 / 无法枚举文件）。

输出只给 ``文件:行 + 类别``，**绝不打印命中原文** —— 否则门禁自己又会把真实
信息写进 CI 日志与 issue 里。

新增一类真实信息时，只需往 ``PATTERNS`` 里加一条 ``(正则, 类别, 替换建议)``。
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: 默认跳过的目录（VCS / 依赖 / 缓存）。注意 ``web/dist`` **不**跳过：
#: 它是刻意提交进仓库的构建产物，一样会被 push，一样会泄露。
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".vscode",
}

#: 二进制/压缩/媒体：真实信息不会以可读文本形式藏在里面，按内容再嗅探一次。
BINARY_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".pdf", ".zip",
    ".gz", ".tgz", ".bz2", ".xz", ".7z", ".tar", ".woff", ".woff2", ".ttf",
    ".eot", ".otf", ".mp3", ".mp4", ".webm", ".mov", ".so", ".pyc", ".whl",
    ".db", ".db-wal", ".db-shm", ".sqlite", ".bin", ".bundle",
}

#: 门禁脚本自身必须包含下面这些正则的字面量，扫自己会假阳性 → 按路径跳过。
SELF_SKIP = {"scripts/check_no_env_leak.py"}

#: (正则, 类别, 建议占位)。类别里**不要**写原文。
#:
#: 设计原则：**门禁本身也会被推到公网**，所以它不能把用户的真实值写进正则里
#: （否则"防泄漏的脚本"自己就是一份指纹清单）。能用结构描述的用结构描述，
#: 描述不了的（任意域名/任意主机名）走本地私有清单 ``.leak-extra.txt``（已 gitignore）。
PATTERNS: list[tuple[str, str, str]] = [
    # ---- 域名 / 主机名：只能按"形状"抓 ----
    (r"\b\d{6,}\.(?:com|net|org|xyz|top|cc|io|me|dev|site|online)\b",
     "标识数字（域名里的长数字标签，疑似用户 ID）", "example.com"),
    (r"(?i)\b(?:racknerd|vultr|linode|digitalocean|contabo|hetzner|ovh|"
     r"bandwagonhost|hostinger|ionos|colocrossing|leaseweb|netcup)[-_][0-9a-z-]{3,}\b",
     "主机名（VPS 厂商前缀的机器名）", "server-a"),
    # armbian 本身是发行版名，合法技术文档会写（"客户端机跑 Armbian"）；
    # 只有**当主机名/SSH 别名**用时才算泄露，所以规则写得窄。
    (r"\b(?:[0-9A-Za-z]+-)?armbian\.(?:local|lan|internal|home)\b",
     "主机名（armbian 带内网后缀）", "client-a"),
    (r"\b[\d:T.+-]{12,}\s+armbian\b", "主机名（journald 的 host 字段）", "client-a"),
    (r"\bssh\s+armbian\b", "SSH 主机别名（armbian）", "client-a"),
]

#: 不是 RFC1918 / 不是文档占位段 / 不是回环，就当"疑似真实的公网地址"。
#: 这一段是兜底：列不全真实 IP，但可以列出"哪些 IP 不可能是用户服务器"。
_IPV4_LITERAL = re.compile(r"(?<![\w.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\w.])")
_IPV4_ALLOW_NETS = [
    "0.0.0.0/8",        # 本网络
    "10.0.0.0/8",       # RFC1918，文档里常用 10.0.0.x 做示例
    "100.64.0.0/10",    # CGNAT
    "127.0.0.0/8",      # 回环
    "169.254.0.0/16",   # link-local
    "172.16.0.0/12",    # RFC1918（含 docker 默认段）
    "192.0.2.0/24",     # RFC5737 TEST-NET-1（本文档约定的占位段）
    "198.18.0.0/15",    # benchmark
    "198.51.100.0/24",  # TEST-NET-2
    "203.0.113.0/24",   # TEST-NET-3
    "1.2.3.0/24",       # 文档里最常见的"示例地址"
    "224.0.0.0/4",      # 组播/保留
    "240.0.0.0/4",      # 保留
]
#: 192.168/16 故意**不**在白名单：那是用户最常见的家用/机房 LAN 段，出现即需人工确认。
_IPV4_DENY_NETS = ["192.168.0.0/16"]
_IPV4_ALLOW_HOSTS = {
    "1.1.1.1", "1.0.0.1",          # Cloudflare DNS
    "8.8.8.8", "8.8.4.4",          # Google DNS
    "9.9.9.9", "149.112.112.112",  # Quad9
    "208.67.222.222", "208.67.220.220",  # OpenDNS
    "255.255.255.255",
    "223.5.5.5", "223.6.6.6",      # AliDNS
    "172.32.5.5",                  # 测试用例：证明 172.32/16 不属 RFC1918
    "3.5.7.7",                     # 前端打包产物里的 SVG 坐标串（3.5 7.7），非地址
}
_IPV4_ALLOW_NETOBJS = [ipaddress.ip_network(n) for n in _IPV4_ALLOW_NETS]
_IPV4_DENY_NETOBJS = [ipaddress.ip_network(n) for n in _IPV4_DENY_NETS]

#: 本地私有清单（.gitignore 里）：每行一个正则或纯字符串，用来补充"任意域名/任意主机名"
#: 这类只能靠人知道的值，同时不把真实值提交进仓库。
EXTRA_FILE = ROOT / ".leak-extra.txt"


def _extra_patterns() -> list[tuple[re.Pattern[str], str, str]]:
    if not EXTRA_FILE.is_file():
        return []
    out: list[tuple[re.Pattern[str], str, str]] = []
    try:
        lines = EXTRA_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            out.append((re.compile(re.escape(line) if not line.startswith("regex:")
                                   else line[6:]), "本机私有清单（.leak-extra.txt）",
                        "example.com / server-a"))
        except re.error:
            continue
    return out


def _ipv4_suspicious(line: str) -> str | None:
    """返回疑似真实的公网 IPv4 的类别名（不带原文）。

    纯网段声明（`192.168.0.0/16`）不算泄漏：那是 RFC1918 定义本身，
    不是某台机器的地址；有用户信息的是具体主机地址（例如 `192.168.1.5`）。
    """
    for m in _IPV4_LITERAL.finditer(line):
        tail = line[m.end():m.end() + 4]
        if tail.startswith("/16") or tail.startswith("/12") or tail.startswith("/8"):
            continue
        parts = [int(x) for x in m.groups()]
        if any(p > 255 for p in parts):
            continue
        try:
            addr = ipaddress.ip_address(".".join(str(p) for p in parts))
        except ValueError:
            continue
        if str(addr) in _IPV4_ALLOW_HOSTS:
            continue
        if any(addr in net for net in _IPV4_DENY_NETOBJS):
            return "内网IP（192.168/16 用户 LAN 段）"
        if any(addr in net for net in _IPV4_ALLOW_NETOBJS):
            continue
        return "公网IP（不在文档占位段/保留段内，疑似真实服务器）"
    return None

COMPILED = [(re.compile(p), cat, hint) for p, cat, hint in PATTERNS] + _extra_patterns()

#: 一行里最多报几处（同一行重复命中只报类别，不刷屏）。
MAX_HITS_PER_LINE = 3

#: 公网 IPv6 兜底：正则清单只能列出**已知**的真实地址，而漏一个公网 IPv6 就
#: 等于把机器地址带上 GitHub。所以再加一条语义规则：凡是「IPv6 形状」且不属于
#: 文档占位段（2001:db8::/32）、ULA（fc00::/7）、link-local（fe80::/10）、
#: 或已知公共 DNS 的，一律按疑似真实地址报。
_IPV6_LITERAL = re.compile(
    r"(?<![\w:])((?:[0-9a-fA-F]{4}:){1,7}[0-9a-fA-F:]*[0-9a-fA-F])(?![\w:])")
_IPV6_PUBLIC_ALLOW = {
    "2001:4860:4860::8888", "2001:4860:4860::8844",   # Google DNS
    "2606:4700:4700::1111", "2606:4700:4700::1001",   # Cloudflare DNS
}


def _ipv6_suspicious(line: str) -> bool:
    for match in _IPV6_LITERAL.finditer(line):
        value = match.group(1)
        if len(value.split(":")) < 3:            # 时间戳之类的两段不算
            continue
        head = value.split(":", 1)[0].lower()
        if value.startswith("2001:db8"):          # RFC3849 文档占位段
            continue
        if head.startswith("fd") or head.startswith("fc"):   # ULA
            continue
        if head in ("fe80", "fe8", "feb", "fec", "fed", "fee", "fef"):
            continue
        if value in _IPV6_PUBLIC_ALLOW:
            continue
        return True
    return False


def _is_binary(path: Path) -> bool:
    if path.suffix.lower() in BINARY_SUFFIXES:
        return True
    try:
        with path.open("rb") as fh:
            chunk = fh.read(8000)
    except OSError:
        return True
    return b"\x00" in chunk


def _git_files(all_files: bool) -> list[Path] | None:
    """git 视角下的文件清单；不是 git 仓库返回 None。

    默认 ``--cached --others --exclude-standard``：已跟踪的 + 新增未忽略的，
    正好是「这次 push 会带上去的东西」，同时天然跳过 ``.gitignore`` 里的交接文档。
    """
    cmd = ["git", "-C", str(ROOT), "ls-files", "-z"]
    if all_files:
        cmd.append("--cached")
    else:
        cmd += ["--cached", "--others", "--exclude-standard"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    names = [n for n in out.stdout.decode("utf-8", "replace").split("\0") if n]
    return [ROOT / n for n in names]


def _walk_files() -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            found.append(Path(dirpath) / name)
    return found


def iter_files(all_files: bool = False, only: list[str] | None = None):
    files = _git_files(all_files)
    if files is None:
        files = _walk_files()
    for path in files:
        try:
            rel = path.relative_to(ROOT).as_posix()
        except ValueError:
            continue
        if rel in SELF_SKIP:
            continue
        if any(part in SKIP_DIRS for part in Path(rel).parts):
            continue
        if only and not any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in only):
            continue
        if not path.is_file() or _is_binary(path):
            continue
        yield rel, path


def scan_text(text: str) -> list[tuple[int, str, str]]:
    """纯函数：返回 ``[(行号, 类别, 建议占位)]``。不返回原文。"""
    hits: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        seen: list[str] = []
        for regex, cat, hint in COMPILED:
            if len(seen) >= MAX_HITS_PER_LINE:
                break
            if cat in seen:
                continue
            if regex.search(line):
                seen.append(cat)
                hits.append((lineno, cat, hint))
        if len(seen) < MAX_HITS_PER_LINE:
            ipv4_cat = _ipv4_suspicious(line)
            if ipv4_cat and ipv4_cat not in seen:
                seen.append(ipv4_cat)
                hits.append((lineno, ipv4_cat, "198.51.100.10 / 192.0.2.20"))
        if len(seen) < MAX_HITS_PER_LINE and _ipv6_suspicious(line):
            hits.append((lineno, "公网IPv6（非文档占位段，疑似真实地址）", "2001:db8::1"))
    return hits


def scan_file(path: Path) -> list[tuple[int, str, str]]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return scan_text(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="扫描仓库，命中用户服务器真实信息就非零退出（不打印原文）")
    ap.add_argument("--all", action="store_true",
                    help="连 .gitignore 忽略的文件一起扫（默认跳过，交接文档在仓库外）")
    ap.add_argument("--verbose", action="store_true", help="打印每一类该换成什么占位")
    ap.add_argument("--paths", nargs="*", metavar="PATH",
                    help="只扫这些路径（文件或目录，相对仓库根）")
    args = ap.parse_args(argv)

    n_files = n_hits = 0
    for rel, path in iter_files(all_files=args.all, only=args.paths):
        n_files += 1
        for lineno, cat, hint in scan_file(path):
            n_hits += 1
            extra = f"  该换成 {hint}" if args.verbose else ""
            print(f"{rel}:{lineno}: [{cat}]{extra}")

    if n_hits:
        print(f"\n✗ 发现 {n_hits} 处疑似用户服务器真实信息"
              f"（{n_files} 个文件里）。真实值不在此打印。\n"
              f"  改法：换成文档占位（公网 IP 198.51.100.10 / 内网 IP 192.0.2.20 / "
              f"IPv6 2001:db8::1 / 域名 example.com / 主机名 server-a）。\n"
              f"  规则与红线见 docs/00-repo-hygiene.md；"
              f"真机材料请放仓库外（/root/deepseek/handoff/）。\n"
              f"  若确认是新的合法占位或误报，请改 scripts/check_no_env_leak.py 的 PATTERNS。")
        return 1
    print(f"✓ 干净：扫了 {n_files} 个文件，没有发现用户服务器真实信息。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
