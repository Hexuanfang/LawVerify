"""D3/D5 独立批次的有界调度与通过校验的本机续跑检查点。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import errno
import json
from pathlib import Path
from time import monotonic, sleep

from desktop_backend.files import MAX_MESSAGE, directory, encode, publish, read_file
from desktop_backend.workspace import exclusive_lock


TRANSIENT_FAILURES = {"MODEL_TIMEOUT", "MODEL_CONNECTION_ERROR", "MODEL_HTTP_ERROR", "MODEL_CIRCUIT_OPEN"}
UNRESOLVED_FAILURES = TRANSIENT_FAILURES | {"MODEL_RESPONSE_LIMIT", "MODEL_OUTPUT_TRUNCATED", "MODEL_RESPONSE_UNAVAILABLE_OR_INVALID", "MODEL_REVIEW_UNAVAILABLE"}
CACHE_VERSION = 1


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
        self.path = directory(Path(path))
        self.identity = identity
        self.generation = generation
        self.refresh_ids = frozenset(refresh_ids)
        self.prior_paths = []
        for row in prior_paths:
            try:
                self.prior_paths.append((directory(Path(row["path"])), row["generation"]))
            except (OSError, ValueError):
                continue
        self.retry = retry
        self.prior_failures = {}
        self.layouts = {}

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

    def evaluate(self, phase, payload, invoke, validate, allow_provider):
        key = self.key(phase, payload)
        refresh = phase.startswith("decomposition_repair_") and any(
            row["id"] in self.refresh_ids for row in payload.get("blocks", []))
        base = self.path / f"{key}.json"
        path = self.path / f"{key}.r{self.generation}.json" if self.generation else base
        with checkpoint_lock(self.path / f"{key}.lock"):
            candidates = [(path, True)]
            if not refresh:
                candidates += [(p, True) for p in self.paths(self.path, key, self.generation) if p != path]
                candidates += [(p, False) for root, generation in self.prior_paths if root != self.path
                               for p in self.paths(root, key, generation)]
            for checkpoint, own in candidates:
                if not self.retry and key in self.prior_failures and checkpoint != path:
                    raise PriorBatchUnresolved(self.prior_failures[key])
                if not checkpoint.is_file() or checkpoint.is_symlink():
                    continue
                try:
                    entry = json.loads(read_file(checkpoint, MAX_MESSAGE))
                    if isinstance(entry, dict) and entry.get("version") == CACHE_VERSION and entry.get("key") == key:
                        result = validate(entry["response"])
                        if not own:
                            try:
                                publish(path, encode(entry))
                            except (OSError, ValueError, TypeError):
                                pass
                        return result
                except (OSError, KeyError, ValueError, TypeError, RecursionError):
                    pass
                # 仅移除当前批次失效的内部派生检查点。
                if own:
                    checkpoint.unlink()
            if not self.retry and key in self.prior_failures:
                raise PriorBatchUnresolved(self.prior_failures[key])
            if not allow_provider:
                raise BatchDeferred("MODEL_CIRCUIT_OPEN")
            response = invoke()
            result = validate(response)
            try:
                data = encode({"version": CACHE_VERSION, "key": key, "response": response})
                if len(data) <= MAX_MESSAGE:
                    publish(path, data)
            except (OSError, ValueError, TypeError):
                # 检查点写入失败不覆盖已完成的本轮有效校验结果。
                pass
            return result


def evaluate_batch(marker, phase, payload, invoke, validate, allow_provider):
    cache = getattr(marker, "claim_batch_cache", None)
    if cache is not None:
        return cache.evaluate(phase, payload, invoke, validate, allow_provider)
    if not allow_provider:
        raise BatchDeferred("MODEL_CIRCUIT_OPEN")
    return validate(invoke())


def checkpoint_key(marker, phase, payload):
    cache = getattr(marker, "claim_batch_cache", None)
    return {"checkpoint_key": cache.key(phase, payload)} if cache is not None else {}


def execute_batches(inputs, execute, marker, *, progress=None, stage=None):
    """最多两个独立批次并行；按输入次序消费结果、连续两次传输故障后停止新请求。"""
    batches = list(inputs)
    total = len(batches)
    if progress is not None:
        progress(stage, 0, total)
    if not batches:
        return []
    width = min(2, max(1, getattr(marker, "claim_parallelism", 1)))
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
    with ThreadPoolExecutor(max_workers=width) as pool:
        for start in range(0, total, width):
            wave = batches[start:start + width]
            allow_provider = not circuit_open
            futures = {pool.submit(execute, batch, allow_provider): index for index, batch in enumerate(wave)}
            ordered = {}
            for future in as_completed(futures):
                result = future.result()
                ordered[futures[future]] = result
                report(result)
            for index in range(len(wave)):
                result = ordered[index]
                if not result[2].get("reused_unresolved"):
                    failures = failures + 1 if result[2].get("reason") in TRANSIENT_FAILURES else 0
                results.append(result)
            if guarded and failures >= 2:
                circuit_open = True
    return results
