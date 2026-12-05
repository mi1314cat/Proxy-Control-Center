"""「默认单元没跑、实例单元在跑」这句提示的中文/语义测试（需求 1）。

用户反馈的原话：一进 HY2 工作区就看到
    default unit is inactive; 1 per-node unit(s) are active
——英文、没说清"这意味着什么"、语气像故障告警，而这个状态其实是**正常的**。

所以三件事都要钉住：
  1. 文案是中文、讲清"为什么正常、要不要管"，且**不再**出现原来那句英文；
  2. 它走 `status_note`（中性说明）而不是 `last_error`（告警/故障统计），
     前端才不会用告警语气渲染它；
  3. 通用渲染处（内核工作区概览）对"说明"和"错误"分开显示 —— 这条是**通用**的，
     不只 HY2 能用。
"""
from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

OLD_ENGLISH = re.compile(r"per-node unit|default unit is", re.IGNORECASE)
CJK = re.compile(r"[\u4e00-\u9fff]")


class FleetNoteTest(unittest.TestCase):
    def test_note_is_chinese_and_explains_it_is_normal(self):
        from pcc.readers import hy2_fleet_note
        note = hy2_fleet_note("inactive", 1, "tokyo")
        self.assertTrue(CJK.search(note), note)
        # 说清"哪两个单元、为什么这样、要不要管"
        self.assertIn("hysteria-server.service", note)
        self.assertIn("hysteria-server@tokyo.service", note)
        self.assertIn("正常", note)
        self.assertIn("节点", note)
        # 不再有原来那句英文
        self.assertIsNone(OLD_ENGLISH.search(note), note)

    def test_note_covers_the_other_states(self):
        from pcc.readers import hy2_fleet_note
        for state, word in (("failed", "失败"), ("absent", "没有安装"), ("inactive", "已停止")):
            note = hy2_fleet_note(state, 2, "osaka")
            self.assertIn(word, note, f"{state} → {note}")
            self.assertIn("2 个节点实例单元", note)

    def test_note_never_breaks_on_a_weird_node_name(self):
        from pcc.readers import hy2_fleet_note
        note = hy2_fleet_note("inactive", 1, "../../etc/passwd")
        self.assertIn("hysteria-server@<节点名>.service", note)
        self.assertNotIn("passwd", note)

    def test_note_is_not_filed_as_an_error(self):
        """`status_note` 与 `last_error` 分开落库/渲染，别把正常状态写进故障字段。"""
        from pcc.readers import CoreReport
        rep = CoreReport("hysteria2", "server")
        rep.note = "默认单元没跑是正常的"
        d = rep.to_dict()
        self.assertEqual(d["status_note"], "默认单元没跑是正常的")
        self.assertIsNone(d["last_error"])

    def test_probe_uses_the_helper_not_an_english_sentence(self):
        """源码自查：状态说明走 `hy2_fleet_note`；`note`/`last_error` 的赋值处不许再直接写英文。"""
        src_path = os.path.join(ROOT, "server", "pcc", "readers.py")
        with open(src_path, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("hy2_fleet_note(", src)
        assigned = re.findall(r"rep\.(?:note|last_error)\s*=\s*(.+)", src)
        for expr in assigned:
            self.assertIsNone(OLD_ENGLISH.search(expr),
                              f"readers.py 还在给状态字段写英文串：{expr.strip()}")


class FrontendWordingTest(unittest.TestCase):
    """前端自查：内核工作区要能渲染 `status_note`，且不残留那句英文。"""

    def _read(self, *parts: str) -> str:
        with open(os.path.join(ROOT, "web", "src", *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_kernel_workspace_renders_the_note(self):
        src = self._read("pages", "KernelWorkspace.tsx")
        self.assertIn("status_note", src)
        self.assertIsNone(OLD_ENGLISH.search(src))

    def test_api_type_exposes_the_note(self):
        src = self._read("lib", "api.ts")
        self.assertIn("status_note", src)

    def test_no_english_status_leaks_in_the_hy2_workspace(self):
        src = self._read("components", "Hy2Workspace.tsx")
        self.assertIsNone(OLD_ENGLISH.search(src))


class SchemaTest(unittest.TestCase):
    """`status_note` 是 v4 增列：老库升级后必须自动补列（幂等）。"""

    def test_cores_has_status_note_column_and_schema_bumped(self):
        import sqlite3
        import tempfile
        from pcc.config import CONFIG
        from pcc.db import SCHEMA_VERSION, Database

        old_role, old_data = CONFIG.role, os.environ.get("PCC_DATA_DIR")
        tmp = tempfile.mkdtemp(prefix="pcc-note-db-")
        try:
            CONFIG.role = "server"
            os.environ["PCC_DATA_DIR"] = os.path.join(tmp, "data")
            db = Database(os.path.join(tmp, "pcc.db"))
            db.init()
            cols = {r[1] for r in db.conn().execute("PRAGMA table_info(cores)")}
            self.assertIn("status_note", cols)
            self.assertGreaterEqual(SCHEMA_VERSION, 4)
            # 幂等：再 init 一次不报错、列还在
            db.init()
            cols = {r[1] for r in db.conn().execute("PRAGMA table_info(cores)")}
            self.assertIn("status_note", cols)
        finally:
            CONFIG.role = old_role
            if old_data is None:
                os.environ.pop("PCC_DATA_DIR", None)
            else:
                os.environ["PCC_DATA_DIR"] = old_data

    def test_old_database_gains_the_column(self):
        import sqlite3
        import tempfile
        from pcc.db import Database

        tmp = tempfile.mkdtemp(prefix="pcc-note-old-")
        path = os.path.join(tmp, "pcc.db")
        con = sqlite3.connect(path)
        con.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
            "INSERT INTO meta(key,value) VALUES('schema_version','3');"
            "CREATE TABLE cores (id INTEGER PRIMARY KEY AUTOINCREMENT, host_id TEXT NOT NULL,"
            " project_id TEXT NOT NULL, role TEXT NOT NULL, installed INTEGER NOT NULL DEFAULT 0,"
            " last_error TEXT, UNIQUE(host_id, project_id, role));"
        )
        con.commit()
        con.close()
        db = Database(path)
        db.init()
        cols = {r[1] for r in db.conn().execute("PRAGMA table_info(cores)")}
        self.assertIn("status_note", cols)


if __name__ == "__main__":
    unittest.main()


class HostCheckEndpointTests(unittest.TestCase):
    """回归：POST /api/hosts/{id}/check 曾把主机级动作丢进任务队列，
    导致 runner 报 'unknown project None' —— 连通性检查永远失败、
    清点也从不发生（用户看到的是过期数据）。现在改为就地执行 + 清点。
    """

    def test_check_does_not_create_task(self):
        import inspect
        from pcc import api_hosts
        src = inspect.getsource(api_hosts.register)
        self.assertIn("scan_host", src, "check 必须触发清点")
        self.assertNotIn('create_task("system.ping"', src,
                         "check 不能再把主机级动作塞进任务队列")
