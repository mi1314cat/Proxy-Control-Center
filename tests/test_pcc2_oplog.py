import os, stat, tempfile, unittest
from pcc2 import oplog
class OplogTest(unittest.TestCase):
    def test_record_read_redact(self):
        with tempfile.TemporaryDirectory() as d:
            oplog.record(d, "web", "login", True,
                         {"username": "admin", "password": "x",
                          "token": "y", "url": "https://example.com/?t=1"})
            oplog.record(d, "terminal", "argo deploy", False,
                         {"reason": "boom", "params": {"mode": "quick"}})
            logs = oplog.read(d, 10)
            self.assertEqual(len(logs), 2)
            self.assertNotIn("password", logs[0]["detail"])
            self.assertNotIn("token", logs[0]["detail"])
            self.assertNotIn("url", logs[0]["detail"])
            self.assertEqual(logs[1]["detail"]["reason"], "boom")
            mode = stat.S_IMODE(os.stat(os.path.join(d, "oplog.jsonl")).st_mode)
            self.assertEqual(mode, 0o600)
    def test_read_missing_and_limit(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(oplog.read(d), [])
            for i in range(5):
                oplog.record(d, "terminal", f"a{i}", True)
            self.assertEqual(len(oplog.read(d, 2)), 2)
            self.assertEqual(oplog.read(d, "bad")[-1]["action"], "a4")
if __name__ == "__main__":
    unittest.main()
