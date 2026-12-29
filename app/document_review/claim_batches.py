"""D3/D5 独立批次的有界调度与通过校验的本机续跑检查点。"""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar, copy_context
from hashlib import sha256
import errno
import json
from pathlib import Path
from threading import BrokenBarrierError, Lock
from time import monotonic, sleep
from uuid import uuid4

from desktop_backend.files import MAX_MESSAGE, directory, encode, extended_path, publish, read_file
from desktop_backend.workspace import exclusive_lock


TRANSIENT_FAILURES = {"MODEL_TIMEOUT", "MODEL_CONNECTION_ERROR", "MODEL_HTTP_ERROR", "MODEL_CIRCUIT_OPEN"}
UNRESOLVED_FAILURES = TRANSIENT_FAILURES | {"MODEL_RESPONSE_LIMIT", "MODEL_OUTPUT_TRUNCATED", "MODEL_RESPONSE_UNAVAILABLE_OR_INVALID", "MODEL_REVIEW_UNAVAILABLE"}
CACHE_VERSION = 1
gateway_request_id = ContextVar("gateway_request_id", default=None)


class BatchDeferred(ValueError):
    """本轮传输故障已达到停止新请求的条件，原文仍待核。"""


class PriorBatchUnresolved(ValueError):
    """已发布的同输入批次仍待核，只有主动重试才能再次请求。"""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@contextmanager
def checkpoint_lock(path):
    # 不重复计费地等待已有批次发布检查点，覆盖较长的模型截止时间。
    deadline = monotonic() + 135
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(exclusive_lock(path))
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if monotonic() >= deadline:
                    raise BatchDeferred("MODEL_CIRCUIT_OPEN") from None
                sleep(.1)
        yield


class ClaimBatchCache:
    def __init__(self, path, identity, generation=0, refresh_ids=(), prior_paths=(), retry=False):
        self.path = directory(extended_path(path))
        self.identity = identity
        self.generation = generation
        self.refresh_ids = frozenset(refresh_ids)
        self.prior_paths = []
        for row in prior_paths:
            try:
                self.prior_paths.append((directory(extended_path(row["path"])), row["generation"]))
            except (OSError, ValueError):
                continue
        self.retry = retry
        self.prior_failures = {}
        self.layouts = {}
        self.closure = None
        self.closure_lock = Lock()

    def key(self, phase, payload):
        return sha256(json.dumps({"version": CACHE_VERSION, "identity": self.identity, "phase": phase,
                                 "payload": payload}, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                separators=(",", ":")).encode("utf-8")).hexdigest()

    def configure_prior(self, plan):
        from .decomposition_claims import RULE_VERSION, PROMPT_VERSION
        from .decomposition_review import REVIEW_RULE_VERSION, REVIEW_PROMPT_VERSION, REPAIR_PROMPT_VERSION

        review = plan.get("review", {})
        phases = [(f"D3:{RULE_VERSION}:{PROMPT_VERSION}", plan.get("extraction", {}).get("model_batches", [])),
                  (f"decomposition_review:{REVIEW_RULE_VERSION}:{REVIEW_PROMPT_VERSION}",
                   (review.get("independent_pass") or {}).get("calls", []))]
        phases.extend((f"decomposition_repair_{row['attempt']}:{REVIEW_RULE_VERSION}:{REPAIR_PROMPT_VERSION}", row["calls"])
                      for row in review.get("repair_history", []) if "calls" in row)
        for phase, calls in phases:
            self.layouts[phase] = [tuple(call["input_ids"]) for call in calls]
            for call in calls:
                if call.get("state") == "UNRESOLVED" and call.get("checkpoint_key") and call.get("reason") in UNRESOLVED_FAILURES:
                    self.prior_failures[call["checkpoint_key"]] = call["reason"]

    def paths(self, root, key, generation):
        base = root / f"{key}.json"
        if not generation:
            return [base]
        prior = [(int(p.stem.rsplit(".r", 1)[1]), p) for p in root.glob(f"{key}.r*.json")
                 if p.stem.rsplit(".r", 1)[1].isdigit()]
        return [p for n, p in sorted(prior, reverse=True) if n <= generation] + [base]

    def evaluate(self, phase, payload, invoke, validate, allow_provider, *, on_reuse=None):
        key = self.key(phase, payload)
        refresh = phase.startswith("decomposition_repair_") and any(
            row["id"].split("~", 1)[0] in self.refresh_ids or row["id"] in self.refresh_ids
            for row in payload.get("blocks", []))
        base = self.path / f"{key}.json"
        path = self.path / f"{key}.r{self.generation}.json" if self.generation else base
        gateway = isinstance(self.identity, dict) and self.identity.get("gateway") is True
        pending = base.with_suffix(".pending")
        with checkpoint_lock(self.path / f"{key}.lock"):
            candidates = [(path, True)]
            if not refresh:
                candidates += [(p, True) for p in self.paths(self.path, key, self.generation) if p != path]
                candidates += [(p, False) for root, generation in self.prior_paths if root != self.path
                               for p in self.paths(root, key, generation)]
            uncertain = False
            for checkpoint, own in candidates:
                if not self.retry and key in self.prior_failures and checkpoint != path:
                    raise PriorBatchUnresolved(self.prior_failures[key])
                marker = checkpoint.parent / pending.name
                if gateway and (marker.exists() or marker.is_symlink()):
                    uncertain = True
                if not checkpoint.is_file() or checkpoint.is_symlink():
                    continue
                try:
                    entry = json.loads(read_file(checkpoint, MAX_MESSAGE))
                    if not isinstance(entry, dict) or entry.get("version") != CACHE_VERSION or entry.get("key") != key:
                        raise ValueError("批次检查点身份不一致")
                    result = validate(entry["response"])
                    if not own:
                        try:
                            publish(path, encode(entry))
                        except (OSError, ValueError, TypeError):
                            pass
                except (OSError, KeyError, ValueError, TypeError, RecursionError):
                    pass
                else:
                    if on_reuse is not None:
                        on_reuse(key)
                    return result
                # 仅移除当前批次失效的内部派生检查点。
                if own:
                    checkpoint.unlink()
            if uncertain:
                raise PriorBatchUnresolved("MODEL_REQUEST_UNCONFIRMED")
            if not self.retry and key in self.prior_failures:
                raise PriorBatchUnresolved(self.prior_failures[key])
            if not allow_provider:
                raise BatchDeferred("MODEL_CIRCUIT_OPEN")
            if self.closure is not None and (self.closure.get("replay", True) or phase.startswith(self.closure["phase"])):
                # 正式核验时只允许一次定域复读。前两轮和抽取、独立清单仅回放已验证检查点。
                with self.closure_lock:
                    if not phase.startswith(self.closure["phase"]) or self.closure["remaining"] <= 0:
                        raise BatchDeferred("MODEL_CIRCUIT_OPEN")
                    self.closure["remaining"] -= 1
            if gateway:
                # 先登记请求号。只有完整回包通过校验并发布后，才允许清除待确认标记。
                request_id = str(uuid4())
                publish(pending, encode({"key": key, "request_id": request_id}))
                token = gateway_request_id.set(request_id)
                try:
                    response = invoke()
                except Exception as error:
                    if getattr(error, "before_send", False):
                        pending.unlink()
                    raise
                finally:
                    gateway_request_id.reset(token)
            else:
                response = invoke()
            result = validate(response)
            try:
                data = encode({"version": CACHE_VERSION, "key": key, "response": response})
                if len(data) <= MAX_MESSAGE:
                    publish(path, data)
                    if gateway:
                        pending.unlink()
            except (OSError, ValueError, TypeError):
                # 检查点写入失败不覆盖已完成的本轮有效校验结果。
                pass
            return result


def evaluate_batch(marker, phase, payload, invoke, validate, allow_provider):
    from harness.evidence_harness.runtime.skill_runtime import invoke_skill
    from .task_flow import compatibility, current

    def request():
        return invoke() if compatibility() else invoke_skill("F7", "prepare", phase, payload, invoke)

    cache = getattr(marker, "claim_batch_cache", None)
    if cache is not None:
        flow = current()
        on_reuse = flow.reused_batch if flow and flow.observer and not compatibility() else None
        return cache.evaluate(phase, payload, request, validate, allow_provider, on_reuse=on_reuse)
    if not allow_provider:
        raise BatchDeferred("MODEL_CIRCUIT_OPEN")
    return validate(request())


def checkpoint_key(marker, phase, payload):
    cache = getattr(marker, "claim_batch_cache", None)
    return {"checkpoint_key": cache.key(phase, payload)} if cache is not None else {}


def execute_batches(inputs, execute, marker, *, progress=None, stage=None):
    """依原有双批顺序判定熔断，已确认可派发的定向修复可使用第三槽。"""
    batches = list(inputs)
    total = len(batches)
    if progress is not None:
        progress(stage, 0, total)
    if not batches:
        return []
    width = min(2, max(1, getattr(marker, "claim_parallelism", 1)))
    repair = (stage or "").startswith("decomposition_repair_")
    slots = min(3, max(width, getattr(marker, "claim_repair_parallelism", width))) if repair else width
    guarded = getattr(marker, "claim_defer_transient", False)
    completed, failures = 0, 0
    circuit_open = False
    results = []
    def report(result):
        nonlocal completed
        if result[2].get("reason") != "MODEL_CIRCUIT_OPEN":
            completed += 1
        if progress is not None:
            progress(stage, completed, total)
    with ExitStack() as stack:
        pool = getattr(marker, "_claim_batch_executor", None)
        if pool is None:
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=slots))
        cancelled = getattr(marker, "_claim_batch_cancelled", None)
        start_barrier = getattr(marker, "_claim_batch_start_barrier", None)
        def run(batch, allow_provider):
            return execute(batch, allow_provider and (cancelled is None or not cancelled.is_set()))
        active, finished = {}, {}
        submitted = start = eligible_end = 0
        while start < total:
            end = min(start + width, total)
            if all(index in finished for index in range(start, end)):
                for index in range(start, end):
                    result = finished.pop(index)
                    if not result[2].get("reused_unresolved"):
                        failures = failures + 1 if result[2].get("reason") in TRANSIENT_FAILURES else 0
                    results.append(result)
                if guarded and failures >= 2:
                    circuit_open = True
                start = end
                continue
            if circuit_open:
                limit = end
            elif not guarded:
                limit = total
            else:
                eligible_end = max(eligible_end, end)
                # 两批中只要有一个能重置连续失败计数，组尾至多剩一次失败。
                # 后续组也有同样的证据时可继续补满空闲槽，熔断仍按原分组计算。
                while eligible_end < total and any(
                    not finished[index][2].get("reused_unresolved")
                    and finished[index][2].get("reason") not in TRANSIENT_FAILURES
                    for index in range(eligible_end - width, eligible_end) if index in finished
                ):
                    eligible_end = min(eligible_end + width, total)
                limit = eligible_end
            while submitted < limit and len(active) < slots:
                active[pool.submit(copy_context().run, run, batches[submitted], not circuit_open)] = submitted
                submitted += 1
                if submitted == 1 and start_barrier is not None and stage in {"decomposition_extract", "decomposition_review"}:
                    # 两轮各提交首批后继续派发；另一轮构建输入较慢时，已提交请求仍可执行。
                    try:
                        start_barrier.wait(timeout=.25)
                    except BrokenBarrierError:
                        pass
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                result = future.result()
                finished[active.pop(future)] = result
                report(result)
    return results
