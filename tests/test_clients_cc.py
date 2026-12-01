"""四客户端 Adapter 的「真实布局」回归测试（合成夹具，不连任何主机）。

夹具数值全部照抄 CC（192.0.2.10 / client-host）的实测输出结构：
  * xray-browser-dialer 2.8.17 + Xray 26.3.27，nodes/*.json 10 个 + current 符号链接
  * mihomo-client 1.19.32，节点在 conf/providers/*.yaml（config.d 是空的）
  * sb-client sing-box 1.14.2，nodes 下 48 个 .json 陪着 48 个 .meta/.txt（共 144 个文件）
  * hy2_client v2.12.3，hysteria-client.service inactive，但机器上还有别的 hysteria 进程
这些数字都是为了卡住历史上真实踩过的坑：把符号链接数进去、把 144 个文件当节点、
把 config.d 当节点目录、按进程名认领别人的端口。
"""
import json
import os
import shlex
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc.clients import redact  # noqa: E402
from pcc.clients.base import ClientRegistry  # noqa: E402
from pcc.clients.others import (Hysteria2ClientAdapter, MihomoClientAdapter,  # noqa: E402
                                SingBoxClientAdapter)
from pcc.clients.probe import (mask_token, merge_listeners, parse_files,  # noqa: E402
                               parse_sections, parse_ss, unit_exec_paths, unit_pids)
from pcc.clients.xray import XrayClientAdapter  # noqa: E402
from pcc.exec.base import ExecError, ExecResult  # noqa: E402


# --------------------------------------------------------------------------- 假执行器
class FakeShell:
    """按「命令角色」返回预置只读输出的假执行器（不连任何主机）。

    角色判定顺序：失败注入 → read_files → systemctl show → 候选目录 → ss/ps →
    @@ 事实脚本 → 二进制版本。真机上这些就是 Adapter 会发出的命令。
    """

    def __init__(self):
        self.dir_checks: dict[str, bool] = {}
        self.units: dict[str, str] = {}
        self.facts = ""
        self.ss = ""
        self.files: dict[str, tuple[int, str]] = {}
        self.binaries: dict[str, str] = {}
        self.paths_in_path: dict[str, str] = {}
        self.fail_on = ""
        self.calls: list[str] = []

    def run(self, argv, **kw):
        cmd = " ".join(argv)
        self.calls.append(cmd)
        if self.fail_on and self.fail_on in cmd:
            raise ExecError("ssh to root@192.0.2.10:22 failed (exit 255): "
                            "Connection refused")
        if 'for f in "$@"' in cmd:
            return ExecResult(0, self._read_files(argv[4:]), backend="ssh",
                              target="root@192.0.2.10:22")
        if argv[0] == "systemctl" and len(argv) > 2 and argv[1] == "show":
            unit = argv[2]
            body = self.units.get(unit, "LoadState=not-found\nActiveState=inactive\n"
                                         "SubState=dead\nMainPID=0\n"
                                         "UnitFileState=\nFragmentPath=\nExecStart=\n")
            return ExecResult(0, body, backend="ssh", target="root@192.0.2.10:22")
        if "ss -lntup" in cmd:
            return ExecResult(0, self.ss, backend="ssh", target="root@192.0.2.10:22")
        if 'printf "@@' in cmd and 'for f in "$@"' not in cmd:
            return ExecResult(0, self.facts, backend="ssh",
                              target="root@192.0.2.10:22")
        if "command -v" in cmd:
            for name, path in self.paths_in_path.items():
                if re_word(name) in cmd:
                    return ExecResult(0, path + "\n", backend="ssh")
            return ExecResult(0, "", backend="ssh")
        if "if [ -d" in cmd:
            for path, ok in self.dir_checks.items():
                if ok and shlex.quote(path) in cmd:
                    return ExecResult(0, path + "\n", backend="ssh",
                                      target="root@192.0.2.10:22")
            return ExecResult(0, "", backend="ssh", target="root@192.0.2.10:22")
        for binary, out in self.binaries.items():
            if cmd.startswith(shlex.quote(binary) + " version") or \
                    cmd.startswith(binary + " version"):
                return ExecResult(0, out, backend="ssh")
        return ExecResult(0, "", backend="ssh", target="root@192.0.2.10:22")

    def _read_files(self, paths):
        out = []
        for p in paths:
            out.append("@@FILE@@" + p)
            item = self.files.get(p)
            if item is None:
                out.append("@@MISSING@@")
                continue
            size, text = item
            out.append("@@SIZE@@%d" % size)
            out.append("@@BODY@@")
            out.append(text)
            out.append("@@END@@")
        return "\n".join(out) + "\n"


def re_word(name: str) -> str:
    return "command -v %s" % shlex.quote(name)


# 真机跑的是 `ss -lntup`，输出多一列 Netid（tcp/udp）
SS_HEAD = "Netid State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"


def ss_line(bind, port, proc, pid, proto="tcp"):
    state = "LISTEN" if proto == "tcp" else "UNCONN"
    return (f'{proto} {state} 0 4096 {bind}:{port} 0.0.0.0:* '
            f'users:(("{proc}",pid={pid},fd=3))')


# --------------------------------------------------------------------------- Xray 夹具
def xray_fixture() -> FakeShell:
    f = FakeShell()
    d = "/opt/xray-browser-dialer"
    f.dir_checks = {d: True}
    f.units["xray-client.service"] = (
        "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=3347994\n"
        "UnitFileState=enabled\nFragmentPath=/etc/systemd/system/xray-client.service\n"
        "ExecStart={ path=/opt/xray-browser-dialer/scripts/run-xray.sh ; "
        "argv[]=/opt/xray-browser-dialer/scripts/run-xray.sh ; ignore_errors=no ; }\n")
    f.units["xbd-share.service"] = (
        "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=2682444\n"
        "UnitFileState=enabled\nFragmentPath=/etc/systemd/system/xbd-share.service\n"
        "ExecStart={ path=/usr/bin/python3 ; "
        "argv[]=/opt/xray-browser-dialer/lib/share_server.py ; }\n")
    nodes = [
        "node-001-x-hysteria-01.json", "node-001-x-reality-01.json",
        "node-001-x-ss2022-01.json", "node-001-x-trojan-01.json",
        "node-001-x-vless-xhttp-reality-31146.json",
        "node-001-x-vless-xhttp-reality-31149-reality-real.json",
        "node-001-x-vless-xhttp-reality-31150-reality-cdn.json",
        "node-001-x-vless-xhttp-tls-31145.json",
        "node-001-x-vless-xhttp-tls-31147-cdn-cdn.json",
        "node-001-x-vless-xhttp-tls-31148-cdn-reality.json",
    ]
    f.facts = "\n".join([
        "@@HOSTNAME@@client-host",
        "@@VERSION@@2.8.17",
        "@@CONFIG_MTIME@@1794050597",
        "@@NODES@@",
    ] + [f"{d}/nodes/{n}" for n in nodes] + [
        "@@NODECURRENT@@node-001-x-vless-xhttp-tls-31147-cdn-cdn.json",
        "@@MULTI@@single",
        "@@SHARE@@",
        "@@PANEL_PORT@@PANEL_PORT=18090",
        "@@ENGINE@@Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 "
        "(go1.26.1 linux/arm64)",
        "@@ERRLOG@@",
        'time="2026-11-27T21:07:00+08:00" level=warning msg="failed to dial"',
        "@@CWD@@/opt/xray-browser-dialer (deleted)",
    ]) + "\n"
    f.ss = SS_HEAD + "\n".join([
        ss_line("127.0.0.1", 10808, "xray", 3348064),
        ss_line("127.0.0.1", 18085, "xray", 3348064),
        ss_line("192.0.2.10", 10809, "xray", 3348064),
        ss_line("192.0.2.10", 1080, "xray", 3348064),
        ss_line("0.0.0.0", 8095, "python3", 1678),          # 公共 config-share
        ss_line("192.0.2.10", 18090, "python3", 3348229),  # xbd 面板
        ss_line("192.0.2.10", 18190, "python3", 2682444),  # xbd-share（本客户端的）
        ss_line("*", 19100, "python3", 188768),               # mihomo 的裸进程
        ss_line("0.0.0.0", 9293, "python3", 676646),          # sb-client-sub
        ss_line("127.0.0.1", 10890, "xray", 1509165),         # /tmp 里的测试进程，不属于单元
        "@@PS@@",
        "1 0",
        "3347994 1",
        "3348064 3347994",
        "1509165 1",
        "2682444 1",
        "1678 1",
        "188768 1",
        "676646 1",
    ]) + "\n"
    cfg = {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {"tag": "socks-normal", "protocol": "socks", "listen": "192.0.2.10",
             "port": 1080},
            {"tag": "http-normal", "protocol": "http", "listen": "127.0.0.1",
             "port": 10808},
            {"tag": "http-lan-normal", "protocol": "http", "listen": "192.0.2.10",
             "port": 10809},
            {"tag": "api-in", "protocol": "dokodemo-door", "listen": "127.0.0.1",
             "port": 18085},
        ],
        "outbounds": [
            {"tag": "proxy", "protocol": "vless",
             "settings": {"vnext": [{"users": [{"id": "UUID-SECRET-0001"}]}]}},
            {"tag": "direct", "protocol": "freedom"},
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {"rules": [{"type": "field", "outboundTag": "proxy"},
                              {"type": "field", "outboundTag": "direct"},
                              {"type": "field", "outboundTag": "direct"},
                              {"type": "field", "outboundTag": "direct"}]},
    }
    cfg_text = json.dumps(cfg, ensure_ascii=False)
    f.files[f"{d}/runtime/xray-client.json"] = (len(cfg_text), cfg_text)
    for name in nodes:
        obj = {"name": "节点 " + name, "protocol": "vless",
               "uuid": "UUID-SECRET-0001", "address": "203.0.113.10"}
        text = json.dumps(obj, ensure_ascii=False)
        f.files[f"{d}/nodes/{name}"] = (len(text), text)
    return f


# --------------------------------------------------------------------------- Mihomo 夹具
MIHOMO_PROVIDER = (
    "proxies:\n" + "".join(
        f"- name: 节点{i}\n  type: anytls\n  server: 203.0.113.10\n"
        f"  port: {20000 + i}\n  password: PROVIDER-SECRET-{i}\n  sni: example.com\n"
        for i in range(14)))


def mihomo_fixture() -> FakeShell:
    f = FakeShell()
    d = "/root/catmi/mihomo-client"
    f.dir_checks = {d: True}
    f.units["mihomo-client.service"] = (
        "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=346195\n"
        "UnitFileState=enabled\nFragmentPath=/etc/systemd/system/mihomo-client.service\n"
        "ExecStart={ path=/root/catmi/mihomo-client/mihomo ; "
        "argv[]=/root/catmi/mihomo-client/mihomo -d /root/catmi/mihomo-client/conf ; }\n")
    f.facts = "\n".join([
        "@@HOSTNAME@@client-host",
        "@@VERSION@@91f85f27ec8f",
        "@@ENGINE@@Mihomo Meta v1.19.32 linux arm64 with go1.26.8 "
        "Wed Sep 30 16:55:22 UTC 2026",
        "@@CONFIG_MTIME@@1792296617",
        "@@SUBS_MTIME@@1792296615",
        "@@PROVIDERS@@",
        f"{d}/conf/providers/a1b2c3d4e5f60718293a4b5c6d7e8f90.yaml",
        "@@SHARE_PORT@@19100",
        "@@SHARE_PID@@188768",
        "@@SHARE_TOKEN@@b1c2d3e4f5061728394a5b6c7d8e9f01",
        "@@SHARE_MODE@@auto",
        "@@SHARE_MTIME@@1792296618",
        "@@SHARE_ALIVE@@1",
        "@@SERVER_UNIT_STATE@@active",
        "@@SERVER_UNIT_EXEC@@" + "{ path=/root/catmi/mihomo/mihomo ; "
        "argv[]=/root/catmi/mihomo/mihomo -d /root/catmi/mihomo/conf ; }",
        "@@LOG@@",
        'time="2026-10-24T20:25:39+08:00" level=warning msg="dial timeout"',
    ]) + "\n"
    f.ss = SS_HEAD + "\n".join([
        ss_line("*", 7890, "mihomo", 346195),
        ss_line("*", 9090, "mihomo", 346195),
        ss_line("*", 1053, "mihomo", 346195),
        ss_line("*", 19100, "python3", 188768),
        "@@PS@@",
        "346195 1",
        "188768 1",
    ]) + "\n"
    cfg = "\n".join([
        "# 由 client.sh 自动生成",
        "mixed-port: 7890",
        "allow-lan: true",
        "bind-address: '*'",
        "external-controller: 0.0.0.0:9090",
        "secret: MIHOMO-SECRET-TOKEN",
        "dns:",
        "  enable: true",
        "  listen: 0.0.0.0:1053",
        "proxy-providers:",
        "  a1b2c3d4e5f60718293a4b5c6d7e8f90:",
        "    type: file",
        "    path: ./providers/a1b2c3d4e5f60718293a4b5c6d7e8f90.yaml",
        "proxy-groups:",
        "- name: M",
        "  type: select",
        "  use:",
        "  - a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "- name: AUTO",
        "  type: url-test",
        "  use:",
        "  - a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "rules:",
        "- IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
        "- GEOIP,CN,DIRECT,no-resolve",
        "- MATCH,PROXY",
    ]) + "\n"
    f.files[f"{d}/conf/config.yaml"] = (len(cfg), cfg)
    prov = f"{d}/conf/providers/a1b2c3d4e5f60718293a4b5c6d7e8f90.yaml"
    f.files[prov] = (len(MIHOMO_PROVIDER), MIHOMO_PROVIDER)
    subs = json.dumps({"subscriptions": [{
        "prefix": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "url": "http://203.0.113.10:9443/share/a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "kind": "http-oneshot", "name": "M",
        "imported_at": "2026-10-18T12:10:15"}]}, ensure_ascii=False)
    f.files[f"{d}/subscriptions.json"] = (len(subs), subs)
    return f


# --------------------------------------------------------------------------- Sing-box 夹具
def singbox_fixture() -> FakeShell:
    f = FakeShell()
    d = "/opt/sb-client"
    f.dir_checks = {d: True}
    f.units["sb-client.service"] = (
        "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=533163\n"
        "UnitFileState=enabled\nFragmentPath=/etc/systemd/system/sb-client.service\n"
        "ExecStart={ path=/opt/sb-client/core/sing-box ; "
        "argv[]=/opt/sb-client/core/sing-box run -D /opt/sb-client/conf "
        "-C /opt/sb-client/conf ; }\n")
    f.units["sb-client-sub.service"] = (
        "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=676646\n"
        "UnitFileState=enabled\nFragmentPath=/etc/systemd/system/sb-client-sub.service\n"
        "ExecStart={ path=/usr/bin/env ; argv[]=/usr/bin/env python3 "
        "/opt/sb-client/share-state/sub_server.py --port 9293 "
        "--token-file /opt/sb-client/share-state/sub-token "
        "--config-dir /opt/sb-client/conf ; }\n")
    files = [f"{d}/conf/00-mixed.json", f"{d}/conf/01-clash.json",
             f"{d}/conf/02-dns.json", f"{d}/conf/90-outbounds.json"]
    nodes = []
    for i in range(48):
        nodes.append(f"node-SB-node{i:02d}.json")
        nodes.append(f"node-SB-node{i:02d}.meta")
        nodes.append(f"node-SB-node{i:02d}.txt")
    f.facts = "\n".join([
        "@@HOSTNAME@@client-host",
        "@@VERSION@@",
        "@@ENGINE@@sing-box version 1.14.2",
        "@@CONF_FILES@@",
    ] + files + [
        "@@CONF_STAT@@",
        f"1795791795 36318 {d}/conf/90-outbounds.json",
        f"1760000000 101 {d}/conf/00-mixed.json",
        "@@NODES@@",
    ] + nodes + [
        "@@SUBS_MTIME@@1795791795",
        "@@SHARE_TOKEN@@d1e2f30415263748596a7b8c9d0e1f20",
        "@@SHARE_MTIME@@1795791790",
        "@@SUBLOG@@",
        "配置分发服务已监听 0.0.0.0:9293",
    ]) + "\n"
    f.ss = SS_HEAD + "\n".join([
        ss_line("0.0.0.0", 2080, "sing-box", 533163),
        ss_line("*", 19090, "sing-box", 533163),
        ss_line("0.0.0.0", 9293, "python3", 676646),
        "@@PS@@",
        "533163 1",
        "676646 1",
    ]) + "\n"
    f.files[f"{d}/conf/00-mixed.json"] = (
        101, '{"inbounds": [{"type": "mixed", "tag": "mixed-in", '
             '"listen": "0.0.0.0", "listen_port": 2080}]}')
    f.files[f"{d}/conf/01-clash.json"] = (
        180, '{"experimental": {"clash_api": '
             '{"external_controller": "0.0.0.0:19090", '
             '"secret": "SB-CLASH-SECRET"}}}')
    f.files[f"{d}/conf/02-dns.json"] = (
        40, '{"dns": {"servers": [{"type": "https", "server": "223.5.5.5"}]}}')
    outbounds = {"outbounds": [{"type": "anytls", "tag": f"SB-node{i:02d}",
                                "password": f"SB-PASSWORD-{i}"} for i in range(48)]
                 + [{"type": "selector", "tag": "PROXY"}],
                 "route": {"rules": [
                     {"protocol": "dns"}, {"ip_is_private": True},
                     {"rule_set": "geosite-cn"}, {"clash_mode": "Direct"},
                     {"outbound": "PROXY"}]}}
    out_text = json.dumps(outbounds, ensure_ascii=False)
    f.files[f"{d}/conf/90-outbounds.json"] = (36318, out_text)
    subs = json.dumps({"subs": [
        {"id": "e5218e4e2730", "name": "ccs", "prefix": "ccs",
         "url": "http://[2001:470:c:c22]:9443/share/e1f2031425364758697a8b9c0d1e2f30",
         "kind": "self", "nodes": 16, "added_at": "2026-10-24T20:09:57+08:00"},
        {"id": "ed3c190cbee8", "name": "SB", "prefix": "SB",
         "url": "http://[2401:2660:1000:6c8]:9443/share/f102132435465768798a9b0c1d",
         "kind": "self", "nodes": 32, "added_at": "2026-11-27T22:57:17+08:00"},
        {"id": "5d15446ee2f2", "name": "ds", "prefix": "ds",
         "url": "http://[2001:470:1f04:128]:9444/share/c1d2e3f405162738a9b7c5d3e1f2",
         "kind": "self", "nodes": 48, "added_at": "2026-11-27T23:03:14+08:00"},
    ]}, ensure_ascii=False)
    f.files[f"{d}/subscriptions.json"] = (len(subs), subs)
    return f


# --------------------------------------------------------------------------- Hy2 夹具
HY2_CFG = "\n".join([
    "#[rnhy2] (repaired 2026-09-19, source=/etc/hysteria/rnhy2-1.yaml)",
    "server: 203.0.113.10:59860-59875",
    "auth: HY2-SECRET-AUTH",
    "tls:",
    "  sni: hxicc.catmicos.dpdns.org",
    "  insecure: true",
    "obfs:",
    "  type: salamander",
    "  salamander:",
    "    password: HY2-OBFS-SECRET",
    "bandwidth:",
    "  up: 45 mbps",
    "  down: 150 mbps",
    "socks5:",
    "  listen: 192.0.2.10:26542",
    "http:",
    "  listen: 192.0.2.10:26543",
]) + "\n"


def hysteria_fixture() -> FakeShell:
    f = FakeShell()
    d = "/root/catmi/hy2_client"
    f.dir_checks = {d: True}
    f.units["hysteria-client.service"] = (
        "LoadState=loaded\nActiveState=inactive\nSubState=dead\nMainPID=0\n"
        "UnitFileState=enabled\nFragmentPath=/etc/systemd/system/hysteria-client.service\n"
        "ExecStart={ path=/usr/local/bin/hysteria ; argv[]=/usr/local/bin/hysteria "
        "client -c /root/catmi/hy2_client/current.yaml ; ignore_errors=no ; }\n")
    f.facts = "\n".join([
        "@@HOSTNAME@@client-host",
        "@@VERSION@@",
        "@@CURRENT_MTIME@@1789747765",
        "@@NODES@@",
        f"{d}/nodes/rnhy2.yaml",
        "@@BINARY@@/usr/local/bin/hysteria",
    ]) + "\n"
    # 机器上另有两个 realm-lab 的 hysteria 客户端进程，绝对不能认领
    f.ss = SS_HEAD + "\n".join([
        ss_line("127.0.0.1", 59002, "hysteria", 2657),
        ss_line("127.0.0.1", 26542, "hysteria", 1562314),
        "@@PS@@",
        "2657 1",
        "1562314 1",
    ]) + "\n"
    f.binaries["/usr/local/bin/hysteria"] = (
        "\n░█░█░█░█░█▀▀░▀█▀░█▀▀░█▀▄░▀█▀░█▀█░░░▀▀▄\n"
        "░█▀█░░█░░▀▀█░░█░░█▀▀░█▀▄░░█░░█▀█░░░▄▀░\n"
        "░▀░▀░░▀░░▀▀▀░░▀░░▀▀▀░▀░▀░▀▀▀░▀░▀░░░▀▀▀\n\n"
        "a powerful, lightning fast and censorship resistant proxy\n"
        "Aperture Internet Laboratory <https://github.com/apernet>\n\n"
        "Version:\tv2.12.3\nBuildDate:\t2026-09-16T03:45:59Z\n"
        "Architecture:\tarm64\n")
    f.files[f"{d}/current.yaml"] = (len(HY2_CFG), HY2_CFG)
    f.files[f"{d}/nodes/rnhy2.yaml"] = (len(HY2_CFG), HY2_CFG)
    return f


# =========================================================================== 解析层
class ProbeHelperTests(unittest.TestCase):
    def test_parse_sections_multiline(self):
        text = "@@A@@1\n@@B@@\nline1\nline2\n@@C@@x\n"
        out = parse_sections(text)
        self.assertEqual(out["A"], "1")
        self.assertEqual(out["B"], "line1\nline2")
        self.assertEqual(out["C"], "x")

    def test_parse_ss_uses_pid_not_process_name(self):
        text = SS_HEAD + "\n".join([
            ss_line("0.0.0.0", 19100, "python3", 188768),
            ss_line("127.0.0.1", 10808, "xray", 3348064)])
        rows = parse_ss(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["port"], 19100)
        self.assertEqual(rows[0]["pids"], [188768])
        self.assertEqual(rows[1]["bind"], "127.0.0.1")

    def test_parse_ss_handles_netid_column(self):
        """真机坑：ss -lntup 多一列 Netid，按固定列号解析会把 send-q 的 0 当地址。"""
        text = ("Netid State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"
                'udp   UNCONN 0      0     192.0.2.10:1080  0.0.0.0:* '
                'users:(("xray",pid=3348064,fd=8))\n'
                'tcp   LISTEN 0      4096  127.0.0.1:10808   0.0.0.0:* '
                'users:(("xray",pid=3348064,fd=9))\n')
        rows = parse_ss(text)
        self.assertEqual([r["port"] for r in rows], [1080, 10808])
        self.assertEqual([r["proto"] for r in rows], ["udp", "tcp"])
        self.assertEqual(rows[0]["bind"], "192.0.2.10")
        self.assertEqual(rows[1]["state"], "LISTEN")

    def test_parse_ss_handles_classic_layout(self):
        text = ('State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n'
                'LISTEN 0      4096  127.0.0.1:10808 0.0.0.0:* '
                'users:(("xray",pid=3348064,fd=9))\n')
        rows = parse_ss(text)
        self.assertEqual(rows[0]["port"], 10808)
        self.assertEqual(rows[0]["proto"], "tcp")

    def test_merge_listeners_prefers_matching_proto(self):
        live = [{"port": 1053, "proto": "tcp", "bind": "0.0.0.0", "pids": [1]},
                {"port": 1053, "proto": "udp", "bind": "0.0.0.0", "pids": [1]}]
        declared = [{"role": "dns", "type": "dns", "port": 1053, "proto": "udp"}]
        merged = merge_listeners(declared, live)
        self.assertEqual(merged[0]["proto"], "udp")
        self.assertEqual(merged[0]["state"], "listening")

    def test_parse_ss_ipv6(self):
        text = SS_HEAD + ('LISTEN 0 4096 [::]:22 [::]:* users:(("sshd",pid=2093,fd=6))\n')
        rows = parse_ss(text)
        self.assertEqual(rows[0]["bind"], "::")
        self.assertEqual(rows[0]["port"], 22)

    def test_unit_pids_includes_children(self):
        ppid = {3347994: 1, 3348064: 3347994, 999: 1}
        self.assertEqual(unit_pids(3347994, ppid), {3347994, 3348064})

    def test_unit_pids_of_zero_is_empty(self):
        self.assertEqual(unit_pids(0, {1: 0}), set())

    def test_merge_listeners_marks_declared(self):
        declared = [{"role": "inbound", "type": "socks5", "port": 26542,
                     "bind": "192.0.2.10"}]
        merged = merge_listeners(declared, [])
        self.assertEqual(merged[0]["state"], "declared")

    def test_unit_exec_paths(self):
        text = ("{ path=/opt/x/bin/xray ; argv[]=/opt/x/bin/xray run "
                "-config /opt/x/runtime/xray-client.json ; }")
        paths = unit_exec_paths(text)
        self.assertIn("/opt/x/bin/xray", paths)
        self.assertIn("/opt/x/runtime/xray-client.json", paths)

    def test_parse_files_builds_items(self):
        text = ("@@FILE@@/a\n@@SIZE@@3\n@@BODY@@\nxyz\n@@END@@\n"
                "@@FILE@@/b\n@@MISSING@@\n")
        items = parse_files(text, ["/a", "/b"], limit_each=1024, total_limit=4096)
        self.assertTrue(items[0]["exists"])
        self.assertEqual(items[0]["text"], "xyz")
        self.assertFalse(items[1]["exists"])

    def test_mask_token_keeps_fingerprint(self):
        self.assertEqual(mask_token("b1c2d3e4f5061728394a5b6c7d8e9f01"),
                         "b1c2" + "*" * 24 + "9f01")
        self.assertEqual(mask_token("short"), "*****")
        self.assertEqual(mask_token(""), "")


# =========================================================================== 目录定位
class PathCandidateTests(unittest.TestCase):
    def test_first_existing_candidate_wins(self):
        f = xray_fixture()
        snap = XrayClientAdapter(f).probe()
        self.assertEqual(snap.install_dir, "/opt/xray-browser-dialer")
        self.assertIn("候选目录", snap.evidence["commands"][0]["purpose"])

    def test_dir_from_systemd_execstart_when_candidates_missing(self):
        f = xray_fixture()
        f.dir_checks = {"/opt/xray-browser-dialer": True}
        a = XrayClientAdapter(f, candidate_dirs=["/nope/xray-client"])
        snap = a.probe()
        self.assertEqual(snap.install_dir, "/opt/xray-browser-dialer")
        # 候选目录不存在 → 用单元 ExecStart 推导（这就是「先目录、再单元」的兜底）
        purposes = [c["purpose"] for c in snap.evidence["commands"]]
        self.assertTrue(any("ExecStart" in p for p in purposes), purposes)

    def test_unit_derived_dir_accepts_any_marker(self):
        """标记文件是「或」：只有 nodes 没有 VERSION 的老目录也要认。"""
        f = xray_fixture()
        f.dir_checks = {"/opt/xray-browser-dialer": True}
        a = XrayClientAdapter(f, candidate_dirs=["/nope/xray"])
        snap = a.probe()
        self.assertEqual(snap.install_dir, "/opt/xray-browser-dialer")
        cmd = [c for c in f.calls if "run-xray.sh" in c or "bin/xray" in c]
        self.assertTrue(any("||" in c or "[ -e " in c for c in f.calls))

    def test_binary_in_path_only_reports_unverified(self):
        f = FakeShell()
        f.dir_checks = {}
        f.paths_in_path = {"xray": "/usr/local/bin/xray"}
        f.binaries = {"/usr/local/bin/xray": "Xray 26.3.27 (Xray)\n"}
        snap = XrayClientAdapter(f).probe()
        self.assertTrue(snap.installed)
        self.assertEqual(snap.status, "unverified")
        self.assertIn("install_dir", snap.field_errors)

    def test_nothing_found_is_not_installed_with_evidence(self):
        f = FakeShell()
        snap = XrayClientAdapter(f).probe()
        self.assertEqual(snap.status, "not_installed")
        self.assertFalse(snap.installed)
        self.assertEqual(snap.evidence["target_host"], "")  # 假机也没读 hostname
        self.assertGreaterEqual(len(snap.evidence["commands"]), 1)

    def test_env_var_extends_candidate_dirs(self):
        os.environ["PCC_XRAY_CLIENT_DIRS"] = "/custom/xray:/opt/xray-browser-dialer"
        try:
            a = XrayClientAdapter(FakeShell())
            self.assertEqual(a.candidate_dirs[0], "/custom/xray")
            self.assertIn("/opt/xray-browser-dialer", a.candidate_dirs)
        finally:
            os.environ.pop("PCC_XRAY_CLIENT_DIRS", None)


# =========================================================================== 证据块
class EvidenceShapeTests(unittest.TestCase):
    def test_evidence_block_shape(self):
        snap = XrayClientAdapter(xray_fixture()).probe()
        ev = snap.evidence
        for key in ("target_host", "transport", "transport_target", "executor",
                    "started_at", "finished_at", "duration_ms", "command_count",
                    "commands", "read_paths", "tried_paths"):
            self.assertIn(key, ev, key)
        self.assertEqual(ev["target_host"], "client-host")   # 目标机 hostname，不是 PCC 的
        self.assertEqual(ev["transport"], "ssh")
        self.assertEqual(ev["transport_target"], "root@192.0.2.10:22")
        self.assertGreaterEqual(ev["duration_ms"], 0)
        self.assertEqual(ev["command_count"], len(ev["commands"]))
        # 「真正读的配置路径」必须直接出现在证据块里（不是只藏在快照字段）
        self.assertEqual(ev["config_path"],
                         "/opt/xray-browser-dialer/runtime/xray-client.json")
        self.assertIn("hostname", ev["hostname_command"])
        for step in ev["commands"]:
            self.assertIn("argv", step)
            self.assertIn("purpose", step)
            self.assertIn("exit", step)
            self.assertIn("ms", step)

    def test_evidence_never_carries_secret_output(self):
        snap = XrayClientAdapter(xray_fixture()).probe()
        blob = json.dumps(snap.evidence, ensure_ascii=False)
        for secret in ("UUID-SECRET-0001", "PROVIDER-SECRET", "MIHOMO-SECRET",
                       "HY2-SECRET", "SB-PASSWORD"):
            self.assertNotIn(secret, blob)
        # 命令文本可以出现路径，但不能出现文件内容
        self.assertNotIn("vnext", blob)

    def test_read_paths_recorded(self):
        snap = XrayClientAdapter(xray_fixture()).probe()
        self.assertIn("/opt/xray-browser-dialer/runtime/xray-client.json",
                      snap.evidence["read_paths"])

    def test_failed_client_still_has_evidence(self):
        f = xray_fixture()
        f.fail_on = "if [ -d"
        reg = ClientRegistry()
        reg.register(XrayClientAdapter(f))
        out = reg.refresh_one("xray")
        self.assertEqual(out.status, "failed")
        self.assertIn("ssh", out.error.lower())
        self.assertTrue(out.evidence)
        self.assertEqual(out.evidence["commands"][0]["exit"], -1)


# =========================================================================== Xray 实测值
class XrayRealLayoutTests(unittest.TestCase):
    def setUp(self):
        self.snap = XrayClientAdapter(xray_fixture()).probe()

    def test_versions(self):
        self.assertEqual(self.snap.project_version, "2.8.17")
        self.assertIn("26.3.27", self.snap.engine_version)

    def test_service(self):
        self.assertEqual(self.snap.service_name, "xray-client.service")
        self.assertEqual(self.snap.service_status, "active")
        self.assertEqual(self.snap.service_sub_state, "running")

    def test_node_count_excludes_current_symlink(self):
        self.assertEqual(self.snap.node_count, 10)
        self.assertEqual(len(self.snap.nodes), 10)
        active = [n for n in self.snap.nodes if n["status"] == "active"]
        self.assertEqual(len(active), 1)
        self.assertIn("31147", active[0]["source"])

    def test_inbounds_use_tcp_row_for_declared_tcp(self):
        socks = [i for i in self.snap.inbounds if i["port"] == 1080][0]
        self.assertEqual(socks["proto"], "tcp")
        self.assertEqual(socks["process"], "xray")

    def test_inbounds_only_from_unit_process_tree(self):
        ports = sorted(i["port"] for i in self.snap.inbounds)
        self.assertEqual(ports, [1080, 10808, 10809, 18085])
        # 10890 是 /tmp/reality-test.json 起的别的 xray 进程，不能算进客户端
        self.assertNotIn(10890, ports)
        for ib in self.snap.inbounds:
            self.assertEqual(ib["state"], "listening")

    def test_config_path_and_mtime(self):
        self.assertEqual(self.snap.config_path,
                         "/opt/xray-browser-dialer/runtime/xray-client.json")
        self.assertEqual(self.snap.config_mtime, 1794050597.0)

    def test_lan_port_comes_from_unit_pid_not_first_python(self):
        self.assertTrue(self.snap.lan.supported)
        self.assertEqual(self.snap.lan.service, "xbd-share.service")
        self.assertEqual(self.snap.lan.bind, "192.0.2.10")
        self.assertEqual(self.snap.lan.port, 18190)   # 不是 18090/8095
        self.assertEqual(self.snap.lan.pid, 2682444)
        self.assertEqual(self.snap.lan.token_masked, "")

    def test_lan_notes_flag_deleted_cwd(self):
        self.assertIn("已被删除", self.snap.lan.notes)
        self.assertIn("404", self.snap.lan.notes)

    def test_subscriptions_use_runtime_subs_json(self):
        self.assertEqual(self.snap.subscription_count, 0)
        self.assertIn("runtime/subs.json", self.snap.subscription_result)

    def test_panel_port_not_confused_with_share(self):
        joined = " ".join(self.snap.notes)
        self.assertIn("18090", joined)
        self.assertIn("不是局域网配置分发面", joined)

    def test_status_ok(self):
        self.assertEqual(self.snap.status, "ok")
        self.assertTrue(self.snap.installed)


# =========================================================================== Mihomo 实测值
class MihomoRealLayoutTests(unittest.TestCase):
    def setUp(self):
        self.snap = MihomoClientAdapter(mihomo_fixture()).probe()

    def test_versions(self):
        self.assertEqual(self.snap.engine_version.split(" ")[0], "Mihomo")
        self.assertIn("1.19.32", self.snap.engine_version)
        self.assertEqual(self.snap.project_version, "91f85f27ec8f")

    def test_nodes_counted_from_providers_not_config_d(self):
        # config.d 在 CC 上是空目录；节点在 conf/providers/*.yaml
        self.assertEqual(self.snap.node_count, 14)
        self.assertIn("providers", self.snap.node_source)
        self.assertEqual(self.snap.nodes[0]["count"], 14)

    def test_inbounds(self):
        ports = sorted(i["port"] for i in self.snap.inbounds)
        self.assertEqual(ports, [1053, 7890, 9090])
        self.assertTrue(all(i["state"] == "listening" for i in self.snap.inbounds))

    def test_lan_bare_process(self):
        self.assertTrue(self.snap.lan.supported)
        self.assertEqual(self.snap.lan.refreshed_at, 1792296618.0)
        self.assertEqual(self.snap.lan.port, 19100)
        self.assertEqual(self.snap.lan.pid, 188768)
        self.assertEqual(self.snap.lan.status, "active")
        self.assertEqual(self.snap.lan.token_masked,
                         "b1c2" + "*" * 24 + "9f01")
        self.assertEqual(self.snap.lan.token_path,
                         "/root/catmi/mihomo-client/share-state/sub-token")
        self.assertIn("无 systemd", self.snap.lan.service)

    def test_server_unit_confusion_is_flagged(self):
        joined = " ".join(self.snap.notes)
        self.assertIn("mihomo.service", joined)
        self.assertIn("/root/catmi/mihomo", joined)

    def test_subscription(self):
        self.assertEqual(self.snap.subscription_count, 1)
        self.assertNotIn("a1b2c3d4e5f60718293a4b5c6d7e8f90",
                         self.snap.subscriptions[0]["url_masked"])


# =========================================================================== Sing-box 实测值
class SingBoxRealLayoutTests(unittest.TestCase):
    def setUp(self):
        self.snap = SingBoxClientAdapter(singbox_fixture()).probe()

    def test_engine_version(self):
        self.assertEqual(self.snap.engine_version, "sing-box version 1.14.2")

    def test_project_version_missing_is_reported_not_invented(self):
        self.assertEqual(self.snap.project_version, "")
        self.assertIn("project_version", self.snap.field_errors)

    def test_node_count_only_json(self):
        # nodes/ 下共 144 个文件（48 json + 48 meta + 48 txt），只数 .json
        self.assertEqual(self.snap.node_count, 48)
        self.assertTrue(all(n["source"].endswith(".json") for n in self.snap.nodes))
        self.assertTrue(self.snap.nodes[0]["source"].startswith("/opt/sb-client/nodes/"))

    def test_subscriptions_use_subs_key(self):
        self.assertEqual(self.snap.subscription_count, 3)
        names = [s["name"] for s in self.snap.subscriptions]
        self.assertEqual(names, ["ccs", "SB", "ds"])
        self.assertTrue(all("****" in s["url_masked"] for s in self.snap.subscriptions))

    def test_config_path_is_conf_dir(self):
        self.assertEqual(self.snap.config_path, "/opt/sb-client/conf")
        self.assertEqual(self.snap.config_mtime, 1795791795.0)

    def test_inbounds_from_fragments(self):
        ports = sorted(i["port"] for i in self.snap.inbounds)
        self.assertEqual(ports, [2080, 19090])

    def test_lan_service(self):
        self.assertTrue(self.snap.lan.supported)
        self.assertEqual(self.snap.lan.service, "sb-client-sub.service")
        self.assertEqual(self.snap.lan.port, 9293)
        self.assertEqual(self.snap.lan.pid, 676646)
        # 适配器只给 path 模板与脱敏地址；可用地址由 API 层用 host.ipv4 拼
        self.assertEqual(self.snap.lan.path, "/sub/{token}")
        self.assertIn("/sub/", self.snap.lan.url_masked)
        self.assertTrue(self.snap.lan.token_masked.startswith("d1e2"))
        self.assertEqual(self.snap.lan.refreshed_at, 1795791790.0)


# =========================================================================== Hysteria2 实测值
class Hysteria2RealLayoutTests(unittest.TestCase):
    def setUp(self):
        self.snap = Hysteria2ClientAdapter(hysteria_fixture()).probe()

    def test_engine_version_from_banner(self):
        self.assertEqual(self.snap.engine_version, "v2.12.3")

    def test_project_version_missing(self):
        self.assertEqual(self.snap.project_version, "")
        self.assertIn("project_version", self.snap.field_errors)

    def test_service_inactive_but_installed(self):
        self.assertEqual(self.snap.service_status, "inactive")
        self.assertTrue(self.snap.installed)
        self.assertEqual(self.snap.status, "ok")

    def test_nodes(self):
        self.assertEqual(self.snap.node_count, 1)
        self.assertEqual(self.snap.nodes[0]["status"], "active")

    def test_inbounds_declared_not_listening(self):
        # hysteria-client 没在跑；机器上那两个 realm-lab 的 hysteria 进程不属于本客户端
        ports = sorted(i["port"] for i in self.snap.inbounds)
        self.assertEqual(ports, [26542, 26543])
        self.assertTrue(all(i["state"] == "declared" for i in self.snap.inbounds))

    def test_no_lan_distribution_but_lan_inbounds_are_explained(self):
        self.assertFalse(self.snap.lan.supported)
        self.assertIn("没有局域网配置分发", self.snap.lan.notes)
        self.assertIn("26542", self.snap.lan.notes)

    def test_config_path_from_unit_execstart(self):
        self.assertEqual(self.snap.config_path, "/root/catmi/hy2_client/current.yaml")


# =========================================================================== 失败隔离
class FailureIsolationTests(unittest.TestCase):
    def test_one_client_failing_does_not_affect_others(self):
        reg = ClientRegistry()
        bad = xray_fixture()
        bad.fail_on = "systemctl"
        reg.register(XrayClientAdapter(bad))
        reg.register(MihomoClientAdapter(mihomo_fixture()))
        reg.register(SingBoxClientAdapter(singbox_fixture()))
        reg.register(Hysteria2ClientAdapter(hysteria_fixture()))
        out = reg.refresh_all()
        c = out["clients"]
        self.assertEqual(c["xray"]["status"], "failed")
        self.assertIn("ssh", c["xray"]["error"].lower())
        self.assertEqual(c["mihomo"]["status"], "ok")
        self.assertEqual(c["sing-box"]["status"], "ok")
        self.assertEqual(c["hysteria2"]["status"], "ok")
        self.assertEqual(out["summary"]["failed"], 1)
        self.assertEqual(out["summary"]["ok"], 3)

    def test_single_refresh_returns_its_own_summary(self):
        reg = ClientRegistry()
        reg.register(SingBoxClientAdapter(singbox_fixture()))
        snap = reg.refresh_one("sing-box")
        self.assertEqual(snap.status, "ok")
        self.assertEqual(snap.node_count, 48)

    def test_registry_does_not_share_data_between_adapters(self):
        """两个客户端各自的 48 / 14 节点数不能互相串（没有全局缓存）。"""
        reg = ClientRegistry()
        reg.register(MihomoClientAdapter(mihomo_fixture()))
        reg.register(SingBoxClientAdapter(singbox_fixture()))
        out = reg.refresh_all()
        self.assertEqual(out["clients"]["mihomo"]["node_count"], 14)
        self.assertEqual(out["clients"]["sing-box"]["node_count"], 48)


# =========================================================================== 脱敏
class RedactionTests(unittest.TestCase):
    def test_json_secrets_redacted(self):
        text = json.dumps({
            "uuid": "9e777a17-cedd-490d-b0f7-ec6375c5db44",
            "password": "d57e8933-bbe1-4d09",
            "secret": "MIHOMO-SECRET",
            "auth": "HY2-AUTH",
            "obfs": {"password": "OBFS-PASS"},
            "server": "203.0.113.10",
        })
        out = redact.redact_text(text)
        for secret in ("9e777a17", "d57e8933", "MIHOMO-SECRET", "HY2-AUTH",
                       "OBFS-PASS"):
            self.assertNotIn(secret, out["text"])
        self.assertIn("203.0.113.10", out["text"])   # 非密钥保留
        self.assertGreaterEqual(out["count"], 4)
        self.assertIn("uuid", out["keys"])

    def test_pem_private_key_redacted(self):
        text = ("-----BEGIN PRIVATE KEY-----\n"
                "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----\n"
                "port: 443\n")
        out = redact.redact_text(text)
        self.assertNotIn("MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", out["text"])
        self.assertIn("<redacted>", out["text"])
        self.assertIn("private_key", out["keys"])

    def test_url_path_token_redacted(self):
        text = ('{"url": "http://127.0.0.1:19100/sub/'
                'b1c2d3e4f5061728394a5b6c7d8e9f01"}')
        out = redact.redact_text(text)
        self.assertNotIn("b1c2d3e4f5061728394a5b6c7d8e9f01", out["text"])
        self.assertIn("url_token", out["keys"])

    def test_yaml_obfs_password_redacted(self):
        out = redact.redact_text(HY2_CFG)
        self.assertNotIn("HY2-OBFS-SECRET", out["text"])
        self.assertNotIn("HY2-SECRET-AUTH", out["text"])
        self.assertIn("hxicc.catmicos.dpdns.org", out["text"])

    def test_redaction_is_stable_and_keeps_line_count(self):
        out = redact.redact_text(HY2_CFG)
        self.assertEqual(len(out["text"].splitlines()), len(HY2_CFG.splitlines()))
        self.assertTrue(out["text"].endswith("\n"))   # 结尾换行也保持原样

    def test_redaction_rules_published(self):
        rules = redact.redaction_rules()
        self.assertIn("password", rules["keyword_rules"])
        self.assertEqual(rules["default"], "redacted")


class ConfigPayloadTests(unittest.TestCase):
    def _bundle(self):
        return {
            "client_id": "xray", "install_dir": "/opt/xray-browser-dialer",
            "config_path": "/opt/xray-browser-dialer/runtime/xray-client.json",
            "kind": "xray-json",
            "files": [{"path": "/a.json", "size": 20, "readable": True,
                       "truncated": False}],
            "text": '{\n "uuid": "UUID-SECRET",\n "port": 1080\n}',
            "summary": {"listener_count": 1},
            "notes": [],
        }

    def test_redacted_by_default(self):
        from pcc.api_clients import config_payload
        out = config_payload(self._bundle(), reveal=False)
        self.assertTrue(out["redacted"])
        self.assertFalse(out["revealed"])
        self.assertNotIn("UUID-SECRET", out["preview"])
        self.assertIn("1080", out["preview"])
        self.assertGreater(out["redactions"], 0)
        self.assertIn("uuid", out["redacted_keys"])
        self.assertIsNotNone(out["redaction_rules"])

    def test_reveal_returns_raw(self):
        from pcc.api_clients import config_payload
        out = config_payload(self._bundle(), reveal=True)
        self.assertTrue(out["revealed"])
        self.assertIn("UUID-SECRET", out["preview"])
        self.assertEqual(out["redactions"], 0)
        self.assertIsNone(out["redaction_rules"])

    def test_shape(self):
        from pcc.api_clients import config_payload
        out = config_payload(self._bundle(), reveal=False)
        for key in ("read_only", "raw_bytes", "preview_bytes", "preview", "files",
                    "summary", "truncated", "checked_at"):
            self.assertIn(key, out, key)
        self.assertTrue(out["read_only"])
        # raw_bytes 是文件在目标机上的真实字节数之和（不是拼好的预览长度）
        self.assertEqual(out["raw_bytes"], 20)
        self.assertEqual(out["files"][0]["size"], 20)


# =========================================================================== 配置摘要
class SummaryTests(unittest.TestCase):
    def test_xray_summary(self):
        f = xray_fixture()
        cfg = f.files["/opt/xray-browser-dialer/runtime/xray-client.json"][1]
        s = redact.summarize_config("xray-json",
                                    {"/opt/xray-browser-dialer/runtime/xray-client.json": cfg})
        self.assertEqual(len(s["listeners"]), 4)
        self.assertEqual(s["outbound_count"], 3)
        self.assertEqual(s["rules_count"], 4)

    def test_singbox_summary_counts_node_outbounds(self):
        f = singbox_fixture()
        texts = {p: t[1] for p, t in f.files.items() if "/conf/" in p}
        s = redact.summarize_config("singbox-json", texts)
        self.assertEqual(s["outbound_count"], 49)      # 48 节点 + 1 selector
        self.assertEqual(s["node_outbound_count"], 48)
        self.assertEqual(s["rules_count"], 5)

    def test_mihomo_summary(self):
        f = mihomo_fixture()
        cfg = f.files["/root/catmi/mihomo-client/conf/config.yaml"][1]
        s = redact.summarize_config("mihomo-yaml",
                                    {"/root/catmi/mihomo-client/conf/config.yaml": cfg})
        ports = sorted(i["port"] for i in s["listeners"])
        self.assertEqual(ports, [1053, 7890, 9090])
        self.assertEqual(s["provider_count"], 1)
        self.assertEqual(s["group_count"], 2)
        self.assertEqual(s["rules_count"], 3)

    def test_hysteria_summary(self):
        s = redact.summarize_config("hysteria-yaml",
                                    {"/root/catmi/hy2_client/current.yaml": HY2_CFG})
        ports = sorted(i["port"] for i in s["listeners"])
        self.assertEqual(ports, [26542, 26543])
        self.assertEqual(s["extras"]["obfs"], "salamander")
        self.assertEqual(s["extras"]["server"], "203.0.113.10:59860-59875")

    def test_yaml_get_respects_nesting(self):
        text = "a:\n  b: 1\n    c: 2\nx: 9\n"
        self.assertEqual(redact.yaml_get(text, ["a", "b"]), "1")
        self.assertEqual(redact.yaml_get(text, ["x"]), "9")
        self.assertEqual(redact.yaml_get(text, ["b"]), "")

    def test_yaml_counts_ignore_nested_lists(self):
        text = ("proxies:\n- name: a\n  use:\n  - nested\n- name: b\n"
                "rules:\n- x\n- y\n")
        self.assertEqual(redact.yaml_count_list_items(text, "proxies"), 2)
        self.assertEqual(redact.yaml_count_list_items(text, "rules"), 2)


if __name__ == "__main__":
    unittest.main()
