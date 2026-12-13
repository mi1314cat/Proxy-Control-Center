"""供应链 pin：安装器只认发布版 tag，联网兜底只认 sha256。

这些是**脚本级**测试：`source install.sh` / `source proxyctl`（两者都有 source 保护，
不会跑主流程、不会真的安装），用假的 `git` / `curl` 记录调用参数并模拟网络产物。
覆盖点：
  1. 默认 pin 指向发布版 tag（不是 main）
  2. `resolve_src()` 联网取码时带 `--branch <tag>`，并把解析出的提交记进 SRC_COMMIT
  3. `PCC_PIN_SHA` 与实际提交不一致 → 拒绝（退出非 0，且不落 SRC_DIR）
  4. `proxyctl` 本机没有安装器时，**没有 sha256 就拒绝**，不下载
  5. 下载内容和期望 sha256 不一致 → 拒绝执行
  6. 校验通过 → 才执行
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")
PROXYCTL = os.path.join(ROOT, "proxyctl")

FAKE_GIT = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_GIT_LOG"
if [[ "${1:-}" == "clone" ]]; then
  dest=""
  for a in "$@"; do dest="$a"; done
  mkdir -p "$dest/.git"
  printf '%s\\n' "${FAKE_GIT_SHA:-deadbeef}" > "$dest/.git/HEAD_SHA"
  exit 0
fi
if [[ "${1:-}" == "-C" ]]; then
  dir="$2"; shift 2
  if [[ "${1:-}" == "rev-parse" ]]; then cat "$dir/.git/HEAD_SHA" 2>/dev/null && exit 0; fi
  exit 1
fi
exit 0
"""

FAKE_CURL = """#!/usr/bin/env bash
out=""
prev=""
for a in "$@"; do
  [[ "$prev" == "-o" ]] && out="$a"
  prev="$a"
done
printf '%s\\n' "$*" >> "$FAKE_CURL_LOG"
[[ -n "$out" ]] || exit 2
cp "${FAKE_CURL_BODY:?}" "$out"
exit 0
"""


def run_bash(script_path: str, snippet: str, env: dict | None = None,
             cwd: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    script = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(script_path), snippet)
    e = {**os.environ, "NO_COLOR": "1"}
    for k in ("PCC_SRC", "PCC_PIN_REF", "PCC_PIN_SHA", "PCC_INSTALLER_SHA256",
              "PCC_INSTALLER_URL", "PCC_SRC_COMMIT"):
        e.pop(k, None)
    if env:
        e.update(env)
    return subprocess.run(["bash", "-c", script], input="", text=True,
                          capture_output=True, env=e, cwd=cwd, timeout=timeout)


class PinDefaultsTest(unittest.TestCase):
    def test_default_pin_is_a_release_tag_not_main(self):
        r = run_bash(INSTALL_SH, 'printf "%s\\n" "${PCC_PIN_REF}"')
        self.assertEqual(r.returncode, 0, r.stderr)
        ref = r.stdout.strip()
        self.assertNotEqual(ref, "main")
        self.assertTrue(ref.startswith("pcc-v"), f"默认 pin 应是发布 tag，实际: {ref!r}")

    def test_source_tree_is_used_directly_without_network(self):
        if shutil.which("git") is None or not os.path.exists(os.path.join(ROOT, ".git")):
            # install.sh 的 SRC_COMMIT 来自 `git -C <repo> rev-parse HEAD`；没有 git/没有 .git
            # 时它按设计回落成 "unknown"（安装器允许打包目录），这条断言就没有意义了。
            self.skipTest("缺 git 或 .git：源码提交无法解析（容器门禁里两者都有，不会跳过）")
        r = run_bash(INSTALL_SH, 'resolve_src; printf "%s\\n" "$SRC_DIR"; printf "%s\\n" "$SRC_COMMIT"')
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [x for x in r.stdout.strip().splitlines() if x]
        self.assertEqual(os.path.realpath(lines[0]), os.path.realpath(ROOT))
        # 仓库内运行 → commit 必须来自 git，不能是空
        self.assertTrue(lines[1] and lines[1] != "unknown", f"SRC_COMMIT 应可解析: {lines[1]!r}")


class ResolveSrcNetworkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-sc-test-")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name, body in (("git", FAKE_GIT), ("curl", FAKE_CURL)):
            p = os.path.join(self.bin, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write(body)
            os.chmod(p, 0o755)
        # 复制 install.sh 到没有 server/main.py 的目录，才会走"联网取码"分支
        self.isolated = os.path.join(self.tmp, "iso")
        os.makedirs(self.isolated)
        self.iso_install = os.path.join(self.isolated, "install.sh")
        shutil.copy2(INSTALL_SH, self.iso_install)
        self.git_log = os.path.join(self.tmp, "git.log")
        self.curl_log = os.path.join(self.tmp, "curl.log")
        self.env = {
            "PATH": self.bin + os.pathsep + os.environ["PATH"],
            "FAKE_GIT_LOG": self.git_log,
            "FAKE_GIT_SHA": "cafebabe" * 5,
            "FAKE_CURL_LOG": self.curl_log,
            "TMPDIR": self.tmp,
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _git_args(self) -> list[str]:
        if not os.path.exists(self.git_log):
            return []
        with open(self.git_log, encoding="utf-8") as fh:
            return [l for l in fh.read().splitlines() if l]

    def test_clone_uses_branch_and_records_commit(self):
        r = run_bash(self.iso_install,
                     'resolve_src; printf "DIR=%s\\n" "$SRC_DIR"; printf "COMMIT=%s\\n" "$SRC_COMMIT"',
                     env=self.env, cwd=self.isolated)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("COMMIT=" + "cafebabe" * 5, r.stdout)
        clones = [a for a in self._git_args() if a.startswith("clone")]
        self.assertTrue(clones, f"没有调用 git clone: {self._git_args()}")
        self.assertTrue(any("--branch" in a for a in clones), f"clone 缺少 --branch: {clones}")
        self.assertTrue(any("pcc-v" in a for a in clones), f"clone 没带发布 tag: {clones}")

    def test_pin_sha_mismatch_is_rejected(self):
        env = dict(self.env)
        env["PCC_PIN_SHA"] = "0" * 40
        r = run_bash(self.iso_install,
                     'resolve_src; printf "SHOULD-NOT-REACH\\n"',
                     env=env, cwd=self.isolated)
        self.assertNotEqual(r.returncode, 0, "sha 不一致却继续安装")
        self.assertIn("校验失败", r.stderr)
        self.assertNotIn("SHOULD-NOT-REACH", r.stdout)

    def test_pin_sha_match_is_accepted(self):
        env = dict(self.env)
        env["PCC_PIN_SHA"] = "cafebabe" * 5
        r = run_bash(self.iso_install,
                     'resolve_src; printf "COMMIT=%s\\n" "$SRC_COMMIT"',
                     env=env, cwd=self.isolated)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("COMMIT=" + "cafebabe" * 5, r.stdout)


class ProxyctlFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-pctl-test-")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        p = os.path.join(self.bin, "curl")
        with open(p, "w", encoding="utf-8") as f:
            f.write(FAKE_CURL)
        os.chmod(p, 0o755)
        self.body = os.path.join(self.tmp, "installer_body.sh")
        with open(self.body, "w", encoding="utf-8") as f:
            f.write('#!/usr/bin/env bash\necho RAN > "%s/marker"\n' % self.tmp)
        self.log = os.path.join(self.tmp, "curl.log")
        self.env = {
            "PATH": self.bin + os.pathsep + os.environ["PATH"],
            "FAKE_CURL_LOG": self.log,
            "FAKE_CURL_BODY": self.body,
            "TMPDIR": self.tmp,
            "ROOT": self.tmp,
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_without_sha_refuses_and_does_not_download(self):
        r = run_bash(PROXYCTL, 'fetch_remote_installer --mode update', env=self.env, cwd=self.tmp)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("PCC_INSTALLER_SHA256", r.stderr)
        self.assertFalse(os.path.exists(self.log), "没有 sha256 仍然发起了下载")

    def test_wrong_sha_refuses_and_does_not_execute(self):
        env = dict(self.env)
        env["PCC_INSTALLER_SHA256"] = "f" * 64
        r = run_bash(PROXYCTL, 'fetch_remote_installer --mode update', env=env, cwd=self.tmp)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("校验失败", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "marker")), "校验失败却执行了下载体")

    def test_matching_sha_executes(self):
        import hashlib
        with open(self.body, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        env = dict(self.env)
        env["PCC_INSTALLER_SHA256"] = digest
        r = run_bash(PROXYCTL, 'fetch_remote_installer --mode update', env=env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "marker")), "校验通过却没有执行")


class BuildInfoTest(unittest.TestCase):
    def test_commit_never_written_empty(self):
        with open(INSTALL_SH, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("pin=%s", text, "BUILD_INFO 未记录 pin")
        self.assertIn('ucommit="unknown"', text, "更新路径缺少 commit 兜底，会写空")
        self.assertIn('commit="unknown"', text, "首次安装路径缺少 commit 兜底，会写空")


if __name__ == "__main__":
    unittest.main()
