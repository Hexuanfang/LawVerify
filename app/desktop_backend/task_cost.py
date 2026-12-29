"""案卷预算按网关请求预留，跨作业和子进程使用同一 SQLite 写事务。"""
from contextlib import closing, contextmanager
import json
import sqlite3
from time import sleep, time_ns
from threading import Lock, Thread
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import UUID

from document_review.task_flow import digest
from .account import NoRedirect
from .files import RequestError, is_digest, is_id
from .gateway import authorization_identity, gateway_origin, gateway_token


KINDS = {"evidence_summary", "document_parse", "case_reference"}
UNCONFIRMED = "MODEL_REQUEST_UNCONFIRMED"


class BudgetError(ValueError):
    before_send = True

    def __init__(self, code):
        self.reason = code
        super().__init__(code)


def account_identity():
    return digest([gateway_origin(), authorization_identity(gateway_token())])


def quote(kind):
    request = Request(gateway_origin() + "/api/account/points/quote",
                      json.dumps({"actionType": kind}).encode(),
                      {"Authorization": "Bearer " + gateway_token(), "Content-Type": "application/json"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            reply = json.loads(response.read(65537))
        data = reply["data"]
        price = data["requiredPoints"]
        balance = data["pointsBalance"]
        if (reply["success"] is not True or data["policy"]["actionType"] != kind or data["units"] != 1
                or type(price) is not int or not 0 <= price <= 2**31 or type(balance) is not int):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise BudgetError("CASE_QUOTE_UNAVAILABLE") from error
    if balance < price:
        raise BudgetError("CASE_BALANCE_INSUFFICIENT")
    return price


def _legacy_refund(origin, headers, request_id, kind):
    """旧网关的消费流水可能仍在执行中，只有完整退款对才能证明终态。"""
    request = Request(origin + "/api/account/point-ledger", headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        reply = json.loads(response.read(1024 * 1024 + 1))
    items = reply["data"]["items"]
    if reply["success"] is not True or not isinstance(items, list):
        raise ValueError
    keys = ("ai:" + request_id, "ai-refund:" + request_id)
    matches = [row for row in items if row.get("operationKey") in keys]
    if len(matches) != 2:
        raise RequestError("最近的积分流水中缺少完整的扣费和退款记录。")
    entries = {row["operationKey"]: row for row in matches}
    debit, refund = (entries[key] for key in keys)
    points = refund["delta"]
    if (debit["entryType"] != "consume" or refund["entryType"] != "refund"
            or debit["actionType"] != kind or refund["actionType"] != kind
            or type(points) is not int or not 0 < points <= 2**31
            or type(debit["delta"]) is not int or debit["delta"] != -points
            or not debit["id"] or not refund["id"] or debit["id"] == refund["id"]):
        raise ValueError
    return "refunded", points


def _charge(request_id, kind, *, timeout=10, allow_legacy=True, review_id=None):
    """只接受已结算流水或本轮网关明确登记的待退请求。"""
    origin = gateway_origin()
    headers = {"Authorization": "Bearer " + gateway_token()}
    if review_id:
        headers["X-Ai-Review-Run-Id"] = review_id
    path = "/api/ai/requests/" + request_id + "/charge"
    request = Request(origin + path, headers=headers)
    try:
        try:
            with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
                data = json.loads(response.read(65537))
        except HTTPError as error:
            if error.code != 404:
                raise
            with error:
                body = json.loads(error.read(8193))
            if (allow_legacy and body.get("success") is False and
                    body.get("error") == {"message": "Route not found: GET " + path}):
                return _legacy_refund(origin, headers, request_id, kind)
            raise
        points = data["points"]
        deferred = data["status"] == "refund_pending" and review_id and data.get("reviewId") == review_id
        if (data["requestId"] != request_id or data["actionType"] != kind
                or not (data["status"] in ("succeeded", "refunded") or deferred)
                or type(points) is not int or not 0 < points <= 2**31):
            raise ValueError
    except HTTPError as error:
        if error.code in (401, 403):
            raise RequestError("请核对登录账号及网关查询权限。") from error
        if error.code == 404:
            raise RequestError("网关未提供可核实的扣费或退款记录。") from error
        raise RequestError(f"网关账务查询返回 HTTP {error.code}。") from error
    except OSError as error:
        raise RequestError("网关账务查询连接失败，请检查网络后重试。") from error
    except RequestError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        raise RequestError("账务回执未通过校验，保留预留积分并暂停新请求。") from error
    return ("completed" if data["status"] == "succeeded" else "refunded"), points


def reconcile(audit, request_id):
    """显式对账只处理本案已结束作业的未知请求，不触发模型、重发或退款。"""
    return _settle(audit, request_id)


def _settle(audit, request_id, *, interrupted_task=None, automatic=False, review_id=None):
    """运行中只允许查询刚刚断开的这一次请求，已结束作业仍走显式对账。"""
    try:
        if not isinstance(request_id, str) or str(UUID(request_id)) != request_id:
            raise ValueError
    except ValueError as error:
        raise RequestError("核验请求编号无效。") from error
    account = account_identity()

    def lookup(db):
        rows = db.execute("""SELECT a.attempt_id,a.task_id,a.charge_kind,a.end_event,e.state,e.action,e.dependencies
            FROM attempts a JOIN events e ON e.sequence=a.end_event
            JOIN runs r ON r.run_id=a.run_id
            WHERE a.run_id=? AND a.request_id=? AND a.account_sha256=?
              AND (r.state<>'running' OR a.task_id=?)
              AND e.run_id=a.run_id AND e.task_id=a.task_id""",
                          (audit.run_id, request_id, account, interrupted_task)).fetchall()
        if len(rows) != 1 or rows[0][4] not in ("unknown", "completed", "refunded", "refund_pending"):
            raise RequestError("当前账号或核验任务与待对账请求不符。")
        return rows[0]

    with audit.connect() as db:
        original = lookup(db)
    if original[4] not in ("unknown", "refund_pending"):
        return {"requestId": request_id, "state": original[4]}
    state, points = _charge(request_id, original[2], timeout=2 if automatic else 10,
                            allow_legacy=not automatic, **({"review_id": review_id} if review_id else {}))
    if state == original[4]:
        return {"requestId": request_id, "state": state}
    if account_identity() != account:
        raise RequestError("对账期间账号已变化。")
    with audit.connect() as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = lookup(db)
        if row == original:
            attempt, task, _, end, _, action, dependencies = row
            # 追加结算事件，保留原 unknown 事件及请求号，重启后仍能回放。
            audit._append(db, audit.run_id, task, action, state, json.loads(dependencies))
            updated = db.execute("""UPDATE attempts SET points=?,end_event=last_insert_rowid()
                WHERE attempt_id=? AND end_event=?""", (points, attempt, end))
            if updated.rowcount != 1:
                raise RequestError("核验请求账务已变化。")
        elif row[4] != state:
            raise RequestError("核验请求终态不一致。")
    return {"requestId": request_id, "state": state}


def finish_gateway_review(origin, token, review_id):
    request = Request(origin + "/api/ai/reviews/" + review_id + "/finish",
                      headers={"Authorization": "Bearer " + token}, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=10) as reply:
        data = json.loads(reply.read(1024 * 1024 + 1))
    if (not isinstance(data, dict) or data.get("reviewId") != review_id
            or type(data.get("running")) is not int or not isinstance(data.get("refunded"), list)):
        raise RequestError("统一退款回执无效。")
    return data


_refund_lock = Lock()
_refund_workers = {}


def schedule_review_refunds(audit):
    """本机队列只负责唤醒。待结算记录留在案卷账本，退出后可在下次任务继续。"""
    try:
        with audit.connect() as db:
            if not db.execute("SELECT 1 FROM review_refunds WHERE settled=0 LIMIT 1").fetchone():
                return
    except sqlite3.Error:
        return

    def settle():
        while True:
            try:
                finish_review_refunds(audit)
            except (RequestError, OSError, ValueError, sqlite3.Error):
                pass
            finally:
                with _refund_lock:
                    again = _refund_workers.pop(audit.path, False)
                    if again:
                        _refund_workers[audit.path] = False
            if not again:
                break

    with _refund_lock:
        if audit.path in _refund_workers:
            _refund_workers[audit.path] = True
            return
        _refund_workers[audit.path] = False
        try:
            Thread(target=settle, name="review-refunds", daemon=True).start()
        except RuntimeError:
            _refund_workers.pop(audit.path, None)


def finish_review_refunds(audit):
    """统一结算已结束的任务。关闭请求可重放，供应商调用和扣费不可重放。"""
    # 异步返回时案卷可能已经删除，不得重新创建数据库。
    uri = audit.path.as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
        batches = db.execute("""SELECT b.run_id,b.account_sha256 FROM review_refunds b
            JOIN runs r ON r.run_id=b.run_id WHERE b.settled=0 AND r.state<>'running'
            ORDER BY r.start_ns DESC""").fetchall()
    for run_id, owner in batches:
        try:
            if account_identity() != owner:
                continue
            review_id = str(UUID(run_id))
            data = finish_gateway_review(gateway_origin(), gateway_token(), review_id)
            if data["running"] != 0:
                continue
            if account_identity() != owner:
                continue
            with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                for request_id in data["refunded"]:
                    rows = db.execute("""SELECT a.attempt_id,a.task_id,a.end_event,e.action,e.dependencies,e.state
                        FROM attempts a JOIN events e ON a.end_event=e.sequence
                        WHERE a.run_id=? AND a.account_sha256=? AND a.request_id=? AND e.state<>'not_sent'""",
                        (run_id, owner, request_id)).fetchall()
                    if len(rows) != 1:
                        raise RequestError("统一退款回执与当前任务不符。")
                    attempt, task, end, action, parents, state = rows[0]
                    if state != "refunded":
                        audit._append(db, run_id, task, action, "refunded", json.loads(parents))
                        db.execute("UPDATE attempts SET end_event=last_insert_rowid() WHERE attempt_id=? AND end_event=?",
                                   (attempt, end))
                db.execute("UPDATE review_refunds SET settled=1 WHERE run_id=? AND account_sha256=?", (run_id, owner))
        except (RequestError, OSError, ValueError, sqlite3.Error, KeyError, TypeError, RecursionError):
            # 离线、旧网关或结算未完成时保留批次，下一轮开始前再次核对。
            continue


def refresh_review_charges(audit, *, current_only=False):
    """重新读取已结束核验的未决账务。只查询同一账号，未结算时保持原阻断。"""
    from .task_audit import TaskAudit

    with audit.connect() as db:
        pending = db.execute("""SELECT a.run_id,a.request_id,a.account_sha256,a.charge_kind,b.run_id
            FROM attempts a JOIN events e ON e.sequence=a.end_event
            JOIN runs r ON r.run_id=a.run_id
            LEFT JOIN review_refunds b ON b.run_id=a.run_id AND b.account_sha256=a.account_sha256
            WHERE e.state='unknown' AND r.state<>'running' AND (?=0 OR a.run_id=?)
            ORDER BY a.start_event""", (current_only, audit.run_id)).fetchall()
    if not pending:
        return 0
    # 一次断连可能同时影响多个正在执行的批次。避免在离线时连续长时间等待。
    remaining = len(pending)
    for run_id, request_id, owner, kind, group in pending[:4]:
        if kind not in KINDS:
            continue
        try:
            if owner != account_identity():
                continue
            prior = TaskAudit(audit.path, run_id, audit.mode)
            _settle(prior, request_id, automatic=True, review_id=str(UUID(group)) if group else None)
        except (RequestError, OSError, ValueError, sqlite3.Error):
            continue
        remaining -= 1
    return remaining


def recovery_status(audit, *, preparation=False):
    """恢复探测只检查网关和已登记的请求，不执行分析或新增消费。"""
    with audit.connect() as db:
        run = db.execute("SELECT state FROM runs WHERE run_id=?", (audit.run_id,)).fetchone()
        owners = {row[0] for row in db.execute(
            "SELECT DISTINCT account_sha256 FROM attempts WHERE run_id=? AND request_id IS NOT NULL", (audit.run_id,))}
    expected = "failed" if preparation else "partial"
    if not run or run[0] != expected or not owners or owners != {account_identity()}:
        return "hold"
    try:
        request = Request(gateway_origin() + "/api/ai/status", headers={"Authorization": "Bearer " + gateway_token()})
        with build_opener(NoRedirect()).open(request, timeout=4) as response:
            status = json.loads(response.read(65537))
        if not isinstance(status, dict) or status.get("chat") is not True:
            return "hold"
    except HTTPError as error:
        return "hold" if error.code in (401, 403, 404) else "waiting"
    except (OSError, ValueError, RecursionError):
        return "waiting"
    schedule_review_refunds(audit)
    refresh_review_charges(audit)
    with audit.connect() as db:
        if totals(db)["unknownRequests"]:
            return "waiting"
        # 已扣费但回包丢失时保留人工确认，避免对同一次中断自动再次计费。
        lost = db.execute("""SELECT 1 FROM attempts a JOIN events e ON e.sequence=a.end_event
            WHERE a.run_id=? AND a.request_id IS NOT NULL AND e.state='completed'
            AND EXISTS (SELECT 1 FROM events u WHERE u.task_id=a.task_id AND u.run_id=a.run_id
                        AND u.sequence BETWEEN a.start_event AND a.end_event AND u.state='unknown')""",
                          (audit.run_id,)).fetchone()
    return "hold" if lost else "ready"


def ocr_charges(path):
    """读取本案当前账号已结束作业的 OCR 请求终态。"""
    if not path.is_file() or path.is_symlink() or path.is_junction():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("""SELECT a.request_id,e.state FROM attempts a
            JOIN runs r ON r.run_id=a.run_id
            JOIN events e ON e.sequence=a.end_event AND e.run_id=a.run_id AND e.task_id=a.task_id
            WHERE a.account_sha256=? AND a.charge_kind='document_parse' AND a.request_id IS NOT NULL
              AND r.state<>'running' AND r.end_ns IS NOT NULL
              AND e.action='gateway.document_parse' AND e.state IN ('unknown','completed','refunded')""",
                          (account_identity(),))
        return dict(rows)


def refunded_ocr_requests(path):
    return {request_id for request_id, state in ocr_charges(path).items() if state == "refunded"}


def claim_request_retryable(audit, request_id):
    """主张拆解的标记绑定单个请求号。仅接受同账号已结束运行的退款或未发送记录。"""
    if not isinstance(request_id, str) or not audit:
        return False
    try:
        if str(UUID(request_id)) != request_id:
            return False
    except ValueError:
        return False
    account = account_identity()
    with audit.connect() as db:
        rows = db.execute("""SELECT a.account_sha256, a.charge_kind, e.state, a.points, b.settled
            FROM attempts a JOIN runs r ON r.run_id=a.run_id
            LEFT JOIN review_refunds b ON b.run_id=a.run_id AND b.account_sha256=a.account_sha256
            LEFT JOIN events e ON e.sequence=a.end_event AND e.run_id=a.run_id AND e.task_id=a.task_id
                AND e.action='gateway.evidence_summary' AND r.state<>'running' AND r.end_ns IS NOT NULL
            WHERE a.request_id=?""", (request_id,)).fetchall()
    # 未设预算时没有预留单价。仅同账号的统一结算和该请求的退款终态同时成立才可重试。
    return bool(rows) and all(
        owner == account and kind == "evidence_summary" and
        (state == "not_sent" or (state == "refund_pending" and settled == 0 and type(points) is int and points > 0)
         or (state == "refunded" and
         ((type(points) is int and points > 0) or (points is None and settled == 1))))
        for owner, kind, state, points, settled in rows)


def batch_refunded(audit, run_id, batch_id):
    """仅放行本账号已结束批次的全部退款。没有付款记录或存在成功、未知请求时继续阻断。"""
    if not is_id(run_id) or not is_digest(batch_id):
        return False
    account = account_identity()
    with audit.connect() as db:
        rows = db.execute("""SELECT a.account_sha256, e.state
            FROM attempts a JOIN runs r ON r.run_id=a.run_id
            JOIN events b ON b.sequence=a.start_event AND b.run_id=a.run_id AND b.task_id=a.task_id
            LEFT JOIN events e ON e.sequence=a.end_event AND e.run_id=a.run_id AND e.task_id=a.task_id
                AND e.action=b.action AND e.dependencies=b.dependencies
            WHERE a.run_id=? AND r.state<>'running' AND r.end_ns IS NOT NULL
                AND a.request_id IS NOT NULL AND b.dependencies=?
                AND EXISTS (SELECT 1 FROM events d WHERE d.run_id=a.run_id AND d.task_id=?
                    AND d.action='D7' AND d.state='started')""",
            (run_id, json.dumps([batch_id]), batch_id)).fetchall()
    return (any(state in {"refunded", "refund_pending"} for _, state in rows)
            and all(owner == account and state in {"refunded", "refund_pending", "not_sent"} for owner, state in rows))


def effective_budget(db):
    # 案卷首次授权仍用于作业身份校验。追加授权与原预算在同一账本中读取。
    return db.execute("""SELECT COALESCE((SELECT MAX(new_cap) FROM budget_extensions
                           WHERE account_sha256=budget.account_sha256),cap),account_sha256
                           FROM budget WHERE singleton=1""").fetchone()


def totals(db):
    cap = effective_budget(db)
    result = {"maxPoints": cap[0] if cap else None, "committedPoints": 0, "reservedPoints": 0,
              "unknownRequests": [], "unknownAttempts": [], "unpricedRequests": 0, "pendingRefunds": 0}
    for request, points, state, run_id in db.execute("""SELECT a.request_id,a.points,e.state,a.run_id FROM attempts a
            LEFT JOIN events e ON e.sequence=a.end_event WHERE a.request_id IS NOT NULL ORDER BY a.start_event"""):
        if state in ("not_sent", "refunded"):
            continue
        if state == "refund_pending":
            result["pendingRefunds"] += 1
        if state in ("unknown", None):
            result["unknownRequests"].append(request)
            result["unknownAttempts"].append({"requestId": request, "runId": run_id})
        if points is None:
            result["unpricedRequests"] += 1
        else:
            result["committedPoints" if state == "completed" else "reservedPoints"] += points
    result["extensions"] = [
        {"id": key, "revision": revision, "previousCap": before, "newCap": after,
         "committedPoints": used, "reason": reason, "timeMs": at // 1_000_000}
        for key, revision, before, after, used, reason, at in db.execute(
            """SELECT extension_id,revision,previous_cap,new_cap,committed,reason,at_ns
               FROM budget_extensions ORDER BY new_cap""")]
    return result


def case_budget(db, original_cap, revision, request):
    """调用方持有案卷作业锁、工作区锁及 SQLite 写事务。"""
    account = account_identity()
    initial = db.execute("SELECT cap,account_sha256 FROM budget WHERE singleton=1").fetchone()
    if initial is None or initial != (original_cap, account):
        raise RequestError("当前账号或案卷初始预算与审计记录不一致。")
    status = totals(db)
    if request["op"] == "getCaseBudget":
        return status
    key, before, after = request.get("extensionId"), request.get("previousCap"), request.get("newCap")
    used, reason = request.get("committedPoints"), request.get("reason")
    if (not is_id(key) or any(type(value) is not int for value in (before, after, used))
            or not 0 <= before < after <= 2**31 or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 300):
        raise RequestError("请核对追加后的累计积分上限和原因。")
    change = (revision, account, before, after, used, reason.strip())
    previous = db.execute("""SELECT revision,account_sha256,previous_cap,new_cap,committed,reason
                             FROM budget_extensions WHERE extension_id=?""", (key,)).fetchone()
    if previous:
        if previous != change:
            raise RequestError("本次追加编号已用于其他授权。")
        return status
    if (status["reservedPoints"] or status["unknownRequests"] or status["unpricedRequests"]
            or db.execute("SELECT 1 FROM runs WHERE state='running' LIMIT 1").fetchone()):
        raise RequestError("请先完成当前任务和账务核对。")
    if before != status["maxPoints"] or used != status["committedPoints"]:
        raise RequestError("案卷积分记录已变化，请重新核对。")
    db.execute("INSERT INTO budget_extensions VALUES(?,?,?,?,?,?,?,?)", (key, *change, time_ns()))
    return totals(db)


def validate_budget(db, cap, account):
    if type(cap) is not int or not 0 <= cap <= 2**31 or not is_digest(account):
        raise RequestError("案卷积分上限无效。")
    prior = db.execute("SELECT cap,account_sha256 FROM budget WHERE singleton=1").fetchone()
    if prior:
        if prior != (cap, account):
            raise RequestError("案卷已有积分预算，不能在启动作业时更改。")
        return False
    if totals(db)["unpricedRequests"]:
        raise RequestError("案卷存在未核价的历史请求，请先核对账务。")
    return True


def configure(db, cap, account):
    if validate_budget(db, cap, account):
        db.execute("INSERT INTO budget VALUES(1,?,?)", (cap, account))


def _wait_for_settlement(audit, account):
    """并发批次让刚断开的同轮请求先查询终态，不占用写锁，不重发业务请求。"""
    with audit.connect() as db:
        for delay in (0.1, 0.25, 0.5, 1.0, 1.0):
            if not db.execute("""SELECT 1 FROM attempts a JOIN events e ON e.sequence=a.end_event
                WHERE a.run_id=? AND a.account_sha256=? AND a.request_id IS NOT NULL
                AND e.state='unknown' AND e.at_ns>? LIMIT 1""",
                              (audit.run_id, account, time_ns() - 3_000_000_000)).fetchone():
                break
            if audit.cancelled is not None and audit.cancelled.is_set():
                break
            sleep(delay)


def reserve(audit, kind, request_id, parent, *, grouped=False):
    if kind not in KINDS or str(UUID(request_id)) != request_id:
        raise BudgetError("INVALID_GATEWAY_ATTEMPT")
    account = account_identity()
    with audit.connect() as db:
        cap = effective_budget(db)
    if cap and cap[1] != account:
        raise BudgetError("CASE_BUDGET_ACCOUNT_MISMATCH")
    if cap and not cap[0]:
        raise BudgetError("CASE_BUDGET_EXCEEDED")
    if grouped:
        _wait_for_settlement(audit, account)
    if cap:
        # 中途撤权后，后续批次连询价也应停止。
        audit.check_dispatch()
    price = quote(kind) if cap else None
    with audit.connect() as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM runs WHERE run_id=? AND state='running'", (audit.run_id,)).fetchone():
            raise BudgetError("CASE_RUN_CLOSED")
        if cap != effective_budget(db):
            raise BudgetError("CASE_BUDGET_CHANGED")
        if db.execute("""SELECT 1 FROM attempts a LEFT JOIN events e ON e.sequence=a.end_event
                WHERE a.request_id IS NOT NULL AND ((a.end_event IS NULL AND a.run_id<>?)
                OR (a.request_id=? AND COALESCE(e.state,'started')<>'not_sent'))""",
                      (audit.run_id, request_id)).fetchone():
            raise BudgetError(UNCONFIRMED)
        # 断连只隔离所属批次。仅同账号、同轮、两个不同且有审计依据的正文批次可独立推进。
        # 原请求号、同一批次、跨轮及无法确定归属的请求仍受保护，未知扣费继续计入预算。
        uncertain = db.execute("""SELECT a.run_id,a.account_sha256,e.dependencies FROM attempts a
            JOIN events e ON e.sequence=a.end_event WHERE a.request_id IS NOT NULL AND e.state='unknown'""")
        for run_id, owner, dependencies in uncertain:
            parents = json.loads(dependencies)
            if not (grouped and parent and run_id == audit.run_id and owner == account
                    and isinstance(parents, list) and len(parents) == 1 and is_digest(parents[0])
                    and db.execute("""SELECT COUNT(DISTINCT task_id) FROM events
                        WHERE run_id=? AND action='D7' AND state='started' AND task_id IN (?,?)""",
                                   (run_id, parent, parents[0])).fetchone()[0] == 2):
                raise BudgetError(UNCONFIRMED)
        if cap:
            status = totals(db)
            if status["committedPoints"] + status["reservedPoints"] + price > cap[0]:
                raise BudgetError("CASE_BUDGET_EXCEEDED")
        parents = (parent,) if parent else ()
        task = digest([audit.run_id, kind, request_id, parents])
        audit._append(db, audit.run_id, task, "gateway." + kind, "started", parents,
                      payment=(request_id, kind, price, account))
        if grouped:
            db.execute("INSERT OR IGNORE INTO review_refunds(run_id,account_sha256) VALUES(?,?)",
                       (audit.run_id, account))
            if not db.execute("SELECT 1 FROM review_refunds WHERE run_id=? AND account_sha256=? AND settled=0",
                              (audit.run_id, account)).fetchone():
                raise BudgetError("CASE_BUDGET_ACCOUNT_MISMATCH")
    return task, parents


@contextmanager
def paid_request(kind, request_id, *, before_send=None, settle_interrupted=False):
    """在真实发送边界登记请求；没有案卷作业的独立调用保持原有协议。"""
    from document_review.task_flow import current, gateway_parent

    flow = current()
    if flow is None or flow.audit is None:
        if before_send is not None:
            before_send()
        yield
        return
    audit = flow.audit
    review_id = None
    if settle_interrupted and kind in KINDS:
        try:
            review_id = str(UUID(audit.run_id))
        except ValueError:
            pass
    task, parents = reserve(audit, kind, request_id, gateway_parent(), grouped=bool(review_id))
    state = "not_sent"
    interrupted = None
    try:
        audit.check_dispatch()
        # 预留成功后才允许落盘发送标记。标记写入失败时尚未进入传输层。
        if before_send is not None:
            before_send()
        state = "unknown"
        yield review_id
        state = "completed"
    except BaseException as error:
        if (getattr(error, "before_send", False) or isinstance(error, URLError)
                and isinstance(error.reason, ConnectionRefusedError)
                or getattr(error, "code", None) == "AI_CONCURRENCY_LIMIT" and getattr(error, "status", None) == 429):
            state = "not_sent"
        code = getattr(error, "code", "")
        if settle_interrupted and state == "unknown" and (isinstance(error, (HTTPError, OSError)) or
                isinstance(code, str) and (code.startswith("HTTP_") or code in {
                "NETWORK_ERROR", "TIMEOUT", "MODEL_OUTPUT_INCOMPLETE", "MCP_TIMEOUT", "MCP_UNAVAILABLE",
                "MCP_INCOMPLETE_RESPONSE", "MCP_HTTP_ERROR"})):
            interrupted = error
        raise
    finally:
        with audit.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM attempts WHERE task_id=? AND end_event IS NULL", (task,)).fetchone():
                audit._append(db, audit.run_id, task, "gateway." + kind, state, parents)
        if interrupted is not None:
            # 先持久化未知状态，查询失败或未结算时保留原预留和阻断条件。
            for delay in ((0, 0.4, 1.2) if review_id else (0,)):
                try:
                    if delay:
                        sleep(delay)
                        audit.check_dispatch()
                    settlement = _settle(audit, request_id, interrupted_task=task, automatic=True, review_id=review_id)
                except RequestError as issue:
                    if isinstance(issue.__cause__, HTTPError) and issue.__cause__.code in (401, 403):
                        break
                    if audit.cancelled is not None and audit.cancelled.is_set():
                        break
                    continue
                except (OSError, ValueError, sqlite3.Error):
                    break
                interrupted.charge_state = settlement["state"]
                interrupted.retryable = (interrupted.charge_state == "refunded" and kind == "evidence_summary"
                                         and code in {"NETWORK_ERROR", "TIMEOUT", "MODEL_OUTPUT_INCOMPLETE"})
                break
