from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from copy import deepcopy
import json
from threading import Lock
from time import monotonic

from evidence_harness.adapters.mcp import MCPConnection, QUOTA_EXHAUSTED
from evidence_harness.core.contracts import HarnessError


RESULT_TTL = 60
RESULT_CAPACITY = 64
QUOTA_PAUSE_SECONDS = 60
MAX_RESOURCE_BYTES = 256 * 1024


class SourceQueries:
    def __init__(self, ttl=RESULT_TTL):
        self.lock = Lock()
        self.active = {}
        self.completed = OrderedDict()
        self.ttl = ttl

    def fetch(self, key, run, *, remaining, share_pending, cacheable, validated_only=False):
        with self.lock:
            cached = self.completed.get(key)
            if (cached is not None and monotonic() < cached[0]
                    and (not validated_only or cacheable(cached[1]))):
                self.completed.move_to_end(key)
                return deepcopy(cached[1])
            if cached is not None:
                del self.completed[key]
            pending = self.active.get(key) if share_pending else None
            owner = share_pending and pending is None
            if owner:
                pending = self.active[key] = Future()

        if not share_pending:
            return run()
        if not owner:
            try:
                snapshot = pending.result(timeout=remaining)
            except TimeoutError:
                raise HarnessError("RUN_DEADLINE") from None
            except HarnessError:
                if not validated_only:
                    raise
                return run()
            if validated_only and (snapshot is None or not cacheable(snapshot)):
                return run()
            return deepcopy(snapshot)

        try:
            result = run()
            valid = cacheable(result)
            snapshot = deepcopy(result) if valid or not validated_only else None
            with self.lock:
                if valid:
                    self.completed[key] = (monotonic() + self.ttl, snapshot)
                    if len(self.completed) > RESULT_CAPACITY:
                        self.completed.popitem(last=False)
                pending.set_result(snapshot)
            return result
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self.lock:
                del self.active[key]


class ProviderQuota:
    def __init__(self, stop_for_run=False):
        self.lock = Lock()
        self.paused = OrderedDict()
        self.stop_for_run = stop_for_run

    def check(self, key):
        with self.lock:
            if self.paused.get(key, 0) > monotonic():
                raise HarnessError(QUOTA_EXHAUSTED)
            self.paused.pop(key, None)

    def record(self, key, error):
        if error.code == QUOTA_EXHAUSTED:
            with self.lock:
                now = monotonic()
                if self.paused.get(key, 0) <= now:
                    self.paused[key] = float("inf") if self.stop_for_run else now + QUOTA_PAUSE_SECONDS
                    self.paused.move_to_end(key)
                    if len(self.paused) > RESULT_CAPACITY:
                        self.paused.popitem(last=False)


class DocumentConnections:
    """同一文书、凭据及供应商端点复用已完成握手的 MCP 会话。"""

    def __init__(self):
        self.lock = Lock()
        self.leases = {}
        self.sessions = {}

    @contextmanager
    def open(self, key, connect, endpoint, token, deadline):
        with self.lock:
            lease = self.leases.setdefault(key, Lock())
        if not lease.acquire(timeout=max(0, deadline - monotonic())):
            raise HarnessError("MCP_TIMEOUT")
        try:
            if deadline <= monotonic():
                raise HarnessError("MCP_TIMEOUT")
            if key not in self.sessions:
                manager = connect(endpoint, token, deadline)
                connection = manager.__enter__()
                if not isinstance(connection, MCPConnection):
                    try:
                        yield connection
                    finally:
                        manager.__exit__(None, None, None)
                    return
                self.sessions[key] = manager, connection
            manager, connection = self.sessions[key]
            connection.deadline = deadline
            try:
                yield connection
            except BaseException:
                # 失败会话丢弃，当前工具请求不自动重发，避免未知状态下重复消费。
                self.sessions.pop(key, None)
                with suppress(HarnessError):
                    manager.__exit__(None, None, None)
                raise
        finally:
            lease.release()

    def close(self):
        with self.lock:
            leases = list(self.leases.items())
        for key, lease in leases:
            if lease.acquire(timeout=0.5):
                try:
                    session = self.sessions.pop(key, None)
                    if session is not None:
                        manager, connection = session
                        connection.deadline = monotonic() + 0.5
                        with suppress(HarnessError):
                            manager.__exit__(None, None, None)
                finally:
                    lease.release()


class QuotaConnection:
    def __init__(self, connection, quota, key, shared=None):
        self.connection, self.quota, self.key = connection, quota, key
        self.shared = shared

    def _call(self, operation, *args):
        self.quota.check(self.key)
        try:
            return operation(*args)
        except HarnessError as error:
            self.quota.record(self.key, error)
            raise

    def tool(self, name, arguments):
        return self._call(self.connection.tool, name, arguments)

    def shared_tool(self, name, arguments, validated):
        if self.shared is None:
            return self.tool(name, arguments)

        def cacheable(response):
            return validated(response) and len(json.dumps(response, ensure_ascii=True)) <= MAX_RESOURCE_BYTES

        return self.shared(name, arguments, lambda: self.tool(name, arguments), cacheable)

    def tools(self):
        return self._call(self.connection.tools)
