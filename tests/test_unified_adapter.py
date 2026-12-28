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
    def test_share_and_set_endpoint_argv(self):
        # SB 分享已在 sbcli 内包层，PCC 只调 sbcli JSON 子命令
        self.assertEqual(
            adapter.get('sing-box').command('share_create'),
            ['python3', '/root/catmi/sing-box/conf/sbcli.py', '--json',
             'share', 'create-all'])
        self.assertEqual(
            adapter.get('sing-box').command('share_list'),
            ['python3', '/root/catmi/sing-box/conf/sbcli.py', '--json',
             'share', 'list'])
        # sbcli 全局 --json 已在前缀，status 后不能再带 --json（argparse 拒绝）
        self.assertEqual(adapter.get('sing-box').command('status')[-1],
                         'status')
        # 四内核 set-endpoint 映射到各自原生 CLI；HY2 如实标注不支持
        self.assertEqual(adapter.get('xray').command('set_endpoint')[-3:],
                         ['server', 'node', 'set-endpoint'])
        self.assertEqual(
            adapter.get('sing-box').command('set_endpoint')[-2:],
            ['node', 'set-endpoint'])
        self.assertEqual(
            adapter.get('mihomo').command('set_endpoint')[-2:],
            ['node', 'set-endpoint'])
        self.assertEqual(
            adapter.get('hysteria2').command('set_endpoint')[-4:],
            ['server', 'node', 'set-endpoint', '--json'])
        self.assertIn('UNSUPPORTED', adapter.get('hysteria2').notes)
        for pid in ('xray', 'sing-box', 'mihomo'):
            self.assertEqual(
                adapter.get(pid).command('capabilities')[-1], 'capabilities')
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
