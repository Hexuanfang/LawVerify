"""受信代码注册技能和扩展。运行期只读，钩子仅能读取任务身份和状态。"""
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from threading import RLock
from types import MappingProxyType
from uuid import uuid4

from ..core.contracts import HarnessError, require


@dataclass(frozen=True)
class Invocation:
    action: str
    task_id: str
    state: str = "started"


@dataclass(frozen=True)
class Plugin:
    name: str
    initialize: object = nullcontext
    before: object = None
    after: object = None
    actions: tuple = ()
    handlers: tuple = ()


_active = ContextVar("active_plugins", default=None)
_task = ContextVar("active_task", default=None)
_meter = ContextVar("request_meter", default=None)


@contextmanager
def meter_scope(meter):
    token = _meter.set(meter)
    try:
        yield
    finally:
        _meter.reset(token)


def metered(kind, request_id):
    meter = _meter.get()
    return meter(kind, request_id) if meter else nullcontext()


class PluginRegistry:
    def __init__(self):
        self._plugins = {}
        self._actions = {}
        self._handlers = {}
        self._lock = RLock()
        self._sessions = 0

    def register(self, plugin):
        with self._lock:
            require(not self._sessions, "PLUGIN_REGISTRY_ACTIVE")
            require(isinstance(plugin, Plugin) and plugin.name and plugin.name not in self._plugins,
                    "DUPLICATE_PLUGIN")
            require(callable(plugin.initialize) and all(hook is None or callable(hook)
                    for hook in (plugin.before, plugin.after)), "INVALID_PLUGIN")
            names = plugin.actions + tuple(name for name, _ in plugin.handlers)
            require(all(isinstance(name, str) and name for name in names)
                    and all(callable(handler) for _, handler in plugin.handlers), "INVALID_PLUGIN_ACTION")
            require(len(set(names)) == len(names) and not self._actions.keys() & set(names), "DUPLICATE_PLUGIN_ACTION")
            self._plugins[plugin.name] = plugin
            self._actions.update(dict.fromkeys(names, plugin.name))
            self._handlers.update(plugin.handlers)

    def dispatch(self, action, *args, **kwargs):
        handler = self._handlers.get(action)
        require(handler is not None, "UNREGISTERED_PLUGIN_ACTION")
        with self.session() if _active.get() is None else nullcontext():
            require(self._plugins[self._actions[action]] in _active.get(), "INACTIVE_PLUGIN")
            return invoke(action, None, lambda: handler(*args, **kwargs))

    @contextmanager
    def session(self):
        with self._lock:
            self._sessions += 1
            plugins = tuple(self._plugins.values())
        try:
            with ExitStack() as stack:
                for plugin in plugins:
                    stack.enter_context(plugin.initialize())
                with self.bind(plugins):
                    yield
        finally:
            with self._lock:
                self._sessions -= 1

    @contextmanager
    def bind(self, plugins):
        token = _active.set(plugins)
        try:
            yield
        finally:
            _active.reset(token)

    @property
    def actions(self):
        return MappingProxyType(self._actions)


registry = PluginRegistry()


@contextmanager
def plugin_scope():
    if _active.get() is not None:
        yield
    else:
        with registry.session():
            yield


def task_identity():
    return _task.get()


def invoke(action, task_id, handler):
    """前置拒绝直接终止。已进入的后置钩子按注册顺序收到最终状态。"""
    with plugin_scope():
        info = Invocation(action, task_id or uuid4().hex)
        token = _task.set(info.task_id)
        hooks = []
        state = "failed"
        try:
            for plugin in _active.get():
                if plugin.before and plugin.before(info) is False:
                    raise HarnessError("PLUGIN_ACTION_DENIED")
                if plugin.after:
                    hooks.append(plugin.after)
            result = handler()
            state = "completed"
            return result
        except BaseException as error:
            if isinstance(error, HarnessError) and error.code in ("TASK_CANCELLED", "PLUGIN_ACTION_DENIED"):
                state = "cancelled" if error.code == "TASK_CANCELLED" else "denied"
            raise
        finally:
            _task.reset(token)
            failure = None
            for hook in hooks:
                try:
                    if hook(replace(info, state=state)) is False:
                        raise HarnessError("PLUGIN_POST_CHECK_FAILED")
                except Exception as error:
                    failure = error
            if failure and state == "completed":
                raise HarnessError("PLUGIN_POST_CHECK_FAILED") from failure
