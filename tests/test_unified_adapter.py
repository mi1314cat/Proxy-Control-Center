import sys, os, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'server'))
from pcc import adapter, argo_matrix, four_in_one

class TestUnified(unittest.TestCase):
    def test_seven_projects(self):
        self.assertEqual(len(adapter.ADAPTERS), 7)
        for pid in ('xray','sing-box','mihomo','hysteria2','share-service','argo','catsafety'):
            self.assertIn(pid, adapter.ADAPTERS)
    def test_dry_run_no_shell(self):
        r = adapter.run('xray', 'status', dry_run=True)
        self.assertTrue(r['ok']); self.assertEqual(r['argv'][0], 'xcore')
    def test_unknown_action(self):
        with self.assertRaises(KeyError):
            adapter.get('argo').command('nope')
    def test_matrix(self):
        self.assertTrue(argo_matrix.check('xray','vless','ws')['tunnel'])
        self.assertFalse(argo_matrix.check('xray','vless','reality')['tunnel'])
        self.assertFalse(argo_matrix.check('hysteria2','hysteria2','udp')['tunnel'])
        self.assertEqual(argo_matrix.tunnelable('hysteria2'), [])
    def test_four_in_one_plan(self):
        p = four_in_one.plan('full')
        self.assertTrue(p['ok']); self.assertEqual(len(p['steps']), 24)
        self.assertFalse(four_in_one.plan('nope')['ok'])
if __name__ == '__main__':
    unittest.main()
