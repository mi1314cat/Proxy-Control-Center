"""`install.sh` 的 `wait_for`：进程已退出/已回收时**静默成功**。

现场（2026-12-11 全新安装验收，安装其实是成功的）控制台里出现：

    /dev/fd/63: line 488: wait_for: No record of process 345287

`wait_for` 不是脚本函数名，而是 bash 内部的 job-control 函数名 —— 它意味着
脚本对一个"已经没有 job 记录"的 pid 调了 `wait`（tee / 兜底 killer 已经先退出
并被回收）。这行会被 tee 抄进安装日志，用户看到"安装成功"旁边挂着一行
No record of process，以为装坏了。另一变体是
`wait: pid N is not a child of this shell`。

判据：两条都必须**不出现**，且函数返回 0（"已经结束"就是成功）。
真子进程的退出码仍然要如实传出去（不能把失败吞成成功）。
"""
from __future__ import annotations

import os
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")

#: 两条 bash job-control 噪音（不同 bash 版本措辞不同，见模块注释）
NOISE = ("No record of process", "is not a child of this shell", "no such job")


class WaitForTests(unittest.TestCase):
    def run_shell(self, body: str) -> subprocess.CompletedProcess:
        prelude = f"""set -uo pipefail
export PCC_NO_NET_PROBE=1
export PCC_INSTALL_LOG_DIR=/tmp/pcc-wait-for-$$
source {INSTALL_SH!r}
"""
        env = {**os.environ, "NO_COLOR": "1", "PCC_NO_NET_PROBE": "1"}
        return subprocess.run(["bash", "-c", prelude + body], capture_output=True,
                              text=True, env=env, timeout=120)

    def assert_silent_ok(self, proc: subprocess.CompletedProcess) -> None:
        both = (proc.stdout or "") + (proc.stderr or "")
        for word in NOISE:
            self.assertNotIn(word, both, f"不该出现 job-control 噪音：\n{both}")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    # -- 正常子进程：退出码如实传出去 -------------------------------------
    def test_returns_real_exit_code_of_child(self):
        proc = self.run_shell("""
sleep 0.05 & c=$!
wait_for "$c"; echo "rc=$?"
""")
        self.assert_silent_ok(proc)
        self.assertIn("rc=0", proc.stdout)

    def test_propagates_nonzero_exit_code(self):
        proc = self.run_shell("""
bash -c 'exit 7' & c=$!
wait_for "$c"; echo "rc=$?"
""")
        both = (proc.stdout or "") + (proc.stderr or "")
        for word in NOISE:
            self.assertNotIn(word, both)
        self.assertIn("rc=7", proc.stdout, "真失败不许被吞成成功")

    def test_exit_code_survives_fifty_races(self):
        """**确定性**钉住：快退出的真失败，连续 50 次都不许把退出码吞成 0。

        2026-12-12 R5-T 在 1 核容器里抓到：`wait_for` 原来先 `kill -0` 探活，
        而 bash 的 SIGCHLD 处理可能已把子进程回收（内核里 pid 没了）→ `kill -0` 失败
        → `return 0`，把 rc=7 吞成 0（200 次里 30 次，15%）。单次那条用例靠运气才红，
        所以这里连跑 50 次全绿才算过；同时把另两条语义（已回收 → 0、不存在 → 0）钉在一起。
        """
        proc = self.run_shell("""
bad=0
for i in $(seq 1 50); do
  bash -c 'exit 7' & c=$!
  wait_for "$c"; rc=$?
  [[ "$rc" == 7 ]] || { bad=$((bad + 1)); echo "第 $i 次被吞成 rc=$rc"; }
done
echo "bad=$bad"
sleep 0.05 & c=$!
wait "$c" 2>/dev/null || true
wait_for "$c"; echo "reaped=$?"
wait_for 999999; echo "ghost=$?"
""")
        self.assert_silent_ok(proc)
        self.assertIn("bad=0", proc.stdout,
                      "50 次里只要有一次把 rc=7 吞成 0 就算失败：\n" + proc.stdout)
        self.assertIn("reaped=0", proc.stdout, "已回收的 pid 必须是静默成功")
        self.assertIn("ghost=0", proc.stdout, "从不存在的 pid 必须是静默成功")

    # -- 已退出 / 已回收：静默成功 ----------------------------------------
    def test_already_reaped_pid_is_silent_success(self):
        """被回收过的 pid（第二次 wait）：bash 会打 No record of process。"""
        proc = self.run_shell("""
sleep 0.05 & c=$!
wait "$c" 2>/dev/null || true      # 第一次：正常回收
wait_for "$c"; echo "rc=$?"        # 第二次：已经没有 job 记录
""")
        self.assert_silent_ok(proc)
        self.assertIn("rc=0", proc.stdout)

    def test_never_existed_pid_is_silent_success(self):
        proc = self.run_shell("""
wait_for 999999; echo "rc=$?"
""")
        self.assert_silent_ok(proc)
        self.assertIn("rc=0", proc.stdout)

    def test_non_child_pid_is_silent_and_does_not_hang(self):
        """非本 shell 子进程（这里用 $$ 自己）：wait 必然报错 → 当成功、不阻塞。"""
        proc = self.run_shell("""
start=$(date +%s)
wait_for $$; echo "rc=$?"
end=$(date +%s)
echo "elapsed=$((end - start))"
""")
        self.assert_silent_ok(proc)
        self.assertIn("rc=0", proc.stdout)
        self.assertIn("elapsed=0", proc.stdout, "不该真的去等一个 wait 不到的进程")

    def test_own_flag_zero_skips_wait_entirely(self):
        proc = self.run_shell("""
sleep 0.05 & c=$!
wait_for "$c" 0; echo "rc=$?"
wait_for "$c" 0; echo "rc2=$?"
""")
        self.assert_silent_ok(proc)
        self.assertIn("rc=0", proc.stdout)
        self.assertIn("rc2=0", proc.stdout)

    def test_invalid_arguments_are_noops(self):
        proc = self.run_shell("""
wait_for ""; echo "a=$?"
wait_for "not-a-pid"; echo "b=$?"
wait_for "-1"; echo "c=$?"
""")
        self.assert_silent_ok(proc)
        self.assertIn("a=0", proc.stdout)
        self.assertIn("b=0", proc.stdout)
        self.assertIn("c=0", proc.stdout)

    # -- 接线：所有 wait 都走 wait_for -------------------------------------
    def test_install_sh_waits_only_through_wait_for(self):
        """源码级钉住：install.sh 里不许再有裸 `wait "$pid"`。

        裸 wait 会重新引入两条 job-control 噪音（tee 先退出是**常态**，
        不是异常路径：写端一关它就读到 EOF 退出）。
        """
        with open(INSTALL_SH, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("wait_for() {", text, "wait_for 必须定义在 install.sh 里")
        # wait_for 自己的函数体里当然有一次 wait（那是唯一的合法位置）：
        # 把它整段摘掉再看，剩下的裸 wait 一个都不许有。
        start = text.index("wait_for() {")
        end = text.index("\n}\n", start) + 3
        outside = text[:start] + text[end:]
        raw = [ln.strip() for ln in outside.splitlines()
               if ln.strip().startswith("wait ") or ln.strip().startswith("wait \"")]
        self.assertEqual(raw, [], f"install.sh 里还有裸 wait：{raw}")
        self.assertGreaterEqual(text.count("wait_for "), 2,
                                "install_log_close 的 tee/killer 两处都要用 wait_for")


if __name__ == "__main__":
    unittest.main()
