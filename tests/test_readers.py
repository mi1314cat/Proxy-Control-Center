"""Reader/parser tests using synthetic fixtures.

These parsers decide what the UI reports, so they are tested against the exact
shapes the original projects write (sample taken from the live deployment).
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "agent"))

from pcc_agent import readers  # noqa: E402


class MihomoListenerParserTests(unittest.TestCase):
    SAMPLE = """\
mixed-port: 7890
listeners:
- name: 🇺🇸 M-AnyTLS01-TLS
  type: anytls
  listen: 0.0.0.0
  port: 29382
  users:
    u: p
- name: M-Hysteria201-TLS
  type: hysteria2
  port: 29380
  certificate: /x.crt
- name: M-VLESS01-REALITY
  type: vless
  port: 29369
  network: tcp
dns:
  enable: true
"""

    def test_extracts_all_listeners(self):
        items = readers._yaml_listeners(self.SAMPLE)
        self.assertEqual(len(items), 3)
        names = [i.get("name") for i in items]
        self.assertIn("M-Hysteria201-TLS", names)
        self.assertIn("M-VLESS01-REALITY", names)

    def test_stops_at_next_toplevel_key(self):
        items = readers._yaml_listeners(self.SAMPLE)
        self.assertNotIn("dns", [i.get("name") for i in items])

    def test_protocol_mapping(self):
        self.assertEqual(readers._mihomo_protocol_from_type("anytls")[0], "anytls")
        self.assertEqual(readers._mihomo_protocol_from_type("hysteria2")[0], "hysteria2")
        self.assertEqual(readers._mihomo_protocol_from_type("ss")[0], "shadowsocks")
        self.assertEqual(readers._mihomo_protocol_from_type("vless")[2], "reality")

    def test_empty_input(self):
        self.assertEqual(readers._yaml_listeners(""), [])


class HysteriaListenParserTests(unittest.TestCase):
    def _write(self, text):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        self.addCleanup(os.unlink, path)
        return path

    def test_port_style(self):
        p = self._write("listen: :443\n")
        self.assertEqual(readers._hy2_listen(p), ("0.0.0.0", 443))

    def test_hostport_style(self):
        p = self._write("listen: 0.0.0.0:8443\n")
        self.assertEqual(readers._hy2_listen(p), ("0.0.0.0", 8443))

    def test_separate_port_key(self):
        p = self._write("listen: 0.0.0.0\nport: 1234\n")
        self.assertEqual(readers._hy2_listen(p), ("0.0.0.0", 1234))

    def test_ipv6_listen(self):
        p = self._write("listen: \"[::]:443\"\n")
        host, port = readers._hy2_listen(p)
        self.assertEqual(port, 443)


class EnvFileParserTests(unittest.TestCase):
    def test_quoted_values(self):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w") as fh:
            fh.write('A="x y"\nB=plain\n# comment\nC=\'q\'\n')
        self.addCleanup(os.unlink, path)
        env = readers._env_file(path)
        self.assertEqual(env["A"], "x y")
        self.assertEqual(env["B"], "plain")
        self.assertEqual(env["C"], "q")
        self.assertNotIn("# comment", env)


class SystemdStateTests(unittest.TestCase):
    def test_missing_unit_is_safe(self):
        # must never raise, and must not be confused with a running service
        state = readers.systemd_state("pcc-definitely-not-a-unit.service")
        self.assertIn(state, ("inactive", "failed", "n/a", "unknown", ""))

    def test_empty_unit(self):
        self.assertEqual(readers.systemd_state(""), "")


class XrayFlowTests(unittest.TestCase):
    def test_extracts_flow(self):
        inbound = {"settings": {"clients": [{"id": "x", "flow": "xtls-rprx-vision"}]}}
        self.assertEqual(readers._xray_flow(inbound), "xtls-rprx-vision")

    def test_no_clients(self):
        self.assertEqual(readers._xray_flow({}), "")


class SystemInfoTests(unittest.TestCase):
    def test_metrics_are_numeric_when_present(self):
        m = readers.metrics()
        for key in ("cpu", "mem", "disk"):
            if key in m and m[key] is not None:
                self.assertIsInstance(m[key], float)
                self.assertGreaterEqual(m[key], 0.0)
                self.assertLessEqual(m[key], 100.0)

    def test_detect_all_is_exception_free(self):
        data = readers.detect_all()
        self.assertIn("cores", data)
        self.assertIn("nodes", data)
        self.assertIn("enumerated", data)
        self.assertEqual(len(data["enumerated"]), len(readers.PROBES))
        for c in data["cores"]:
            self.assertIn("project_id", c)
            self.assertIn(c["role"], ("server", "client"))


if __name__ == "__main__":
    unittest.main()
