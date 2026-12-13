"""仓库级隐私门禁（红线）：提交里**不得**出现用户服务器的真实信息。

对应 ``scripts/check_no_env_leak.py`` 与 ``docs/00-repo-hygiene.md``。

三条断言：
1. 门禁脚本存在、能在**当前工作树**上跑通并以 0 退出（这是 CI/发版前的最后一道闸）；
2. 门禁**真的会抓**：用运行时拼出来的假真实值喂给 ``scan_text()``，必须命中；
   否则"永远 0 退出"的门禁等于没有门禁；
3. 门禁**不会**把命中的原文写进输出（否则它自己就把真实信息写进了 CI 日志）。

注意：本文件里的"假真实值"一律用字符串拼接生成，**源码里不留字面量** ——
否则本文件自己就会被门禁命中。
"""

import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATE = os.path.join(ROOT, "scripts", "check_no_env_leak.py")


def _git_view_available() -> bool:
    """门禁默认按 `git ls-files --cached --others --exclude-standard` 列文件
    （= 这次 push 会带上去的东西），因此天然跳过 .gitignore 里的私有交接文档。

    没有 git 或没有 .git 时它退化成 `os.walk` 全目录扫描，会把 `docs/HANDOFF.md`
    这类**故意 gitignore 掉的真机材料**也扫进来 → 门禁假红。这不是代码泄漏。
    """
    return shutil.which("git") is not None and os.path.exists(os.path.join(ROOT, ".git"))


def _load_gate():
    spec = importlib.util.spec_from_file_location("check_no_env_leak", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GateOnWorkingTreeTests(unittest.TestCase):
    """门禁在当前工作树上必须是绿的。"""

    def test_gate_script_is_executable_python(self):
        self.assertTrue(os.path.isfile(GATE), f"缺门禁脚本: {GATE}")

    def test_gate_passes_on_this_working_tree(self):
        if not _git_view_available():
            self.skipTest(
                "缺 git 或 .git：门禁没有 git 视角，会退化成全目录扫描并把 "
                ".gitignore 挡住的私有交接文档（docs/HANDOFF.md）也算进来；"
                "容器门禁（tests/Dockerfile 装了 git 并挂载 .git）上不会跳过")
        proc = subprocess.run(
            [sys.executable, GATE], cwd=ROOT, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0,
                         "仓库里还有用户服务器的真实信息：\n" + proc.stdout + proc.stderr)
        self.assertIn("干净", proc.stdout)

    def test_gate_is_wired_into_gitignore_for_handoff_docs(self):
        """交接类文档必须被 .gitignore 挡住（真机地址就写在里面）。"""
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as fh:
            ignored = fh.read()
        for pattern in ("docs/HANDOFF.md", "**/*.local.md", "docs/local/"):
            self.assertIn(pattern, ignored, f".gitignore 少了 {pattern}")


class DetectorCatchesRealValuesTests(unittest.TestCase):
    """门禁本身必须抓得住 —— 样例值全部运行时拼接，源码不留字面量。"""

    @classmethod
    def setUpClass(cls):
        cls.gate = _load_gate()

    def assertHit(self, text, keyword):
        hits = self.gate.scan_text(text)
        self.assertTrue(hits, f"没抓到：{keyword}")
        self.assertTrue(any(keyword in cat for _no, cat, _hint in hits),
                        f"命中的类别里没有 {keyword}：{[c for _n, c, _h in hits]}")

    def test_catches_user_public_ipv4(self):
        self.assertHit("PANEL=" + "107." + "173.154." + "7:8788\n", "公网IP")

    def test_catches_user_lan_subnet(self):
        self.assertHit("curl http://" + "192.168.1." + "9:8788/api/health\n", "内网IP")

    def test_catches_user_ipv6_tunnel(self):
        self.assertHit("url http://[" + "2001:" + "470:c:c22]:9443/\n", "IPv6")

    def test_catches_any_public_ipv6(self):
        self.assertHit("url http://[" + "2401" + ":" + "2660" + ":1000:6c8" + "]:9443/\n", "IPv6")

    def test_private_list_catches_arbitrary_domain(self):
        """门禁本身不能硬编码用户的真实域名（那等于把指纹写进公网仓库），
        所以任意域名靠本地私有清单 ``.leak-extra.txt`` 补充；这里验证该通路有效。"""
        import re
        import tempfile
        gate = self.gate
        fd, path = tempfile.mkstemp(suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("node-" + "abc.hidden" + ".tld\n")
            gate.EXTRA_FILE = pathlib.Path(path)
            gate.COMPILED = ([(re.compile(p), c, h) for p, c, h in gate.PATTERNS]
                             + gate._extra_patterns())
            hits = gate.scan_text("sni: node-abc.hidden.tld\n")
        finally:
            os.unlink(path)
            gate.COMPILED = [(re.compile(p), c, h) for p, c, h in gate.PATTERNS] + gate._extra_patterns()
        self.assertTrue(any("私有清单" in c for _n, c, _h in hits), f"私有清单没生效: {hits}")

    def test_catches_user_id_number_in_domain(self):
        self.assertHit("https://node-x." + "689" + "6698" + ".xyz/\n", "标识数字")

    def test_catches_vps_provider_name_any_case(self):
        self.assertHit("host " + "Rack" + "Nerd-75e0e8\n", "主机名")

    def test_catches_distro_name_used_as_hostname(self):
        self.assertHit("2026-12-06T18:44:35-08:00 " + "armbian" + " systemd[1]: x\n", "主机名")


class DetectorKeepsDocsReadableTests(unittest.TestCase):
    """占位地址 / 正常文档写法不能被误报，否则没人愿意留这道门禁。"""

    @classmethod
    def setUpClass(cls):
        cls.gate = _load_gate()

    def test_placeholders_are_clean(self):
        text = ("198.51.100.10 192.0.2.20 2001:db8::1 2001:db8::c22 "
                "node-a.example.com node-b.example.org server-a client-a 10.0.0.10\n")
        self.assertEqual(self.gate.scan_text(text), [])

    def test_public_dns_and_timestamps_are_clean(self):
        text = ("dns 2001:4860:4860::8888 / 2606:4700:4700::1111\n"
                "2026-12-03T02:47:46-08:00 server-a xrayls[1]: ok\n")
        self.assertEqual(self.gate.scan_text(text), [])

    def test_distro_name_alone_is_clean(self):
        # "客户端机跑 Armbian aarch64" 是正常技术写法，不是主机名
        self.assertEqual(self.gate.scan_text("client: Armbian 24.5 / aarch64\n"), [])

    def test_report_never_echoes_the_original_value(self):
        secret = "107." + "173.154." + "178"
        hits = self.gate.scan_text("PANEL=" + secret + ":8788\n")
        self.assertTrue(hits)
        rendered = repr(hits) + str(self.gate.main.__doc__ or "")
        self.assertNotIn(secret, rendered, "门禁报告里出现了原文，等于把真实信息写进日志")


if __name__ == "__main__":
    unittest.main()
