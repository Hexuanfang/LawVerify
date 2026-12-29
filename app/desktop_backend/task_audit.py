"""只保存任务身份、依赖及状态。审计记录不能替代业务产物和发布校验。"""
from contextlib import closing, contextmanager, nullcontext
import json
import os
from pathlib import Path
import sqlite3
from threading import Lock
from time import time_ns
from uuid import uuid4

from document_review.task_flow import DocumentFlow, bind, digest
from .files import RequestError, directory, is_digest, is_id

ENV = "LAWVERIFY_INTERNAL_DOCUMENT_TASKS"
_DB = "task-audit-v1.sqlite"


class TaskAudit:
    def __init__(self, path, run_id, mode):
        self.path = Path(path)
        self.run_id = run_id
        self.mode = mode
        self.revision = None
        self.cancelled = None
        if not is_id(run_id) or mode not in ("candidate", "compatibility") or self.path.name != _DB:
            raise ValueError("invalid task audit")
        if not self.path.is_absolute() or self.path.is_symlink() or self.path.is_junction():
            raise ValueError("invalid task audit path")

    def connect(self):
        return closing(sqlite3.connect(self.path, timeout=10))

    def initialize(self, db):
        db.execute("""CREATE TABLE IF NOT EXISTS runs(
            run_id TEXT PRIMARY KEY, input_sha256 TEXT NOT NULL, mode TEXT NOT NULL,
            state TEXT NOT NULL, start_ns INTEGER NOT NULL, end_ns INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS events(
            sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
            action TEXT NOT NULL, state TEXT NOT NULL, dependencies TEXT NOT NULL, at_ns INTEGER NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS task_run ON events(run_id,sequence)")
        db.execute("""CREATE TABLE IF NOT EXISTS run_events(
            sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL, state TEXT NOT NULL, at_ns INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS attempts(
            attempt_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
            start_event INTEGER NOT NULL UNIQUE, end_event INTEGER, request_id TEXT, charge_kind TEXT,
            points INTEGER, account_sha256 TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS attempt_tasks ON attempts(run_id,task_id,end_event)")
        db.execute("CREATE INDEX IF NOT EXISTS attempt_requests ON attempts(request_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS review_refunds(
            run_id TEXT PRIMARY KEY, account_sha256 TEXT NOT NULL, settled INTEGER NOT NULL DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS budget(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), cap INTEGER NOT NULL, account_sha256 TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS budget_extensions(
            extension_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, account_sha256 TEXT NOT NULL,
            previous_cap INTEGER NOT NULL, new_cap INTEGER NOT NULL UNIQUE, committed INTEGER NOT NULL,
            reason TEXT NOT NULL, at_ns INTEGER NOT NULL, CHECK(new_cap > previous_cap))""")
        db.execute("CREATE INDEX IF NOT EXISTS event_tasks ON events(run_id,task_id,sequence)")

    def start(self, identity, *, max_points=None, account=None):
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.initialize(db)
            if max_points is not None:
                from .task_cost import configure
                configure(db, max_points, account)
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,NULL)",
                       (self.run_id, digest(identity), self.mode, "running", time_ns()))
            db.execute("INSERT INTO run_events(run_id,state,at_ns) VALUES(?,?,?)", (self.run_id, "running", time_ns()))

    def _finish(self, db, run_id, state):
        changed = db.execute("UPDATE runs SET state=?,end_ns=? WHERE run_id=? AND state='running'",
                             (state, time_ns(), run_id))
        if not changed.rowcount:
            return
        db.execute("INSERT INTO run_events(run_id,state,at_ns) VALUES(?,?,?)", (run_id, state, time_ns()))
        # 中断时未收口的外部请求保留预留额，绝不自动重放。
        for task, action, parents, request in db.execute("""SELECT a.task_id,e.action,e.dependencies,a.request_id
                FROM attempts a JOIN events e ON e.sequence=a.start_event WHERE a.run_id=? AND a.end_event IS NULL""",
                (run_id,)).fetchall():
            self._append(db, run_id, task, action, "unknown" if request else state, json.loads(parents))

    def finish(self, state):
        with self.connect() as db, db:
            self._finish(db, self.run_id, state)

    def _history_committed(self, db, run_id, history):
        # 只恢复已登记的完整回执。历史文件可能早于复核意见继承和最终登记落盘。
        if history is None:
            return False
        events = db.execute("""SELECT action,task_id,state,dependencies FROM events
            WHERE run_id=? AND action IN ('D7.publish','D7.history') ORDER BY sequence""",
                            (run_id,)).fetchall()
        if len(events) != 2:
            return False
        publish, registration = events
        if (publish[0] != "D7.publish" or publish[2] != "completed" or not is_digest(publish[1])
                or registration[0] != "D7.history" or registration[2] != "completed"):
            return False
        parents = (publish[1],)
        if (registration[3] != json.dumps(parents)
                or registration[1] != digest([run_id, "D7.history", run_id, parents])):
            return False
        if db.execute("""SELECT 1 FROM attempts a LEFT JOIN events e ON e.sequence=a.end_event
                WHERE a.run_id=? AND (e.sequence IS NULL OR e.run_id<>a.run_id OR e.task_id<>a.task_id
                OR e.state NOT IN ('completed','refunded')) LIMIT 1""", (run_id,)).fetchone():
            return False
        case_id = self.path.parent.name
        try:
            record = history.read(case_id, run_id)
            receipt = record["receipt"]
            current = history.workspace.latest(case_id)
            return (record["status"] == "COMPLETE" and receipt["summary"]["complete"] is True
                    and receipt.get("history_run_id") == run_id and current["revision"] == record["revision"])
        except (KeyError, OSError, ValueError, TypeError):
            return False

    def recover_abandoned(self, history=None):
        """仅在持有案卷作业锁时调用。未完成发送保留原请求号和预算。"""
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.initialize(db)
            for prior, in db.execute("SELECT run_id FROM runs WHERE state='running'").fetchall():
                state = "completed" if self._history_committed(db, prior, history) else "interrupted"
                self._finish(db, prior, state)

    def published(self, action, run_id=None, *, include_partial=True):
        """只链接已落盘的任务。旧案卷没有审计记录时仍按业务产物重新校验。"""
        with self.connect() as db:
            row = db.execute("""SELECT task_id FROM events WHERE run_id=? AND action=?
                AND (state='completed' OR (? AND state='partial')) ORDER BY sequence DESC LIMIT 1""",
                             (run_id or self.run_id, action, include_partial)).fetchone()
        return row[0] if row and is_digest(row[0]) else None

    def resume(self, prior_run):
        with self.connect() as db, db:
            self._finish(db, prior_run, "interrupted")
        return self.published("D7.checkpoint", prior_run)

    def _append(self, db, run_id, task, action, state, parents, *, payment=None):
        cursor = db.execute("""INSERT INTO events(run_id,task_id,action,state,dependencies,at_ns)
            VALUES(?,?,?,?,?,?)""", (run_id, task, action, state, json.dumps(parents), time_ns()))
        if state == "started":
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,NULL,?,?,?,?)",
                       (uuid4().hex, run_id, task, cursor.lastrowid, *(payment or (None, None, None, None))))
        elif state != "reused":
            db.execute("""UPDATE attempts SET end_event=? WHERE attempt_id=(
                SELECT attempt_id FROM attempts WHERE run_id=? AND task_id=? AND end_event IS NULL
                ORDER BY start_event DESC LIMIT 1)""", (cursor.lastrowid, run_id, task))

    def observe(self, event, parents):
        with self.connect() as db:
            self._record(db, event, parents)

    def _record(self, db, event, parents):
        if event.run_id != self.run_id or not is_digest(event.task_id) or not all(map(is_digest, parents)):
            raise ValueError("invalid task identity")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM runs WHERE run_id=? AND state='running'", (self.run_id,)).fetchone():
                raise ValueError("task run closed")
            self._append(db, self.run_id, event.task_id, event.action, event.state, parents)

    def replay(self, *, state_only=False):
        """只读重建运行、任务和尝试状态。旧版记录保留可读的任务投影。"""
        with self.connect() as db:
            db.execute("BEGIN")
            run = db.execute("SELECT mode,state,input_sha256 FROM runs WHERE run_id=?", (self.run_id,)).fetchone()
            if not run:
                raise RequestError("核验运行记录不存在。")
            states = [state for state, in db.execute(
                "SELECT state FROM run_events WHERE run_id=? ORDER BY sequence", (self.run_id,))]
            if states and states[-1] != run[1]:
                raise ValueError("inconsistent run events")
            if state_only:
                return {"runId": self.run_id, "state": run[1]}
            tasks = {}
            for seq, key, action, state, parents in db.execute("""SELECT sequence,task_id,action,state,dependencies
                    FROM events WHERE run_id=? ORDER BY sequence""", (self.run_id,)):
                dependencies = json.loads(parents)
                item = tasks.setdefault(key, {"taskId": key, "action": action, "dependencies": dependencies,
                                              "attempts": [], "events": []})
                if item["action"] != action:
                    raise ValueError("inconsistent task events")
                if item["dependencies"] != dependencies:
                    # 旧版并行回执可能在同一技能执行期间增加上游批次，保留每次观察的实际依赖。
                    item.setdefault("dependencyChanges", []).append([seq, dependencies])
                item["state"] = state
                item["events"].append([seq, state])
            for key, attempt, start, end, request, kind, points, state in db.execute("""SELECT a.task_id,a.attempt_id,
                    a.start_event,a.end_event,a.request_id,a.charge_kind,a.points,e.state FROM attempts a
                    LEFT JOIN events e ON e.sequence=a.end_event WHERE a.run_id=? ORDER BY a.start_event""", (self.run_id,)):
                tasks[key]["attempts"].append({"attemptId": attempt, "start": start, "end": end,
                    "requestId": request, "kind": kind, "points": points, "state": state or "started"})
            from .task_cost import totals
            return {"runId": self.run_id, "mode": run[0], "state": run[1], "inputDigest": run[2],
                    "runEvents": states, "tasks": list(tasks.values()), "budget": totals(db)}

    def check_dispatch(self):
        """报价期间允许修改案卷，发送前按作业启动时的版本重新核对。"""
        if self.cancelled is not None and self.cancelled.is_set():
            raise RequestError("核验任务已取消。")
        if self.revision is None:
            return
        from .workspace import Workspace, exclusive_lock
        case = self.path.parent
        with exclusive_lock(case.parents[1] / ".workspace-lock"):
            versions = Workspace.versions(case)
            if not versions or versions[-1] != self.revision:
                raise RequestError("案卷已更新，请用当前版本重新核验。")

    def env(self, prepared):
        prior = self.published("D7.resume")
        return json.dumps([str(self.path), self.run_id, self.mode, prepared, prior, self.revision])

    def flow(self, prepared=None, *, observer=None):
        return DocumentFlow(self.run_id, self.mode, observer or self.observe, prepared=prepared, audit=self)

    @contextmanager
    def verification_flow(self, prepared):
        """核验子进程复用审计连接。每条事件独立提交，账务继续使用独立事务。"""
        lock = Lock()
        with closing(sqlite3.connect(self.path, timeout=10, check_same_thread=False)) as db:
            # 日志模式切换是可选优化，不能占用事件提交的等待预算。
            db.execute("PRAGMA busy_timeout=0")
            try:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
            except sqlite3.OperationalError as exc:
                # 有其他读者时可能无法切换日志模式，沿用已有模式。
                if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
            finally:
                db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA synchronous=FULL")

            def observe(event, parents):
                with lock:
                    self._record(db, event, parents)

            yield self.flow(prepared, observer=observe)


@contextmanager
def worker_flow():
    value = os.environ.pop(ENV, None)
    if not value:
        yield
        return
    path, run_id, mode, prepared, prior, revision = json.loads(value)
    if revision is not None and (type(revision) is not int or revision < 1):
        raise ValueError("invalid task revision")
    if any(item is not None and not is_digest(item) for item in (prepared, prior)):
        raise ValueError("invalid prepared task")
    audit = TaskAudit(path, run_id, mode)
    audit.revision = revision
    if mode == "candidate" and prepared is not None:
        context = audit.verification_flow(prepared)
    else:
        context = nullcontext(audit.flow(prepared))
    with context as flow, bind(flow):
        if prior:
            flow.stage("D7.resume", prior)
        yield


def execute(workspace, request, job, mode, action):
    """单个桌面作业拥有独立的取消状态和审计身份。"""
    with workspace.task_lock(request["caseId"]):
        return _execute_locked(workspace, request, job, mode, action)


def _execute_locked(workspace, request, job, mode, action):
    case_id = request["caseId"]
    with workspace.lock():
        case = directory(workspace.root / "cases" / case_id)
        audit = TaskAudit(case / _DB, job["run_id"], mode)
        audit.revision = request.get("revision")
        audit.cancelled = job["cancelled"]
        from .review_history import ReviewHistory
        audit.recover_abandoned(ReviewHistory(workspace))
        snapshot = workspace.latest(case_id)
        from .task_cost import account_identity
        limit = request["review"].get("maxPoints")
        saved_limit = snapshot["snapshot"].get("maxPoints") if snapshot else None
        if saved_limit is not None and request["review"].get("allowOnline"):
            if limit is not None and limit != saved_limit:
                raise RequestError("任务积分上限与案卷设定不一致。")
            limit = saved_limit
        audit.start([job["identity"], snapshot["snapshot"] if snapshot else None, mode, limit],
                    max_points=limit, account=account_identity() if limit is not None else None)
    job["audit"] = audit
    from .task_cost import schedule_review_refunds
    review = request["review"]
    online_review = job["identity"]["kind"] in ("review", "preparation", "caseLookup") and review.get("allowOnline") and not review.get("auditOnly")
    try:
        if online_review:
            # 已有未决请求时，在整篇核验前提示对账，避免为每个段落重复生成阻断结果。
            from .task_cost import refresh_review_charges, totals
            schedule_review_refunds(audit)
            refresh_review_charges(audit)
            with audit.connect() as db:
                if totals(db)["unknownRequests"]:
                    raise RequestError("本案有请求尚未确认扣费，请先在任务中心核对扣费。")
            audit.check_dispatch()
        with bind(audit.flow()):
            result = action(request, job)
    except BaseException:
        audit.finish("cancelled" if job["cancelled"].is_set() else "failed")
        if online_review:
            schedule_review_refunds(audit)
        raise
    state = "cancelled" if job["cancelled"].is_set() else (
        "partial" if result.get("summary", {}).get("complete") is False else "completed")
    if state != "cancelled" and job["identity"]["kind"] == "review" and not result.get("history_run_id"):
        state = "partial"
    audit.finish(state)
    if online_review:
        schedule_review_refunds(audit)
    if state == "partial" and online_review:
        # 片段可共享一次网关请求，待核账笔数以实际发送的请求为准。
        from .task_cost import refresh_review_charges
        result["pending_charge_count"] = refresh_review_charges(audit, current_only=True)
    return result
