"""Proxy Control Center Agent.

Runs on every managed host. It only ever makes OUTBOUND HTTPS calls to the
control center; no inbound management port is opened.

  pcc-agent enroll --server https://cc.example --token <t> [--host-id h]
  pcc-agent run            # daemon loop (systemd: pcc-agent.service)
  pcc-agent diag
  pcc-agent version
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import signal
import socket
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pcc_agent import builtins as agent_builtins  # noqa: E402
from pcc_agent import executor as ex  # noqa: E402
from pcc_agent import readers, signing  # noqa: E402
from pcc_agent.config import AgentConfig  # noqa: E402

AGENT_VERSION = "0.1.0"
LOG = lambda *a: print(f"[{time.strftime('%H:%M:%S')}]", *a, flush=True)  # noqa: E731


# --------------------------------------------------------------------------- log pump
class LogPump:
    """Batches log lines so a chatty installer does not produce one HTTP call per line."""

    def __init__(self, client, task_id: str, max_batch: int = 40, interval: float = 0.4):
        self.client = client
        self.task_id = task_id
        self.max_batch = max_batch
        self.interval = interval
        self.q: queue.Queue = queue.Queue(maxsize=20000)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="logpump", daemon=True)
        self._thread.start()

    def add(self, stream: str, line: str) -> None:
        try:
            self.q.put_nowait({"stream": stream, "line": line})
        except queue.Full:
            pass

    def _flush(self, batch: list[dict]) -> None:
        if not batch:
            return
        for attempt in range(3):
            try:
                self.client.post(f"/api/agent/task/{self.task_id}/log", {"entries": batch})
                return
            except signing.TransportError as e:
                if e.status in (401, 403, 404):
                    LOG("log upload rejected:", e)
                    return
                time.sleep(1 + attempt)

    def _run(self) -> None:
        batch: list[dict] = []
        last = time.time()
        while not self._stop.is_set() or not self.q.empty() or batch:
            try:
                item = self.q.get(timeout=self.interval)
                batch.append(item)
            except queue.Empty:
                pass
            if len(batch) >= self.max_batch or (batch and time.time() - last >= self.interval):
                self._flush(batch)
                batch = []
                last = time.time()
            if self._stop.is_set() and self.q.empty() and batch:
                self._flush(batch)
                batch = []

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)


# --------------------------------------------------------------------------- agent
class Agent:
    def __init__(self, cfg: AgentConfig):
        self.cfg = cfg
        self.secret = cfg.load_secret()
        pin = cfg.load_pin()
        self.client = signing.AgentClient(
            cfg.server_url, cfg.agent_id, self.secret, pin=pin,
            insecure=cfg.insecure, ca_file=cfg.ca_file,
            pin_sink=lambda p: (cfg.save_pin(p), LOG(f"pinned server certificate {p[:16]}…")))
        self.manifests = ex.Manifests(cfg.manifests_dir)
        self.executor = ex.Executor(self.manifests, allow_pty=cfg.allow_pty,
                                    resolver=self._resolver)
        self._stop = threading.Event()
        self._inventory_lock = threading.Lock()
        self.last_inventory = 0.0

    # ------------------------------------------------------------------ resolver
    def _resolver(self, project_id: str, role: str) -> dict:
        """Expose the agent's source cache + live install dir to exec templates."""
        scripts = agent_builtins.project_cache_dir(project_id)
        paths = agent_builtins._paths(project_id, role or "server")
        return {
            "_scripts": scripts if os.path.isdir(scripts) else scripts,
            "_install_dir": paths.get("install_dir") or "",
            "_config_path": paths.get("config_path") or "",
            "_service": paths.get("service") or "",
        }

    # ------------------------------------------------------------------ inventory
    def send_inventory(self, force: bool = False) -> bool:
        with self._inventory_lock:
            if not force and time.time() - self.last_inventory < 60:
                return True
            try:
                data = readers.detect_all()
                data["shares"] = agent_builtins._read_shares(lambda *a: None)
                data["agent_version"] = AGENT_VERSION
                data["capabilities"] = {"pty": self.cfg.allow_pty,
                                        "manifests": sorted(self.manifests.projects)}
                data["address"] = socket.gethostname()
            except Exception as e:  # noqa: BLE001
                LOG("inventory collection failed:", e)
                return False

            # Inventory is the largest payload we send. On a lossy link it needs a
            # longer budget and a couple of retries - a single timeout must not
            # leave the host looking offline for minutes.
            budget = self.cfg.get_int("PCC_INVENTORY_TIMEOUT", 150)
            for attempt in range(1, 4):
                try:
                    self.client.post("/api/agent/inventory", data, timeout=budget)
                    self.last_inventory = time.time()
                    return True
                except signing.TransportError as e:
                    if e.status in (401, 403):
                        LOG("inventory rejected:", e)
                        return False
                    LOG(f"inventory upload attempt {attempt} failed: {e}")
                    if attempt < 3:
                        time.sleep(3 * attempt)
                except Exception as e:  # noqa: BLE001
                    LOG("inventory error:", e)
                    return False
            return False

    # ------------------------------------------------------------------ tasks
    def run_task(self, task: dict) -> None:
        tid = task["id"]
        action = task["action"]
        pid = task.get("project_id") or ""
        params = task.get("params") or {}
        LOG(f"task {tid}: {action} project={pid}")
        try:
            self.client.post(f"/api/agent/task/{tid}/start", {})
        except signing.TransportError as e:
            LOG(f"task {tid}: cannot start ({e}); skipping")
            return

        pump = LogPump(self.client, tid)
        state, error, result = "failed", "", {}
        try:
            # a refresher keeps the manifest honest if the agent was upgraded
            self.manifests.ensure_fresh(0)
            res = self.executor.run(
                pid, action, params,
                log_cb=lambda stream, line: pump.add(stream, line),
                progress_cb=lambda pct, note="": self._progress(tid, pct, note),
            )
            result = res or {}
            exit_code = result.get("exit_code")
            if exit_code is None:
                state = "succeeded" if result.get("ok", True) else "failed"
            else:
                state = "succeeded" if exit_code == 0 else "failed"
            if state == "failed":
                error = (result.get("error")
                         or f"command exited with {exit_code}")
        except ex.ExecError as e:
            state, error = "failed", f"executor refused: {e}"
            pump.add("stderr", f"REFUSED: {e}")
        except Exception as e:  # noqa: BLE001
            state = "failed"
            error = f"{type(e).__name__}: {e}"
            pump.add("stderr", traceback.format_exc())
        finally:
            pump.stop()

        LOG(f"task {tid}: {state} {('(' + error + ')') if error else ''}")
        for attempt in range(4):
            try:
                self.client.post(f"/api/agent/task/{tid}/finish",
                                 {"state": state, "error": error,
                                  "exit_code": result.get("exit_code"),
                                  "result": result})
                break
            except signing.TransportError as e:
                LOG(f"task {tid}: finish retry {attempt + 1} ({e})")
                time.sleep(2 * (attempt + 1))
        # state changed, so refresh the index right away
        self.send_inventory(force=True)

    def _progress(self, tid: str, pct: int, note: str) -> None:
        try:
            self.client.post(f"/api/agent/task/{tid}/progress",
                             {"progress": int(pct), "note": note}, timeout=15)
        except Exception:
            pass

    # ------------------------------------------------------------------ loop
    def loop(self) -> int:
        if not self.secret:
            LOG("agent is not enrolled: run 'pcc-agent enroll' first")
            return 2
        LOG(f"agent {self.cfg.agent_id} -> {self.cfg.server_url}")
        if self.manifests.errors:
            for e in self.manifests.errors:
                LOG("MANIFEST ERROR:", e)
        self.send_inventory(force=True)
        backoff = 2
        while not self._stop.is_set():
            try:
                payload = self.client.post("/api/agent/poll",
                                           {"wait": self.cfg.poll_wait},
                                           timeout=self.cfg.poll_wait + 90)
                backoff = 2
                task = payload.get("task")
                if task:
                    self.run_task(task)
                elif time.time() - self.last_inventory > 180:
                    self.send_inventory(force=True)
            except signing.TransportError as e:
                if e.status in (401, 403):
                    LOG(f"authentication rejected ({e}); an operator must re-enrol or "
                        f"rotate this agent's credentials")
                    time.sleep(30)
                    continue
                LOG(f"poll failed: {e}; retrying in {backoff}s")
                time.sleep(backoff)
                backoff = min(60, backoff * 2)
            except KeyboardInterrupt:
                break
            except Exception as e:  # noqa: BLE001
                LOG("loop error:", e)
                time.sleep(5)
        LOG("agent stopped")
        return 0

    def stop(self) -> None:
        self._stop.set()


# --------------------------------------------------------------------------- commands
def cmd_enroll(args) -> int:
    cfg = AgentConfig()
    cfg.ensure_dirs()
    if cfg.load_secret() and not args.force:
        LOG("already enrolled; use --force to re-enrol")
        return 1
    client = signing.AgentClient(args.server, pin=args.pin or cfg.load_pin(),
                                 insecure=args.insecure,
                                 ca_file=args.ca_file,
                                 pin_sink=lambda p: (cfg.save_pin(p),
                                                     LOG(f"pinned {p[:16]}…")))
    body = {
        "token": args.token, "host_id": args.host_id or "",
        "hostname": socket.gethostname(), "version": AGENT_VERSION,
        "platform": f"{readers.system_info().get('os')} {readers.system_info().get('arch')}",
        "capabilities": {"pty": True},
        "address": socket.gethostname(),
    }
    LOG(f"enrolling with {args.server}")
    out = None
    last_err = None
    # an unreliable path (high loss, slow TLS) should not require a manual retry
    for attempt in range(1, 5):
        try:
            out = client.post("/api/agent/enroll", body, signed=False)
            break
        except signing.TransportError as e:
            last_err = e
            if e.status in (400, 401, 403, 404, 409):
                LOG(f"enrollment rejected: {e}")
                if e.payload:
                    LOG(json.dumps(e.payload)[:600])
                return 1
            LOG(f"enrollment attempt {attempt} failed ({e}); retrying")
            time.sleep(2 * attempt)
    if out is None:
        LOG(f"enrollment failed after 4 attempts: {last_err}")
        return 1
    secret = signing.b64d(out["secret"])
    cfg.save_secret(secret)
    if args.pin:
        cfg.save_pin(args.pin.lower())
    cfg.save_env({
        "PCC_SERVER_URL": args.server.rstrip("/"),
        "PCC_AGENT_ID": out["agent_id"],
        "PCC_HOST_ID": out.get("host_id") or args.host_id or "",
        "PCC_MANIFESTS": cfg.manifests_dir,
        "PCC_ALLOW_PTY": "1" if not args.no_pty else "0",
    })
    LOG(f"enrolled: agent_id={out['agent_id']} host_id={out.get('host_id')}")
    LOG(f"credentials: {cfg.secret_file} (0600)")
    return 0


def cmd_run(args) -> int:
    cfg = AgentConfig()
    agent = Agent(cfg)

    def _stop(signum, frame):
        agent.stop()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    return agent.loop()


def cmd_diag(args) -> int:
    cfg = AgentConfig()
    print(f"agent version   : {AGENT_VERSION}")
    print(f"etc             : {cfg.etc}")
    print(f"server url      : {cfg.server_url or '(not enrolled)'}")
    print(f"agent id        : {cfg.agent_id or '(none)'}")
    print(f"secret          : {'present' if cfg.load_secret() else 'MISSING'}")
    print(f"pin             : {cfg.load_pin()[:32] or '(none)'}")
    print(f"manifests dir   : {cfg.manifests_dir}")
    print(f"projects cache  : {agent_builtins.PROJECTS_DIR}")
    m = ex.Manifests(cfg.manifests_dir)
    for pid, raw in sorted(m.projects.items()):
        roles = [r for r in ("server", "client")
                 if ((raw.get("project") or raw).get("roles") or {}).get(r, {}).get("supported")]
        n = sum(1 for (p, _a) in m.actions if p == pid)
        print(f"  - {pid:<14} roles={','.join(roles) or 'none':<14} actions={n}")
    for e in m.errors:
        print(f"  ! {e}")
    print("--- detected projects ---")
    inv = readers.detect_all()
    for c in inv["cores"]:
        if c["installed"]:
            print(f"  {c['project_id']:<14} {c['role']:<7} "
                  f"svc={c['service_status'] or '-':<9} "
                  f"engine={c['engine_version'] or '-'} nodes={c['node_count']}")
    print(f"nodes indexed   : {len(inv['nodes'])}")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="pcc-agent", description="Proxy Control Center Agent")
    ap.add_argument("--version", action="version", version=f"pcc-agent {AGENT_VERSION}")
    sub = ap.add_subparsers(dest="cmd")

    ep = sub.add_parser("enroll", help="enrol this host with the control center")
    ep.add_argument("--server", required=True)
    ep.add_argument("--token", required=True)
    ep.add_argument("--host-id", default="")
    ep.add_argument("--insecure", action="store_true",
                    help="skip TLS verification (lab only)")
    ep.add_argument("--ca-file", default="")
    ep.add_argument("--pin", default="", help="expected server certificate SHA-256 pin")
    ep.add_argument("--no-pty", action="store_true")
    ep.add_argument("--force", action="store_true")
    ep.set_defaults(func=cmd_enroll)

    rp = sub.add_parser("run", help="run the agent daemon")
    rp.set_defaults(func=cmd_run)

    dp = sub.add_parser("diag", help="print diagnostics")
    dp.set_defaults(func=cmd_diag)

    args = ap.parse_args(argv)
    if not getattr(args, "cmd", None):
        ap.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    from pcc_agent import config as _cfg  # noqa: F401
    raise SystemExit(main(sys.argv[1:]))
