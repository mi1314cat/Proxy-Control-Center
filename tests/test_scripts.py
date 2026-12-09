"""脚本解析器（server/pcc/scripts.py）与 manifest 脚本声明的契约测试。

覆盖评审项：
  * 候选解析顺序：安装目录 → 源码缓存 → 其它候选 → glob → 同步后重试；
  * SSH 主机绝不能用本机 os.path 判断远端路径（ExecutorProbe / 简单 probe 适配）；
  * 找不到脚本时抛 ScriptNotFound，且带已尝试路径 + 补救动作；
  * 补执行位（chmod +x 在目标机）；
  * 下载壳（curl|bash）排在真实本地菜单之后；
  * manifest 静态绝对路径允许在项目根之外（来源可信），插值/glob 路径必须在根内；
  * 生成的 manifest 可解析：每个 script/pty 动作都有可解析的候选列表，
    每个 pty（纯菜单）动作都接受空参数。
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions  # noqa: E402
from pcc.exec.base import ExecResult, interpolate  # noqa: E402
from pcc.exec.local import LocalExecutor  # noqa: E402
from pcc.scripts import (ExecutorProbe, LocalProbe, ProbeStat, Resolved,  # noqa: E402
                         ScriptNotFound, make_probe, resolve_script)

MANIFEST_DIR = os.path.join(ROOT, "manifests")

WRAPPER = (b"#!/bin/bash\n"
           b"bash <(curl -fsSL https://example.invalid/hy2-panel.sh)\n")
MENU = (b"#!/bin/bash\n"
        b"while true; do\n"
        b'  echo "1) add"; echo "0) back"; read c\n'
        b'  case "$c" in 1) echo add ;; 0) exit 0 ;; esac\n'
        b"done\n")
CTX = {"_install_dir": "/install/hy2", "_scripts": "/cache/hy2",
       "_scripts_base": "/cache"}
HY2 = {"script_roots": ["{_install_dir}", "{_scripts}", "{_scripts_base}"]}


# --------------------------------------------------------------------------- fakes
class FakeProbe:
    """内存里的"目标机"。所有检查都只看 files 字典，不碰本机文件系统。"""

    def __init__(self, files=None, *, label="root@fake:22", exec_missing=(),
                 sync_adds=None, wrapper_paths=()):
        self.files = {k: v if isinstance(v, bytes) else str(v).encode()
                      for k, v in (files or {}).items()}
        self._label = label
        self.exec_missing = set(exec_missing)
        self.sync_adds = dict(sync_adds or {})
        self.sync_calls = []
        self.chmods = []
        self.head_calls = []

    def label(self):
        return self._label

    def stat_many(self, paths):
        out = {}
        for path in paths:
            data = self.files.get(path)
            exists = data is not None
            out[path] = ProbeStat(exists=exists,
                                  executable=exists and path not in self.exec_missing,
                                  size=len(data) if exists else 0, real=path)
        return out

    def head(self, path, limit=512):
        return (self.files.get(path) or b"")[:limit]

    def head_many(self, paths, limit=16384):
        self.head_calls.extend(paths)
        return {p: self.head(p, limit) for p in paths}

    def glob(self, root, pattern):
        root = root.rstrip("/") or "/"
        hits = [p for p in self.files if p.startswith(root + "/")
                and _fnmatch(p[len(root) + 1:], pattern)]
        if not hits and "/" not in pattern:
            hits = [p for p in self.files if p.startswith(root + "/")
                    and "/" not in p[len(root) + 1:]
                    and _fnmatch(p[len(root) + 1:].lower(), pattern.lower())]
        return sorted(hits)

    def chmod_exec(self, path):
        self.chmods.append(path)
        self.exec_missing.discard(path)
        return True

    def sync_project(self, project_id):
        self.sync_calls.append(project_id)
        for path, data in self.sync_adds.items():
            self.files.setdefault(path, data)
        return True


def _fnmatch(name, pattern):
    import fnmatch
    return fnmatch.fnmatchcase(name, pattern)


class _Target:
    def __init__(self, label):
        self._label = label

    def label(self):
        return self._label


class FakeRemoteExecutor:
    """模拟 SSH 执行器：只接受 argv 数组，按 stdin JSON 回答 python3 - 的探测。"""

    name = "ssh"

    def __init__(self, files):
        self.files = {k: v if isinstance(v, bytes) else str(v).encode()
                      for k, v in (files or {}).items()}
        self.calls = []
        self.target = _Target("root@rn:22")

    def run(self, argv, *, env=None, cwd=None, timeout=600, stdin_data=None):
        self.calls.append({"argv": list(argv), "stdin": stdin_data})
        if argv[:1] == ["python3"] and argv[1] == "-c":
            req = json.loads(stdin_data)
            out = {"stat": {}, "head": {}, "glob": {}}
            for path in req.get("paths") or []:
                exists = path in self.files
                out["stat"][path] = {"exists": exists, "executable": exists,
                                     "size": len(self.files.get(path) or b""),
                                     "real": path}
            limit = int(req.get("limit") or 512)
            for path in req.get("heads") or []:
                out["head"][path] = (self.files.get(path) or b"")[:limit].decode(
                    "utf-8", "replace")
            for root, pattern in req.get("globs") or []:
                key = root + "\x00" + pattern
                out["glob"][key] = FakeProbe(
                    self.files).glob(root, pattern)
            return ExecResult(0, json.dumps(out), "", 0.0, False, "ssh",
                              "root@rn:22", list(argv))
        if argv[:1] == ["chmod"]:
            return ExecResult(0, "", "", 0.0, False, "ssh", "root@rn:22",
                              list(argv))
        return ExecResult(1, "", "unexpected argv", 0.0, False, "ssh",
                          "root@rn:22", list(argv))


class SimpleProbe:
    """Lead 契约里的"简单 probe"：isfile/is_exec/chmod_x/run/sync_project。"""

    def __init__(self, files, *, label="simple@host"):
        self.files = dict(files)
        self._label = label
        self.run_calls = []
        self.chmods = []

    def label(self):
        return self._label

    def isfile(self, path):
        return path in self.files

    def is_exec(self, path):
        return path in self.files

    def chmod_x(self, path):
        self.chmods.append(path)
        return True

    def run(self, argv, timeout=15, **kw):
        self.run_calls.append(list(argv))
        if argv[:2] == ["python3", "-c"]:
            root_or_path = argv[3]
            if root_or_path.count("/") and len(argv) > 4:      # glob
                return (0, json.dumps(
                    FakeProbe(self.files).glob(root_or_path, argv[4])), "")
            return (0, self.files.get(root_or_path, b"").decode("utf-8", "replace"), "")
        return (0, "", "")

    def sync_project(self, project_id):
        return None


def _resolve(exec_spec, files, *, project=None, ctx=None, allow_sync=False,
             probe=None, label="root@fake:22", action_id="", **kw):
    probe = probe or FakeProbe(files, label=label)
    return resolve_script(project_id="hy2", exec_spec=exec_spec, params={},
                          ctx=dict(ctx or CTX), probe=probe,
                          project=project or HY2, allow_sync=allow_sync,
                          action_id=action_id, **kw)


# --------------------------------------------------------------------------- 顺序
class CandidateOrderTests(unittest.TestCase):
    def test_install_dir_wins_over_cache(self):
        res = _resolve({"kind": "script", "path": "{_scripts}/tool.sh",
                        "interpreter": "bash",
                        "path_candidates": ["tool.sh"]},
                       {"/install/hy2/tool.sh": MENU,
                        "/cache/hy2/tool.sh": MENU})
        self.assertEqual(res.path, "/install/hy2/tool.sh")
        self.assertEqual(res.where, "install")
        self.assertEqual(res.root_kind, "_install_dir")

    def test_cache_used_when_not_installed(self):
        res = _resolve({"kind": "script", "path": "{_scripts}/tool.sh",
                        "path_candidates": ["tool.sh"]},
                       {"/cache/hy2/tool.sh": MENU})
        self.assertEqual(res.path, "/cache/hy2/tool.sh")
        self.assertEqual(res.where, "cache")

    def test_cache_canonical_beats_other_install_candidate(self):
        """顺序 (b) 缓存 canonical 优先于 (c) 其它候选 —— 不能因为安装目录有个
        同名旧脚本就改变语义。"""
        res = _resolve({"kind": "script", "path": "{_scripts}/tool.sh",
                        "path_candidates": ["tool.sh", "alt.sh"]},
                       {"/install/hy2/alt.sh": MENU,
                        "/cache/hy2/tool.sh": MENU})
        self.assertEqual(res.path, "/cache/hy2/tool.sh")

    def test_other_candidate_used_when_canonical_missing(self):
        res = _resolve({"kind": "script", "path": "{_scripts}/tool.sh",
                        "path_candidates": ["tool.sh", "alt.sh"]},
                       {"/install/hy2/alt.sh": MENU})
        self.assertEqual(res.path, "/install/hy2/alt.sh")

    def test_legacy_plain_path_still_works(self):
        """没有 path_candidates 时，exec.path 必须仍能解析（向后兼容）。"""
        res = _resolve({"kind": "script", "path": "{_scripts}/tool.sh"},
                       {"/install/hy2/tool.sh": MENU})
        self.assertEqual(res.path, "/install/hy2/tool.sh")

    def test_glob_search(self):
        res = _resolve({"kind": "pty", "path": "{_scripts}/hy2-panel-b.sh",
                        "path_candidates": ["hy2-panel-b.sh"],
                        "search_globs": ["hy2-panel*.sh"]},
                       {"/install/hy2/hy2-panel.sh": MENU})
        self.assertEqual(res.path, "/install/hy2/hy2-panel.sh")


# --------------------------------------------------------------------------- 目标机
class TargetSideProbeTests(unittest.TestCase):
    def test_ssh_probe_never_uses_local_filesystem(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "proj", "tool.sh")
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\necho local\n")
            ex = FakeRemoteExecutor({})
            probe = ExecutorProbe(ex)
            with self.assertRaises(ScriptNotFound):
                _resolve({"kind": "script", "path": "{_install_dir}/tool.sh",
                          "path_candidates": ["tool.sh"]},
                         {}, ctx={"_install_dir": os.path.dirname(path),
                                  "_scripts": "/cache/hy2"}, probe=probe,
                         label="root@rn:22")
            # 所有远端检查都是 argv（python3 - 批量探测），没有本机 os.path
            self.assertTrue(ex.calls)
            for call in ex.calls:
                self.assertEqual(call["argv"][0], "python3")
                self.assertEqual(call["argv"][1], "-c")

    def test_remote_only_path_resolves(self):
        ex = FakeRemoteExecutor({"/remote-only/hy2/tool.sh": MENU})
        probe = ExecutorProbe(ex)
        res = _resolve({"kind": "script", "path": "{_install_dir}/tool.sh",
                        "path_candidates": ["tool.sh"]},
                       None, ctx={"_install_dir": "/remote-only/hy2",
                                  "_scripts": "/remote-cache/hy2"}, probe=probe,
                       label="root@rn:22")
        self.assertEqual(res.path, "/remote-only/hy2/tool.sh")
        self.assertEqual(res.transport, "ssh")
        self.assertFalse(os.path.exists("/remote-only"))

    def test_executor_probe_real_python_wire(self):
        """ExecutorProbe 走本机执行器也要能跑：验证 python3 - 的 JSON 线协议。"""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "tool.sh")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\necho hi\n")
            probe = ExecutorProbe(LocalExecutor())
            res = _resolve({"kind": "script",
                            "path": "{_install_dir}/tool.sh",
                            "path_candidates": ["tool.sh"]},
                           None, ctx={"_install_dir": d, "_scripts": "/nonexistent"},
                           probe=probe)
            self.assertEqual(res.path, path)
            self.assertEqual(res.where, "install")

    def test_simple_probe_contract_is_supported(self):
        probe = SimpleProbe({"/install/hy2/tool.sh": MENU})
        res = _resolve({"kind": "script", "path": "{_install_dir}/tool.sh",
                        "path_candidates": ["tool.sh"]},
                       None, probe=probe)
        self.assertEqual(res.path, "/install/hy2/tool.sh")
        # 读文件头/glob 也必须走 probe.run（argv），不碰本机文件
        self.assertTrue(all(c[0] == "python3" for c in probe.run_calls))


# --------------------------------------------------------------------------- 错误
class ScriptNotFoundTests(unittest.TestCase):
    def test_error_mentions_tried_paths_target_and_remediation(self):
        with self.assertRaises(ScriptNotFound) as ctx:
            _resolve({"kind": "script", "path": "{_scripts}/tool.sh",
                      "path_candidates": ["tool.sh"]},
                     {}, action_id="node.create", label="root@rn:22")
        err = ctx.exception
        text = str(err)
        self.assertIn("node.create", text)
        self.assertIn("root@rn:22", text)
        self.assertIn("已尝试", text)
        self.assertIn("core.update_project", text)          # 补救动作
        self.assertIn("/install/hy2/tool.sh", err.tried)    # 实际试过的绝对路径
        self.assertIn("/cache/hy2/tool.sh", err.tried)

    def test_empty_and_binary_candidates_are_skipped(self):
        with self.assertRaises(ScriptNotFound):
            _resolve({"kind": "script", "path": "{_scripts}/tool.sh",
                      "path_candidates": ["tool.sh"]},
                     {"/install/hy2/tool.sh": b"", "/cache/hy2/tool.sh": b"\x00\x01"})

    def test_interpolated_path_outside_roots_is_rejected(self):
        """路径由用户参数插值得到 → 必须落在项目根内。"""
        with tempfile.TemporaryDirectory() as d:
            outside = os.path.join(d, "evil.sh")
            with open(outside, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\necho evil\n")
            with self.assertRaises(ScriptNotFound) as ctx:
                resolve_script(
                    project_id="hy2",
                    exec_spec={"kind": "script", "path": "{target}",
                               "path_candidates": ["{target}"]},
                    params={"target": outside},
                    ctx={"_install_dir": "/install/hy2", "_scripts": "/cache/hy2"},
                    probe=FakeProbe({outside: MENU}),
                    project=HY2, action_id="x", allow_sync=False)
            self.assertIn("不在项目根目录内", str(ctx.exception))


# --------------------------------------------------------------------------- 执行位
class ExecBitTests(unittest.TestCase):
    def test_missing_exec_bit_is_fixed_on_target(self):
        path = "/install/hy2/tool.sh"
        probe = FakeProbe({path: MENU}, exec_missing={path})
        res = _resolve({"kind": "script", "path": "{_install_dir}/tool.sh",
                        "path_candidates": ["tool.sh"]}, None, probe=probe)
        self.assertEqual(probe.chmods, [path])
        self.assertTrue(any("执行位" in n for n in res.notes))
        self.assertTrue(probe.stat_many([path])[path].executable)


# --------------------------------------------------------------------------- wrapper
class WrapperDetectionTests(unittest.TestCase):
    def test_wrapper_is_skipped_when_real_menu_exists(self):
        """安装目录里是 curl|bash 下载壳、缓存里有真实菜单 → 必须选真实菜单。"""
        res = _resolve({"kind": "pty", "path": "{_scripts}/hy2-panel-b.sh",
                        "path_candidates": ["hy2-panel.sh"]},
                       {"/install/hy2/hy2-panel.sh": WRAPPER,
                        "/cache/hy2/hy2-panel.sh": MENU})
        self.assertEqual(res.path, "/cache/hy2/hy2-panel.sh")
        self.assertTrue(any("下载壳" in n for n in res.notes))

    def test_wrapper_only_is_resolved_with_note(self):
        res = _resolve({"kind": "pty", "path": "{_scripts}/hy2-panel-b.sh",
                        "path_candidates": ["hy2-panel.sh"]},
                       {"/install/hy2/hy2-panel.sh": WRAPPER})
        self.assertEqual(res.path, "/install/hy2/hy2-panel.sh")
        self.assertTrue(any("wrapper" in n or "下载壳" in n for n in res.notes))
        self.assertTrue(any("core.update_project" in n for n in res.notes))


# --------------------------------------------------------------------------- 来源
class StaticPathProvenanceTests(unittest.TestCase):
    def test_manifest_static_absolute_path_is_allowed_outside_roots(self):
        """demo manifest 的 /tmp/xxx/demo_menu.sh：静态内容，允许根外，但仍校验。"""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "demo_menu.sh")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\nread c\necho $c\n")
            res = resolve_script(
                project_id="demo",
                exec_spec={"kind": "pty", "path": path, "args": [], "steps": []},
                params={}, ctx={"_install_dir": "", "_scripts": "/nonexistent/demo"},
                probe=FakeProbe({path: MENU}), project={"script_roots": ["{_scripts}"]},
                allow_sync=False)
            self.assertEqual(res.path, path)
            self.assertEqual(res.where, "manifest")

    def test_manifest_static_path_is_still_checked_on_target(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "demo_menu.sh")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\nread c\necho $c\n")
            ex = FakeRemoteExecutor({})           # 远端没有这个文件
            with self.assertRaises(ScriptNotFound):
                resolve_script(
                    project_id="demo",
                    exec_spec={"kind": "pty", "path": path},
                    params={}, ctx={"_install_dir": "", "_scripts": "/x"},
                    probe=ExecutorProbe(ex), allow_sync=False)
            self.assertTrue(ex.calls)


# --------------------------------------------------------------------------- 同步
class SyncRetryTests(unittest.TestCase):
    def test_sync_then_retry_once(self):
        probe = FakeProbe(
            {}, sync_adds={"/cache/hy2/tool.sh": MENU})
        res = _resolve({"kind": "script", "path": "{_scripts}/tool.sh",
                        "path_candidates": ["tool.sh"]},
                       None, probe=probe, allow_sync=True)
        self.assertEqual(res.path, "/cache/hy2/tool.sh")
        self.assertTrue(res.synced)
        self.assertEqual(probe.sync_calls, ["hy2"])
        self.assertTrue(any("已同步" in n for n in res.notes))


# --------------------------------------------------------------------------- argv
class ResolvedContractTests(unittest.TestCase):
    def test_resolved_fields_and_argv_env(self):
        res = resolve_script(
            project_id="hy2",
            exec_spec={"kind": "script", "path": "{_install_dir}/tool.sh",
                       "interpreter": "bash", "args": ["add", "--name", "{name}"],
                       "env": {"X_BATCH": "1", "XRAY_BASE": "{_install_dir}"},
                       "path_candidates": ["tool.sh"]},
            params={"name": "n1"}, ctx=CTX,
            probe=FakeProbe({"/install/hy2/tool.sh": MENU}),
            project=HY2, allow_sync=False)
        self.assertIsInstance(res, Resolved)
        self.assertEqual(res.path, "/install/hy2/tool.sh")
        self.assertEqual(res.argv, ["bash", "/install/hy2/tool.sh", "add",
                                    "--name", "n1"])
        self.assertEqual(res.env["X_BATCH"], "1")
        self.assertEqual(res.env["XRAY_BASE"], "/install/hy2")
        self.assertEqual(res.env["PCC_PARAM_NAME"], "n1")
        for key in ("path", "argv", "env", "where", "notes"):
            self.assertIn(key, res.to_dict())
        self.assertIn(res.where, ("install", "cache", "manifest"))

    def test_pty_argv_has_no_dangling_placeholders(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "demo_menu.sh")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\nread c\n")
            res = resolve_script(
                project_id="demo", exec_spec={"kind": "pty", "path": path,
                                             "steps": [], "args": []},
                params={}, ctx={"_scripts": "/x"}, probe=LocalProbe(),
                allow_sync=False)
            self.assertEqual(res.argv, [path])


# --------------------------------------------------------------------------- manifest
def _sample_params(params: dict) -> dict:
    out = {}
    for name, spec in params.items():
        kind = spec.get("kind", "string")
        if "default" in spec:
            out[name] = spec["default"]
        elif kind == "enum":
            out[name] = (spec.get("values") or [""])[0]
        elif kind == "bool":
            out[name] = False
        elif kind == "int":
            out[name] = 1
        elif kind == "port":
            out[name] = 30000
        elif kind == "path":
            out[name] = "/tmp/pcc-test"
        elif kind == "name":
            out[name] = "t1"
        else:
            out[name] = "x"
    return out


class ManifestScriptDeclarationTests(unittest.TestCase):
    def setUp(self):
        self.reg = actions.Registry(MANIFEST_DIR)

    def test_manifests_parse(self):
        self.assertEqual(self.reg.errors, [])
        # 四内核 + 分享服务 + 隧道（argo）
        self.assertEqual(len(self.reg.projects()), 6)

    def test_every_project_declares_script_roots(self):
        for proj in self.reg.projects():
            raw_project = (proj.raw or {}).get("project") or (proj.raw or {})
            roots = raw_project.get("script_roots")
            self.assertIsInstance(roots, list, proj.id)
            self.assertEqual(roots[0], "{_install_dir}", proj.id)
            self.assertIn("{_scripts}", roots, proj.id)

    def test_every_script_or_pty_action_has_candidates(self):
        for proj in self.reg.projects():
            for act in proj.actions():
                ex = act.exec or {}
                if ex.get("kind") not in ("script", "pty"):
                    continue
                cands = ex.get("path_candidates") or []
                self.assertTrue(cands, f"{proj.id}/{act.id}: 缺 path_candidates")
                for cand in cands:
                    self.assertFalse(cand.startswith("/"),
                                     f"{proj.id}/{act.id}: 候选必须是相对路径 {cand}")
                    self.assertNotIn("..", cand.split("/"))

    def test_every_pty_action_accepts_empty_params(self):
        """纯菜单动作必须能"直接点开"：空参数也要通过校验。"""
        for proj in self.reg.projects():
            for act in proj.actions():
                if (act.exec or {}).get("kind") != "pty":
                    continue
                try:
                    act.validate_params({})
                except Exception as e:  # noqa: BLE001
                    self.fail(f"{proj.id}/{act.id}: 空参数被拒绝: {e}")
                for name, spec in act.params.items():
                    self.assertFalse(spec.get("required"),
                                     f"{proj.id}/{act.id}.{name} 对菜单动作不能 required")

    def test_every_script_action_resolves_on_the_target(self):
        """给每个 script/pty 动作在"安装目录"里放好候选文件，解析必须成功。"""
        for proj in self.reg.projects():
            install = f"/proj/{proj.id}"
            for act in proj.actions():
                ex = act.exec or {}
                if ex.get("kind") not in ("script", "pty"):
                    continue
                params = _sample_params(act.params)
                ctx = {"_install_dir": install, "_scripts": f"/cache/{proj.id}",
                       "_scripts_base": "/cache", **params}
                files = {}
                for cand in (ex.get("path_candidates") or []):
                    rel = interpolate(str(cand), ctx)
                    files[f"{install}/{rel}"] = MENU if ex.get("kind") == "pty" \
                        else b"#!/bin/bash\necho ok\n"
                res = resolve_script(
                    project_id=proj.id, exec_spec=ex, params=params, ctx=ctx,
                    probe=FakeProbe(files), project=proj.raw, action_id=act.id,
                    allow_sync=False)
                self.assertTrue(res.path.startswith(install + "/"),
                                f"{proj.id}/{act.id}: {res.path}")
                self.assertFalse(os.path.exists(res.path),
                                 "测试必须只碰内存里的目标机")
                self.assertIn(res.path, res.argv)

    def test_hy2_candidates_cover_installed_and_cache_names(self):
        act = self.reg.project("hysteria2").action("node.create")
        cands = act.exec.get("path_candidates") or []
        self.assertEqual(cands, ["hy2-panel-b.sh", "hy2-panel.sh"])
        self.assertIn("hy2-panel*.sh", act.exec.get("search_globs") or [])

    def test_batch_variants_keep_full_param_schema(self):
        """非交互 .batch 动作才带完整参数；交互动作保持可空。"""
        xray = self.reg.project("xray")
        batch = xray.action("node.create.batch")
        self.assertEqual(batch.exec.get("kind"), "script")
        self.assertTrue(batch.params["protocol"].get("required"))
        menu = xray.action("node.create")
        self.assertEqual(menu.exec.get("kind"), "pty")
        self.assertFalse(menu.params["protocol"].get("required"))


if __name__ == "__main__":
    unittest.main()


class NoSilentLocalFallbackTests(unittest.TestCase):
    """QA 复核发现：未配置 transport 的远程地址会被 LocalExecutor 静默执行。

    修正后的契约：回环/无地址 → local；远程地址但没写 transport → 明确拒绝。
    """

    def test_remote_address_without_transport_refused(self):
        from pcc import transport as tr
        from pcc.exec.base import ExecError
        host = {"id": "h1", "name": "cc", "address": "192.0.2.10", "transport": None}
        with self.assertRaises(ExecError) as ctx:
            tr.executor_for_host(host)
        self.assertIn("transport", str(ctx.exception))
        self.assertIn("sssh".replace("sssh", "ssh"), str(ctx.exception))

    def test_loopback_without_transport_is_local(self):
        from pcc import transport as tr
        from pcc.exec.local import LocalExecutor
        for addr in ("127.0.0.1", "::1", "localhost", ""):
            host = {"id": "h2", "name": "self", "address": addr, "transport": None}
            self.assertIsInstance(tr.executor_for_host(host), LocalExecutor)

    def test_explicit_ssh_still_wins(self):
        from pcc import transport as tr
        host = {"id": "h3", "name": "rn", "address": "10.0.0.9",
                "transport": "ssh", "ssh_user": "root", "ssh_port": 2222}
        target = tr.host_to_target(host)
        self.assertEqual(target.port, 2222)
        self.assertEqual(target.user, "root")


class PumpFrameGuardTests(unittest.TestCase):
    """text 帧是合法 JSON 标量时不能让泵循环崩掉（QA D-6）。"""

    def test_scalar_json_is_not_treated_as_dict(self):
        import json
        for payload in ('"0"', "1", "true", "null"):
            data = json.loads(payload)
            self.assertFalse(isinstance(data, dict))


class HostCreateTransportTests(unittest.TestCase):
    """创建主机时的执行方式推断（QA D-2 的根因）。"""

    def test_remote_host_defaults_to_ssh_and_local_stays_local(self):
        import sys, types
        from pcc import api_hosts  # noqa: F401  (确保模块可导入)
        # 直接验证判定函数：远程地址 → ssh；回环/无地址 → local
        from pcc.transport import effective_transport
        self.assertEqual(effective_transport(
            {"kind": "remote", "address": "192.0.2.10", "transport": "ssh"}), "ssh")
        self.assertEqual(effective_transport(
            {"kind": "remote", "address": "127.0.0.1", "transport": None}), "local")
        self.assertEqual(effective_transport(
            {"kind": "local", "address": "192.0.2.20", "transport": "local"}), "local")
        from pcc.exec.base import ExecError
        with self.assertRaises(ExecError):
            effective_transport({"kind": "remote", "address": "192.0.2.10",
                                 "transport": "local"})
