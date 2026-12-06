"""证书扫描与可用性判定（PCC 2.0）。

只读扫描本机各代理项目使用的 TLS 证书目录，解析完整 SAN、公私钥指纹比对、
自签/可信 CA/Reality 伪装判定，并按域名去重保留最优副本。不写入任何证书文件。
"""
from __future__ import annotations

import calendar
import glob
import hashlib
import os
import re
import socket
import stat
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


# ---------------------------------------------------------------------------
# 数据结构
@dataclass
class CertInfo:
    domain: str
    sans: list[str] = field(default_factory=list)
    cn: str = ""
    cert_path: str = ""
    key_path: str = ""
    issuer: str = ""
    not_before: str = ""
    not_after: str = ""
    expires_ts: float | None = None
    days_left: int | None = None
    key_matches: bool = False
    self_signed: bool = False
    trusted_ca: bool = False
    source_dir: str = ""
    nginx_server_names: list[str] = field(default_factory=list)
    reality_disguise: bool = False
    usable: bool = False
    reasons: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 常量
CERT_SCAN_DIRS = [
    "/home/web/certs",
    "/etc/nginx/certs",
    "/root/catmi/mihomo/conf/certs",
    "/root/catmi/certs",
    "/root/catmi/cloudflare/certs",
    "/etc/letsencrypt/live/*",
    "/root/.acme.sh/*",
    "/etc/hysteria",
    "/etc/v2ray-agent/tls",
]
CERT_SKIP_NAMES = ("ca-certificates.crt", "ca-bundle.crt", "tls-ca-bundle.pem")
CERT_EXT = (".crt", ".pem", ".cer")

KNOWN_CAS = (
    "let's encrypt", "lets encrypt", "zerossl", "digicert", "sectigo",
    "google trust", "buypass", "globalsign", "comodo", "entrust", "ssl.com",
    "actalis", "certum", "godaddy", "thawte", "geotrust", "rapidssl",
    "amazon", "microsoft", "apple",
)
BIG_SITES = {
    "bing.com", "www.bing.com", "cloudflare.com", "www.cloudflare.com",
    "amazon.com", "www.amazon.com", "apple.com", "www.apple.com",
    "microsoft.com", "www.microsoft.com", "google.com", "www.google.com",
    "mozilla.org", "www.mozilla.org", "facebook.com", "www.facebook.com",
    "twitter.com", "x.com", "github.com", "www.github.com",
}

_NGINX_ALL: set[str] = set()


# ---------------------------------------------------------------------------
# 工具
def _run(argv, timeout: int = 6, stdin=None):
    try:
        kwargs = dict(capture_output=True, text=True, timeout=timeout,
                      errors="replace")
        if stdin is None:
            kwargs["stdin"] = subprocess.DEVNULL
        else:
            kwargs["input"] = stdin
        p = subprocess.run(argv, **kwargs)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _run_bytes(argv, timeout: int = 6, stdin=None):
    try:
        kwargs = dict(capture_output=True, timeout=timeout)
        if stdin is None:
            kwargs["stdin"] = subprocess.DEVNULL
        else:
            kwargs["input"] = stdin
        p = subprocess.run(argv, **kwargs)
        return p.returncode, p.stdout or b""
    except FileNotFoundError:
        return 127, b""
    except subprocess.TimeoutExpired:
        return 124, b""
    except Exception:  # noqa: BLE001
        return 1, b""


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _norm_dn(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s


def _parse_ts(raw: str):
    raw = (raw or "").strip()
    if not raw:
        return None
    # openssl 默认格式: "Dec  3 06:05:07 2027 GMT"
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b  %d %H:%M:%S %Y %Z"):
        try:
            dt = datetime.strptime(raw, fmt)
            return calendar.timegm(dt.timetuple())
        except ValueError:
            continue
    # 兜底：尝试 email.utils
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(raw)
        return dt.timestamp() if dt.tzinfo else calendar.timegm(dt.timetuple())
    except Exception:  # noqa: BLE001
        return None


def _has_private_key(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            data = fh.read(16384)
        return b"PRIVATE KEY" in data
    except OSError:
        return False


def _cert_pubkey_der(path: str):
    code, pem = _run(["openssl", "x509", "-in", path, "-pubkey", "-noout"], timeout=6)
    if code != 0 or not (pem or "").strip():
        return None
    code, der = _run_bytes(["openssl", "pkey", "-pubin", "-outform", "DER"],
                          timeout=6, stdin=(pem or "").encode("utf-8", "replace"))
    if code != 0 or not der:
        return None
    return hashlib.sha256(der).hexdigest()


def _key_pubkey_der(path: str):
    code, der = _run_bytes(["openssl", "pkey", "-in", path, "-pubout", "-outform", "DER"],
                          timeout=6)
    if code != 0 or not der:
        return None
    return hashlib.sha256(der).hexdigest()


def _key_candidates(path: str) -> list[str]:
    d = os.path.dirname(path)
    cands: list[str] = []
    stem = os.path.splitext(path)[0]
    for cand in (stem + ".key", stem + "-key.pem",
                 stem.replace("cert", "key") + ".key",
                 path.replace(".crt", ".key"), path.replace(".cer", ".key"),
                 path.replace(".crt", ".pem")):
        if os.path.isfile(cand) and cand not in cands:
            cands.append(cand)
    try:
        for f in os.listdir(d):
            fp = os.path.join(d, f)
            if not os.path.isfile(fp) or fp in cands:
                continue
            if _has_private_key(fp):
                cands.append(fp)
    except OSError:
        pass
    if _has_private_key(path) and path not in cands:
        cands.append(path)
    return cands


def _server_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    i = 0
    n = len(text)
    while True:
        idx = text.find("server", i)
        if idx == -1:
            break
        # find opening brace
        brace = text.find("{", idx)
        if brace == -1:
            i = idx + 6
            continue
        # ensure keyword boundary
        if not (idx == 0 or not text[idx - 1].isalnum()):
            i = idx + 6
            continue
        depth = 0
        j = brace
        while j < n:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(text[brace + 1:j])
                    i = j + 1
                    break
            j += 1
        else:
            break
    return blocks


def _parse_nginx() -> tuple[dict, list[str]]:
    cert_to_names: dict[str, list[str]] = {}
    all_names: list[str] = []
    patterns = ("/home/web/conf.d/*.conf", "/etc/nginx/sites-enabled/*",
                "/etc/nginx/conf.d/*")
    files: list[str] = []
    for pat in patterns:
        files.extend(glob.glob(pat))
    for fp in files:
        if not os.path.isfile(fp):
            continue
        text = _read(fp)
        for block in _server_blocks(text):
            names: list[str] = []
            for m in re.finditer(r"server_name\s+([^;]+);", block):
                names.extend(m.group(1).split())
            names = [nn for nn in names if nn and nn != "_"]
            sslm = re.search(r"ssl_certificate\s+(\S+)\s*;", block)
            if sslm and names:
                cpath = sslm.group(1)
                cert_to_names.setdefault(cpath, [])
                for nn in names:
                    if nn not in cert_to_names[cpath]:
                        cert_to_names[cpath].append(nn)
            all_names.extend(names)
    return cert_to_names, all_names


def _expand_dirs(dirs: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for d in dirs:
        if any(ch in d for ch in "*?["):
            for g in sorted(glob.glob(d)):
                if os.path.isdir(g) and g not in seen:
                    seen.add(g)
                    out.append(g)
        elif os.path.isdir(d) and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _parse_cert(path: str, source_dir: str, nginx_map: dict) -> CertInfo | None:
    code, out = _run(["openssl", "x509", "-in", path, "-noout",
                      "-subject", "-issuer", "-startdate", "-enddate",
                      "-ext", "subjectAltName"], timeout=6)
    if code != 0:
        return None
    subject = ""
    issuer = ""
    m = re.search(r"(?im)^subject\s*=\s*(.+)$", out or "")
    if m:
        subject = m.group(1).strip()
    m = re.search(r"(?im)^issuer\s*=\s*(.+)$", out or "")
    if m:
        issuer = m.group(1).strip()
    nb_raw = ""
    na_raw = ""
    m = re.search(r"(?im)^notBefore\s*=\s*(.+)$", out or "")
    if m:
        nb_raw = m.group(1).strip()
    m = re.search(r"(?im)^notAfter\s*=\s*(.+)$", out or "")
    if m:
        na_raw = m.group(1).strip()

    sans = re.findall(r"DNS:([^\s,]+)", out or "")
    sans = list(dict.fromkeys(sans))
    cn_m = re.search(r"CN\s*=\s*([^,/\n]+)", subject)
    cn = cn_m.group(1).strip() if cn_m else ""
    domain = sans[0] if sans else cn
    if not domain:
        return None

    # nginx 关联
    nginx_names = list(nginx_map.get(path) or [])
    if not nginx_names:
        if domain in _NGINX_ALL:
            nginx_names = [domain]

    subj_norm = _norm_dn(subject)
    iss_norm = _norm_dn(issuer)
    self_signed = bool(subj_norm and subj_norm == iss_norm)

    trusted = False
    issuer_l = issuer.lower()
    for ca in KNOWN_CAS:
        if ca in issuer_l:
            trusted = True
            break
    if not trusted:
        code, vout = _run(["openssl", "verify", path], timeout=6)
        if code == 0 and "ok" in (vout or "").lower():
            trusted = True

    nb_ts = _parse_ts(nb_raw)
    na_ts = _parse_ts(na_raw)
    now = time.time()
    expires_ts = float(na_ts) if na_ts is not None else None
    days_left = int((na_ts - now) // 86400) if na_ts is not None else None
    expired = days_left is not None and days_left < 0

    abnormal = False
    if nb_ts is not None and na_ts is not None:
        if (na_ts - nb_ts) > 10 * 365 * 86400:
            abnormal = True
    if na_ts is not None:
        try:
            if time.gmtime(na_ts).tm_year > time.gmtime(now).tm_year + 15:
                abnormal = True
        except (ValueError, OSError):
            pass

    # 公私钥匹配
    candidates = _key_candidates(path)
    cert_der = _cert_pubkey_der(path)
    chosen_key = ""
    key_matches = False
    for cand in candidates:
        key_der = _key_pubkey_der(cand)
        if key_der is not None and cert_der is not None and key_der == cert_der:
            chosen_key = cand
            key_matches = True
            break
    if not chosen_key and candidates:
        chosen_key = candidates[0]
        key_der = _key_pubkey_der(chosen_key)
        key_matches = (key_der is not None and cert_der is not None
                       and key_der == cert_der)

    mihomo_path = bool(re.search(r"/mihomo/conf/certs/cert-[^/]+\.(crt|pem|cer)$",
                                 path.replace("\\", "/")))
    big_site = (domain.lower() in BIG_SITES or
                any(domain.lower().endswith("." + b) for b in BIG_SITES))

    reasons: list[str] = []
    if not chosen_key:
        reasons.append("无私钥")
    if chosen_key and not key_matches:
        reasons.append("私钥不匹配")
    if abnormal:
        reasons.append("有效期异常")
    if mihomo_path:
        reasons.append("位于 mihomo 伪装证书目录")
    if big_site and (self_signed or not trusted):
        reasons.append("域名为知名站点且为自签/不可信证书")
    if expired:
        reasons.append("证书已过期")
    if expires_ts is None:
        reasons.append("无法解析到期时间")

    rd = False
    if abnormal:
        rd = True
    if mihomo_path:
        rd = True
    if big_site and (self_signed or not trusted):
        rd = True
    if rd and not nginx_names:
        reasons.append("与 Nginx server_name 无关联")

    reasons = list(dict.fromkeys(reasons))

    usable = bool(chosen_key and key_matches and not rd and not expired
                  and expires_ts is not None)

    return CertInfo(
        domain=domain,
        sans=sans,
        cn=cn,
        cert_path=path,
        key_path=chosen_key,
        issuer=issuer,
        not_before=nb_raw,
        not_after=na_raw,
        expires_ts=expires_ts,
        days_left=days_left,
        key_matches=key_matches,
        self_signed=self_signed,
        trusted_ca=trusted,
        source_dir=source_dir,
        nginx_server_names=nginx_names,
        reality_disguise=rd,
        usable=usable,
        reasons=reasons,
    )


def _score(c: CertInfo) -> tuple:
    return (0 if c.reality_disguise else 1,
            1 if c.key_matches else 0,
            1 if c.trusted_ca else 0,
            c.expires_ts or 0.0)


def scan(extra_dirs: list[str] | None = None) -> list[CertInfo]:
    global _NGINX_ALL
    dirs = list(CERT_SCAN_DIRS)
    if extra_dirs:
        dirs = dirs + list(extra_dirs)
    bases = _expand_dirs(dirs)
    nginx_map, all_names = _parse_nginx()
    _NGINX_ALL = set(all_names)

    seen_paths: set[str] = set()
    records: list[CertInfo] = []
    for base in bases:
        try:
            walker = os.walk(base)
        except OSError:
            continue
        for root, _, files in walker:
            for f in files:
                if not f.lower().endswith(CERT_EXT):
                    continue
                path = os.path.join(root, f)
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                if f.lower() in CERT_SKIP_NAMES:
                    continue
                try:
                    if os.path.getsize(path) > 512 * 1024:
                        continue
                except OSError:
                    continue
                try:
                    ci = _parse_cert(path, base, nginx_map)
                except Exception:  # noqa: BLE001
                    ci = None
                if ci is not None:
                    records.append(ci)

    # 按域名去重，保留最优
    best: dict[str, CertInfo] = {}
    for c in records:
        cur = best.get(c.domain)
        if cur is None or _score(c) > _score(cur):
            best[c.domain] = c
    out = sorted(best.values(), key=lambda x: x.domain)
    return out


def _owner_mode(path: str) -> tuple[str, str]:
    """文件的（属主名，八进制权限）——**只用于把原因说人话**，不参与判定。"""
    try:
        st = os.stat(path)
    except OSError:
        return "", ""
    try:
        import pwd
        owner = pwd.getpwuid(st.st_uid).pw_name or str(st.st_uid)
    except (KeyError, ImportError):
        owner = str(st.st_uid)
    return owner, f"{stat.S_IMODE(st.st_mode):04o}"


def copy_blocker(cert_path: str, key_path: str = "") -> str:
    """PCC 现在**能不能**把这对证书复制进 `/etc/hysteria`：空串=能，否则是原因。

    为什么要判（真机事故）：`/home/web/certs/*` 那批证书属主是 web、目录 700，
    在「建节点 → 用本机已有证书」下拉里被列为候选，用户点了之后内核 `cp` 才失败，
    报一句"证书复制失败"——**点之前就该知道**。所以这里按"当前进程真的能读"来探：
      1. 两个文件都存在且是普通文件；
      2. 当前进程对文件有读权限，而且**真的能 open 读到前 4KB**（root 例外地能读 000
         文件，所以 `os.access` 之外还要实读一次，不能只信 mode 位）；
      3. 文件所在目录可读可进入（`cp` 要遍历它，目录 700 会让 stat/cp 直接 EACCES）；
      4. 私钥文件里真的有 PRIVATE KEY（否则 hysteria 起来时才炸）。

    **不是**在判"证书好不好"（可信 CA / 过期 / 匹配与否由 `_parse_cert` 判），
    只判"这对文件能不能被复制过去"。
    """
    for label, path in (("证书", cert_path), ("私钥", key_path)):
        p = (path or "").strip()
        if not p:
            return f"{label}路径缺失（重名或没配对），内核复制时会直接失败"
        if not os.path.isfile(p):
            return f"{label}不是普通文件：{p}"
        owner, mode = _owner_mode(p)
        who = f"属主 {owner}、权限 {mode}" if owner else "读不到文件属主"
        if not os.access(p, os.R_OK):
            return (f"{label} {p} {who}，PCC 进程读不到 → 复制必然失败"
                    f"（可 chown/chmod 让 PCC 能读，或改用域名自签）")
        try:
            with open(p, "rb") as fh:
                fh.read(4096)
        except OSError as e:
            return (f"{label} {p} {who}，PCC 实际读取失败（{e.strerror or e}）"
                    f" → 复制必然失败")
        directory = os.path.dirname(p) or "/"
        d_owner, d_mode = _owner_mode(directory)
        if not (os.access(directory, os.R_OK) and os.access(directory, os.X_OK)):
            d_who = f"属主 {d_owner}、权限 {d_mode}" if d_owner else "读不到目录属主"
            return (f"证书所在目录 {directory} {d_who}，PCC 进不去/列不出"
                    f" → 复制必然失败")
    if key_path and not _has_private_key(key_path):
        return f"私钥 {key_path} 里没有 PRIVATE KEY 标记（不是 PEM 私钥），hysteria 加载时会失败"
    return ""


#: 证书扫描的短缓存（秒）：一次请求要同时算「能用的」和「标灰的」两份清单，
#: 而 `scan()` 每个证书都要跑 openssl —— 不缓存就是同一次请求扫两遍。
#: 只缓存 `usable_certs`/`blocked_certs` 的入参，`scan()` 本身仍然每次真扫（测试依赖这点）。
_SCAN_CACHE: dict[str, Any] = {"ts": 0.0, "items": None}
_SCAN_TTL = 30.0


def _scan_recent() -> list[CertInfo]:
    """最近 30 秒内的扫描结果（进程内缓存，不落盘、不跨用户）。"""
    now = time.time()
    items = _SCAN_CACHE.get("items")
    if isinstance(items, list) and now - float(_SCAN_CACHE.get("ts") or 0.0) < _SCAN_TTL:
        return items
    items = scan()
    _SCAN_CACHE["ts"] = now
    _SCAN_CACHE["items"] = items
    return items


def _candidate_key(c: CertInfo) -> dict:
    """给前端「本机已有证书」下拉用的最小字段（不含私钥内容，只含路径）。"""
    return {
        "domain": c.domain,
        "cert_path": c.cert_path,
        "key_path": c.key_path,
        "days_left": c.days_left,
        "trusted_ca": bool(c.trusted_ca),
        "self_signed": bool(c.self_signed),
        "source_dir": c.source_dir,
    }


def usable_certs(*, include_self_signed: bool = False,
                 require_copyable: bool = True) -> list[CertInfo]:
    """可用于「一键部署 / 建节点」的证书。

    默认**排除自签**：产品要求是复用服务器**已有可信证书**，而不是拿自签
    （例如 /home/web/certs/default_server.crt 这种默认站点证书）去对外服务。
    需要排查时可用 ``include_self_signed=True``。

    ``require_copyable=True``（默认）时再过滤掉**当前进程读不到/复制不了**的那批
    （属主不是 root、目录 700 的 `/home/web/certs/*` 是典型）。这些不是"坏证书"，
    而是"PCC 搬不动"——它们不会消失，会出现在 `blocked_certs()` 里并带上原因。
    """
    now = time.time()
    out = []
    for c in _scan_recent():
        if not c.usable:
            continue
        if c.days_left is not None and c.days_left < 0:
            continue
        if c.expires_ts is not None and c.expires_ts < now:
            continue
        if c.self_signed and not include_self_signed:
            continue
        if require_copyable and copy_blocker(c.cert_path, c.key_path):
            continue
        out.append(c)
    return out


def blocked_certs(*, include_self_signed: bool = False) -> list[dict]:
    """证书本身合格、但**当前进程复制不了**的那批（前端标灰，不让用户点了才失败）。

    返回 `[{...候选字段, "reason": "属主 web、权限 0700 …"}]`，按域名排序。
    空列表有两种含义：要么全都能用，要么本机根本没有证书——所以调用方
    **不要**用它判断"有没有证书"，那是 `usable_certs()` 的事。
    """
    now = time.time()
    out: list[dict] = []
    for c in _scan_recent():
        if not c.usable:
            continue
        if c.days_left is not None and c.days_left < 0:
            continue
        if c.expires_ts is not None and c.expires_ts < now:
            continue
        if c.self_signed and not include_self_signed:
            continue
        reason = copy_blocker(c.cert_path, c.key_path)
        if not reason:
            continue
        item = _candidate_key(c)
        item["reason"] = reason
        item["copyable"] = False
        out.append(item)
    out.sort(key=lambda x: (x.get("domain") or "", x.get("cert_path") or ""))
    return out


def to_dict(c: CertInfo) -> dict:
    return asdict(c)
