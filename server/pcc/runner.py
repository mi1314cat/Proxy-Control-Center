"""服务端任务执行器（Phase 2 收尾）。

取消常驻 Agent 后，`POST /api/actions` 创建的任务不再有人取走执行。
本模块用后台线程消费 `tasks` 队列，按主机的 transport 选择执行后端：
  * local → 在 PCC 本机执行
  * ssh   → 在目标主机执行（Key 认证、程序白名单、BatchMode）

动作仍来自 manifest（白名单），参数二次校验，执行全程写日志与审计。
`pty` 类型**不在这里执行** —— 它走网页终端（/api/pty/sessions）。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback

from . import builtins as _bi
from . import kctldist as _kctldist
from . import remote, scripts
from . import proc as _proc
from . import selfhost
from . import spec as _spec
from . import transport, util
from .exec.base import ExecError, interpolate


def _truthy(v) -> bool:
    """manifest 的 bool 参数经校验后是字符串 "0"/"1"，不能直接用真值判断。"""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def dry_run_plan(act, clean: dict, exec_desc: dict) -> list[str]:
    """dry_run 时给用户看的"将要执行什么"；本函数不执行任何命令。"""
    kind = (act.exec or {}).get("kind")
    lines = [f"动作 {act.project_id}/{act.id}（{kind}）",
             "参数: " + json.dumps({k: v for k, v in clean.items() if k != "dry_run"},
                                   ensure_ascii=False, sort_keys=True)]
    if kind == "builtin":
        name = (act.exec or {}).get("name", "")
        lines.append(f"builtin: {name}（在控制中心本机执行，不经过 shell）")
        return lines
    if kind == "pty":
        steps = (act.exec or {}).get("steps") or []
        lines.append(f"交互式动作：实际执行会打开网页终端，按顺序驱动原菜单"
                     f"（{len(steps)} 步），这里只列出脚本。")
        lines.append("script: " + str((act.exec or {}).get("path", "")))
        return lines
    spec = act if isinstance(act, _spec.ActionSpec) else \
        _spec.ActionSpec(act.project_id, act.raw)
    argv, env, cwd = _spec.build_argv(spec, {**clean, **exec_desc})
    lines.append("$ " + " ".join(argv))
    if cwd:
        lines.append(f"cwd: {cwd}")
    extra = {k: v for k, v in (env or {}).items() if not k.startswith("PCC_PARAM_")}
    if extra:
        lines.append("env: " + json.dumps(extra, ensure_ascii=False, sort_keys=True))
    return lines


class Runner:
    """后台任务执行器。

    Runner(ctx, poll_interval=1.5, max_parallel=2)
    """

    def __init__(self, ctx, poll_interval: float = 1.5, max_parallel: int = 2):
        self.ctx = ctx
        self.poll_interval = poll_interval
        self.max_parallel = max_parallel
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._inflight: set[str] = set()
        self._lock = threading.Lock()
        self._seq_thread: threading.Thread | None = None

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        self._seq_thread = threading.Thread(target=self._loop, name="pcc-runner",
                                            daemon=True)
        self._seq_thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._seq_thread is not None:
            self._seq_thread.join(timeout=5)

    # ------------------------------------------------------------------ 调度
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            self._stop.wait(self.poll_interval)

    def _tick(self) -> None:
        with self._lock:
            if len(self._inflight) >= self.max_parallel:
                return
        rows = self.ctx.db.q(
            "SELECT * FROM tasks WHERE state='queued' ORDER BY created_at ASC LIMIT 5")
        for row in rows:
            with self._lock:
                if len(self._inflight) >= self.max_parallel:
                    return
                if row["id"] in self._inflight:
                    continue
                # 原子抢占，避免重复执行
                n = self.ctx.db.execute(
                    "UPDATE tasks SET state='dispatched', dispatched_at=? "
                    "WHERE id=? AND state='queued'", (util.now(), row["id"]))
                if n == 0:
                    continue
                self._inflight.add(row["id"])
            t = threading.Thread(target=self._run_one, args=(row["id"],),
                                 name=f"task-{row['id'][-6:]}", daemon=True)
            t.start()
            self._threads.append(t)

    # ------------------------------------------------------------------ 执行
    def _run_one(self, task_id: str) -> None:
        ctx = self.ctx
        try:
            task = ctx.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
            if task is None:
                return
            params = util.loads(task["params"], {}) or {}
            self._log(task_id, "meta", f"runner: {task['action']} "
                                       f"on host {task['host_id']}")
            ctx.db.update("tasks", "id", task_id,
                          {"state": "running", "started_at": util.now()})

            host = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (task["host_id"],))
            if host is None:
                return self._fail(task_id, "unknown host")
            if not host["enabled"]:
                return self._fail(task_id, "host is disabled in the control center")
            # ★ 单机兜底：即使有人绕过 /api/actions 直接往 tasks 表插记录，
            #   远程/SSH 主机上的任务也绝不能被 Runner 当成本机任务执行。
            allowed, why = selfhost.execution_supported(host)
            if not allowed:
                return self._fail(task_id, why)

            proj = ctx.reg.project(task["project_id"] or "")
            if proj is None:
                return self._fail(task_id, f"unknown project {task['project_id']}")
            act = proj.action(task["action"])
            if act is None:
                return self._fail(task_id, f"action {task['action']} not in manifest")

            kind = (act.exec or {}).get("kind")
            # 双保险：交互式动作只能走网页终端（dispatch 已拦一次，这里再拦一次，
            # 防止有人直接往 tasks 表插记录绕过 API）
            if kind != "builtin":
                from .pty.manager import PtyPolicyError, ensure_runner_action
                try:
                    ensure_runner_action(act.exec or {}, where=f"{proj.id}/{act.id}")
                except PtyPolicyError as e:
                    return self._fail(task_id, str(e))
            if kind == "pty":
                return self._fail(
                    task_id, "该动作是交互式的，请在网页终端中执行"
                             "（节点创建/删除/安装等菜单类操作）")

            try:
                clean = _spec.validate_params(
                    _spec.ActionSpec(proj.id, act.raw), params)
            except Exception as e:  # noqa: BLE001
                return self._fail(task_id, f"参数校验失败: {e}")

            exec_desc = self._exec_context(host, proj.id, act)
            self._log(task_id, "meta",
                      f"exec context: _scripts={exec_desc['_scripts']} "
                      f"_install_dir={exec_desc['_install_dir']}")

            if _truthy(clean.get("dry_run")):
                for line in dry_run_plan(act, clean, exec_desc):
                    self._log(task_id, "meta", "[dry-run] " + line)
                return self._finish(task_id, {"exit_code": 0, "dry_run": True})

            tr = (host["transport"] or "local").strip().lower()

            # ★ 冷机安装引导（R1 真机缺陷 #1）：整目录项目（argo）的安装动作执行
            #   `{_install_dir}/install.sh`，而该目录只有在项目装过之后才存在 ——
            #   鸡生蛋。manifest 声明 `bootstrap: true` 时，PCC 在**执行前**创建安装根
            #   并把发布版树铺进去（本地主机），installer 才有得跑；铺完先校验必备文件，
            #   缺任何一个就**立即失败且不执行 install.sh**，不再让用户看到一个没有
            #   解释的 exit 127。远端主机不在本地铺树，只回明确提示。
            boot = None
            if kind in ("argv", "script"):
                try:
                    boot = _kctldist.bootstrap_for_action(
                        proj.id, act.role if act.role != "any" else "server",
                        act.exec or {}, exec_desc, self.ctx.reg.dir,
                        transport=tr)
                except Exception as e:  # noqa: BLE001 - 引导失败不能把任务变成崩溃
                    boot = {"ok": False, "reason": f"{type(e).__name__}: {e}",
                            "created": [], "updated": [], "failed": [],
                            "install_dir": "", "logs": [],
                            "required_missing": []}
            if boot is not None:
                for line in boot.get("logs") or []:
                    self._log(task_id, "meta", line)
                if boot.get("hint"):
                    self._log(task_id, "meta", "提示：" + boot["hint"])
                if not boot.get("ok"):
                    missing = boot.get("required_missing") or []
                    detail = ("缺必备文件：" + "、".join(missing)) if missing \
                        else (boot.get("reason") or "unknown")
                    return self._fail(
                        task_id,
                        f"安装前 bootstrap 失败（{detail}）；已中止，未执行 install.sh")

            if tr == "ssh":
                ex = transport.executor_for_host(dict(host))
                if kind == "script":
                    try:
                        act = self._resolve_script(task_id, proj, act, clean,
                                                   exec_desc, ex)
                    except scripts.ScriptNotFound as e:
                        return self._fail(task_id, str(e))
                return self._run_remote(task_id, act, clean, exec_desc, ex)

            # ---------------- 本机
            if kind == "builtin":
                return self._run_builtin_local(task_id, act, clean)
            if kind == "script":
                from .exec.local import LocalExecutor
                try:
                    act = self._resolve_script(task_id, proj, act, clean,
                                               exec_desc, LocalExecutor())
                except scripts.ScriptNotFound as e:
                    return self._fail(task_id, str(e))
            argv, env, cwd = self._build_argv(act, clean, exec_desc)
            self._log(task_id, "meta", "$ " + " ".join(argv))
            res = _proc.run_stream(argv, lambda s, l: self._log(task_id, s, l),
                                  timeout=act.timeout, env_extra=env, cwd=cwd)
            return self._finish(task_id, res)

        except ExecError as e:
            self._fail(task_id, f"执行器拒绝: {e}")
        except Exception as e:  # noqa: BLE001
            self._log(task_id, "stderr", traceback.format_exc())
            self._fail(task_id, f"{type(e).__name__}: {e}")
        finally:
            with self._lock:
                self._inflight.discard(task_id)

    # ------------------------------------------------------------------ 脚本解析
    def _resolve_script(self, task_id: str, proj, act, clean: dict,
                        exec_desc: dict, executor):
        """在**目标机**上定位脚本，并把解析结果写进动作副本。

        manifest 只声明候选相对路径（path_candidates / search_globs），
        这里负责：安装目录 → 源码缓存 → 候选 → glob → 按需同步 → 目标机校验。
        """
        probe = scripts.make_probe(executor)
        resolved = scripts.resolve_script(
            proj.id, act.exec or {}, {**clean, **exec_desc}, probe,
            project=getattr(proj, "raw", None), action_id=act.id,
            executor=executor, manifests_dir=self.ctx.reg.dir,
            allow_sync=not _truthy(clean.get("no_sync")),
            log=lambda stream, line: self._log(task_id, stream, line))
        self._log(task_id, "meta",
                  f"script resolved: {resolved.path} ({resolved.root_kind}, "
                  f"target={resolved.target})" +
                  (f" notes={'; '.join(resolved.notes)}" if resolved.notes else ""))
        raw = dict(getattr(act, "raw", None) or {})
        raw["exec"] = scripts.apply_resolved(act.exec or {}, resolved)
        try:
            return type(act)(act.project_id, raw)
        except Exception:  # noqa: BLE001
            return act

    # ------------------------------------------------------------------ 各形态
    def _run_builtin_local(self, task_id: str, act, clean: dict) -> None:
        name = (act.exec or {}).get("name", "")
        fn = _bi.BUILTINS.get(name)
        if fn is None:
            return self._fail(task_id, f"unknown builtin: {name}")
        call = dict(clean)
        call.update((act.exec or {}).get("args") or {})
        call.setdefault("_project", act.project_id)
        call.setdefault("_role", act.role if act.role != "any" else "server")
        t0 = time.time()
        try:
            result = fn(call,
                        lambda s, l: self._log(task_id, s, l),
                        lambda pct, note="": self._progress(task_id, pct, note)) or {}
        except Exception as e:  # noqa: BLE001
            self._log(task_id, "stderr", traceback.format_exc())
            return self._fail(task_id, f"builtin {name} 失败: {e}")
        code = result.get("exit_code")
        ok = result.get("ok", True) if code is None else (code == 0)
        self.ctx.hub.finish_task(
            task_id, "succeeded" if ok else "failed",
            exit_code=code if code is not None else (0 if ok else 1),
            error="" if ok else str(result.get("error") or f"builtin {name} 未成功"),
            result=result)
        self._log(task_id, "meta", f"builtin {name} 完成 "
                                   f"({time.time() - t0:.1f}s), ok={ok}")

    def _run_remote(self, task_id: str, act, clean: dict, exec_desc: dict, ex) -> None:
        kind = (act.exec or {}).get("kind")
        if kind == "builtin":
            name = (act.exec or {}).get("name", "")
            call = dict(clean)
            call.update((act.exec or {}).get("args") or {})
            call.setdefault("_project", act.project_id)
            call.setdefault("_role", act.role if act.role != "any" else "server")
            env = {"PCC_PROJECTS_DIR": exec_desc["_scripts_base"]}
            self._log(task_id, "meta",
                      f"builtin {name} 在远端执行（python3 -，文件临时落地）")
            try:
                result = remote.run_builtin(
                    ex, name, call, timeout=act.timeout,
                    log_cb=lambda st, line: self._log(task_id, st, line),
                    progress_cb=lambda pct, note="": self._progress(task_id, pct, note),
                    env=env, manifests_dir=self.ctx.reg.dir)
            except Exception as e:  # noqa: BLE001
                self._log(task_id, "stderr", str(e)[:4000])
                return self._fail(task_id, f"builtin {name} 远端失败")
            code = (result or {}).get("exit_code", 0)
            ok = (result or {}).get("ok", True) if code is None else (code == 0)
            self.ctx.hub.finish_task(
                task_id, "succeeded" if ok else "failed",
                exit_code=code if code is not None else (0 if ok else 1),
                error="" if ok else str(result.get("error") or f"builtin {name} 未成功"),
                result=result)
            self._log(task_id, "meta", f"builtin {name} 远端完成, ok={ok}")
            return None
        argv, env, cwd = self._build_argv(act, clean, exec_desc)
        self._log(task_id, "meta", "$ " + " ".join(argv) + "   (via ssh)")
        res = ex.run(argv, env=env, cwd=cwd, timeout=act.timeout)
        for line in (res.stdout or "").splitlines():
            self._log(task_id, "stdout", line)
        for line in (res.stderr or "").splitlines():
            self._log(task_id, "stderr", line)
        return self._finish(task_id, {
            "exit_code": res.exit_code, "duration_sec": res.duration,
            "timed_out": res.timed_out,
            "stdout_tail": (res.stdout or "").splitlines()[-40:],
        })

    # ------------------------------------------------------------------ 构造 argv
    def _build_argv(self, act, clean: dict, exec_desc: dict):
        spec = _spec.ActionSpec(act.project_id, act.raw)
        ctx = dict(clean)
        ctx.update(exec_desc)
        return _spec.build_argv(spec, ctx)

    def _exec_context(self, host, project_id: str, act) -> dict:
        from .config import CONFIG
        tr = (host["transport"] or "local").strip().lower()
        if tr == "ssh":
            base = (host["scripts_base"] or "").strip() or CONFIG.remote_scripts_base
        else:
            base = (host["scripts_base"] or "").strip() or CONFIG.local_scripts_base
        install_dir = ""
        role = act.role if act.role != "any" else "server"
        try:
            probe = self.ctx.probes.get((project_id, role))
            if probe is not None:
                rep = probe()
                install_dir = getattr(rep, "install_dir", "") or ""
        except Exception:
            pass
        if not install_dir:
            # 探测判"没装"时 install_dir 为空；manifest 里声明的安装根仍是**真实约定**
            # （argo: /opt/argo）。用它兜底，argv 里的 `{_install_dir}` 才展开成
            # "/opt/argo/kctl.sh"，而不是一个必然失败的 "/kctl.sh"。
            proj = self.ctx.reg.project(project_id)
            if proj is not None:
                install_dir = str((proj.role_info(role).get("install_dir") or "")).strip()
        return {"_scripts": f"{base.rstrip('/')}/{project_id}",
                "_scripts_base": base.rstrip("/"),
                "_install_dir": install_dir,
                "_config_path": "", "_service": ""}

    # ------------------------------------------------------------------ 收尾
    def _finish(self, task_id: str, res: dict) -> None:
        code = res.get("exit_code")
        if res.get("timed_out"):
            state = "timeout"
        else:
            state = "succeeded" if code == 0 else "failed"
        err = ""
        if state == "failed":
            err = f"命令退出码 {code}"
            tail = res.get("stdout_tail") or []
            if tail:
                err += f"；输出尾部: {tail[-1][:200]}"
        self.ctx.hub.finish_task(task_id, state, exit_code=code, error=err,
                                 result=res)
        self._log(task_id, "meta", f"任务结束: {state} (exit={code})")

    def _fail(self, task_id: str, message: str) -> None:
        self._log(task_id, "stderr", f"失败: {message}")
        self.ctx.hub.finish_task(task_id, "failed", error=message)
        try:
            self.ctx.db.audit("runner", "task.run.failed", target=task_id,
                              result="failed", detail={"reason": message})
        except Exception:
            pass

    def _log(self, task_id: str, stream: str, line: str) -> None:
        try:
            self.ctx.hub.append_logs(task_id, [{"stream": stream, "line": line}])
        except Exception:
            pass

    def _progress(self, task_id: str, pct: int, note: str = "") -> None:
        try:
            self.ctx.hub.set_progress(task_id, pct, note)
        except Exception:
            pass
