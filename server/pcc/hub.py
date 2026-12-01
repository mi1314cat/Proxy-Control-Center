"""Task dispatching, agent long-poll coordination and the browser event bus."""
from __future__ import annotations

import queue
import threading
import time
from collections import defaultdict
from typing import Any

from . import util
from .config import CONFIG
from .db import Database, to_dict

TERMINAL_STATES = {"succeeded", "failed", "cancelled", "timeout"}


class EventBus:
    """Fan-out of small JSON events to SSE subscribers (browser side)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subs: set[queue.Queue] = set()
        self._seq = 0

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=512)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, event: str, data: Any) -> None:
        with self._lock:
            self._seq += 1
            seq = self._seq
            subs = list(self._subs)
        payload = {"seq": seq, "ts": util.now(), "event": event, "data": data}
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass


class Hub:
    def __init__(self, db: Database):
        self.db = db
        self.bus = EventBus()
        self._cv = threading.Condition()
        self._task_version = 0
        self._log_version: dict[str, int] = defaultdict(int)

    # ------------------------------------------------------------------ tasks
    def create_task(self, action: str, host_id: str | None, project_id: str | None,
                    role: str | None, params: dict, title: str = "",
                    created_by: str = "") -> str:
        task_id = util.new_id("task", 14)
        self.db.insert("tasks", {
            "id": task_id, "host_id": host_id, "project_id": project_id, "role": role,
            "action": action, "title": title or action, "params": util.dumps(params or {}),
            "state": "queued", "progress": 0, "created_by": created_by,
            "created_at": util.now(),
        })
        self.db.audit(created_by or "system", f"task.create:{action}",
                      target=f"{host_id or '-'}/{project_id or '-'}/{role or '-'}",
                      detail={"task_id": task_id})
        self._publish_task(task_id)
        return task_id

    def _notify(self) -> None:
        with self._cv:
            self._task_version += 1
            self._cv.notify_all()

    def _publish_task(self, task_id: str) -> None:
        row = self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
        self.bus.publish("task", to_dict(row))
        self._notify()

    # ------------------------------------------------------------------ agent side
    def next_task_for(self, host_id: str, wait: int | None = None) -> dict | None:
        """Long-poll: immediately return a queued task, else wait up to `wait` s."""
        deadline = time.time() + (CONFIG.agent_poll_timeout if wait is None else wait)
        with self._cv:
            start_version = self._task_version
            while True:
                row = self.db.q1(
                    "SELECT * FROM tasks WHERE host_id=? AND state='queued' "
                    "ORDER BY created_at ASC LIMIT 1", (host_id,))
                if row is not None:
                    self.db.execute(
                        "UPDATE tasks SET state='dispatched', dispatched_at=? WHERE id=? "
                        "AND state='queued'", (util.now(), row["id"]))
                    fresh = self.db.q1("SELECT * FROM tasks WHERE id=?", (row["id"],))
                    self.bus.publish("task", to_dict(fresh))
                    return to_dict(fresh)
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                self._cv.wait(timeout=min(remaining, 5.0))
                if self._task_version == start_version and time.time() >= deadline:
                    return None

    def agent_started(self, task_id: str, host_id: str) -> dict:
        row = self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
        if row is None or row["host_id"] != host_id:
            raise util.not_found("unknown task")
        if row["state"] in TERMINAL_STATES:
            raise util.conflict("task already finished")
        self.db.update("tasks", "id", task_id, {"state": "running", "started_at": util.now()})
        out = to_dict(self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,)))
        self.bus.publish("task", out)
        return out

    def append_logs(self, task_id: str, entries: list[dict]) -> int:
        """entries: [{stream, line}] in order. Returns new sequence number."""
        row = self.db.q1("SELECT host_id FROM tasks WHERE id=?", (task_id,))
        if row is None:
            raise util.not_found("unknown task")
        seq = int(self.db.scalar("SELECT COALESCE(MAX(seq),0) FROM task_logs WHERE task_id=?",
                                 (task_id,), 0) or 0)
        now = util.now()
        rows = []
        for e in entries[:2000]:
            seq += 1
            rows.append((task_id, seq, now, str(e.get("stream", "stdout"))[:16],
                         str(e.get("line", ""))[:8000]))
        if rows:
            with self.db.tx() as db:
                for r in rows:
                    db.insert("task_logs", dict(zip(
                        ("task_id", "seq", "ts", "stream", "line"), r)))
            self.bus.publish("task_log", {"task_id": task_id, "last_seq": seq,
                                          "count": len(rows)})
        return seq

    def set_progress(self, task_id: str, progress: int, note: str = "") -> None:
        self.db.update("tasks", "id", task_id, {"progress": max(0, min(100, int(progress)))})
        if note:
            self.append_logs(task_id, [{"stream": "progress", "line": note}])
        row = self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
        self.bus.publish("task", to_dict(row))

    def finish_task(self, task_id: str, state: str, exit_code: int | None = None,
                    error: str = "", result: Any = None) -> dict:
        if state not in TERMINAL_STATES:
            raise ValueError(f"not terminal: {state}")
        row = self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
        if row is None:
            raise util.not_found("unknown task")
        if row["state"] in TERMINAL_STATES:
            return to_dict(row)
        self.db.update("tasks", "id", task_id, {
            "state": state, "exit_code": exit_code,
            "error": (error or "")[:4000],
            "result": util.dumps(util.redact(result)) if result is not None else None,
            "progress": 100 if state == "succeeded" else row["progress"],
            "ended_at": util.now(),
        })
        out = to_dict(self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,)))
        self.bus.publish("task", out)
        self.db.audit(row["created_by"] or "system", f"task.finish:{row['action']}",
                      target=task_id, result=state,
                      detail={"exit_code": exit_code, "error": error[:400]})
        return out

    def cancel_task(self, task_id: str, actor: str = "") -> dict:
        row = self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
        if row is None:
            raise util.not_found("unknown task")
        if row["state"] in TERMINAL_STATES:
            raise util.conflict("task already finished")
        self.db.update("tasks", "id", task_id, {
            "state": "cancelled", "ended_at": util.now(),
            "error": "cancelled by operator",
        })
        out = to_dict(self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,)))
        self.bus.publish("task", out)
        self.db.audit(actor or "system", "task.cancel", target=task_id)
        self._notify()
        return out

    def reap_timeouts(self) -> int:
        cutoff = util.now() - CONFIG.task_max_runtime
        rows = self.db.q("SELECT id FROM tasks WHERE state IN ('dispatched','running') "
                         "AND COALESCE(started_at, dispatched_at, created_at) < ?", (cutoff,))
        for r in rows:
            self.finish_task(r["id"], "timeout",
                             error=f"task exceeded {CONFIG.task_max_runtime}s runtime")
        return len(rows)

    # ------------------------------------------------------------------ reader side
    def logs_since(self, task_id: str, after: int = 0, limit: int = 1000) -> list[dict]:
        rows = self.db.q(
            "SELECT seq, ts, stream, line FROM task_logs WHERE task_id=? AND seq>? "
            "ORDER BY seq ASC LIMIT ?", (task_id, int(after), int(limit)))
        return [dict(r) for r in rows]

    def agent_online(self, host_id: str) -> bool:
        row = self.db.q1(
            "SELECT last_seen FROM agents WHERE host_id=? AND revoked_at IS NULL "
            "ORDER BY last_seen DESC LIMIT 1", (host_id,))
        if row is None or not row["last_seen"]:
            return False
        return util.now() - row["last_seen"] < CONFIG.agent_offline_after
