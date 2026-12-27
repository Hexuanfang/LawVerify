"""案卷预算按网关请求预留，跨作业和子进程使用同一 SQLite 写事务。"""
from contextlib import closing, contextmanager
import json
import sqlite3
from time import time_ns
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


def _charge(request_id, kind):
    """只读取已结算流水。超时、缺失记录和不匹配回执均保持原预留。"""
    origin = gateway_origin()
    headers = {"Authorization": "Bearer " + gateway_token()}
    path = "/api/ai/requests/" + request_id + "/charge"
    request = Request(origin + path, headers=headers)
    try:
        try:
            with build_opener(NoRedirect()).open(request, timeout=10) as response:
                data = json.loads(response.read(65537))
        except HTTPError as error:
            if error.code != 404:
                raise
            with error:
                body = json.loads(error.read(8193))
            if (body.get("success") is False and
                    body.get("error") == {"message": "Route not found: GET " + path}):
                return _legacy_refund(origin, headers, request_id, kind)
            raise
        points = data["points"]
        if (data["requestId"] != request_id or data["actionType"] != kind
                or data["status"] not in ("succeeded", "refunded")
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
            WHERE a.run_id=? AND a.request_id=? AND a.account_sha256=? AND r.state<>'running'
              AND e.run_id=a.run_id AND e.task_id=a.task_id""", (audit.run_id, request_id, account)).fetchall()
        if len(rows) != 1 or rows[0][4] not in ("unknown", "completed", "refunded"):
            raise RequestError("当前账号或核验任务与待对账请求不符。")
        return rows[0]

    with audit.connect() as db:
        original = lookup(db)
    if original[4] != "unknown":
        return {"requestId": request_id, "state": original[4]}
    state, points = _charge(request_id, original[2])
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
        rows = db.execute("""SELECT a.account_sha256, a.charge_kind, e.state, a.points
            FROM attempts a JOIN runs r ON r.run_id=a.run_id
            LEFT JOIN events e ON e.sequence=a.end_event AND e.run_id=a.run_id AND e.task_id=a.task_id
                AND e.action='gateway.evidence_summary' AND r.state<>'running' AND r.end_ns IS NOT NULL
            WHERE a.request_id=?""", (request_id,)).fetchall()
    return bool(rows) and all(
        owner == account and kind == "evidence_summary" and
        (state == "not_sent" or (state == "refunded" and type(points) is int and points > 0))
        for owner, kind, state, points in rows)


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
    return (any(state == "refunded" for _, state in rows)
            and all(owner == account and state in {"refunded", "not_sent"} for owner, state in rows))


def effective_budget(db):
    # 案卷首次授权仍用于作业身份校验。追加授权与原预算在同一账本中读取。
    return db.execute("""SELECT COALESCE((SELECT MAX(new_cap) FROM budget_extensions
                           WHERE account_sha256=budget.account_sha256),cap),account_sha256
                           FROM budget WHERE singleton=1""").fetchone()


def totals(db):
    cap = effective_budget(db)
    result = {"maxPoints": cap[0] if cap else None, "committedPoints": 0, "reservedPoints": 0,
              "unknownRequests": [], "unknownAttempts": [], "unpricedRequests": 0}
    for request, points, state, run_id in db.execute("""SELECT a.request_id,a.points,e.state,a.run_id FROM attempts a
            LEFT JOIN events e ON e.sequence=a.end_event WHERE a.request_id IS NOT NULL ORDER BY a.start_event"""):
        if state in ("not_sent", "refunded"):
            continue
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


def reserve(audit, kind, request_id, parent):
    if kind not in KINDS or str(UUID(request_id)) != request_id:
        raise BudgetError("INVALID_GATEWAY_ATTEMPT")
    account = account_identity()
    with audit.connect() as db:
        cap = effective_budget(db)
    if cap and cap[1] != account:
        raise BudgetError("CASE_BUDGET_ACCOUNT_MISMATCH")
    if cap and not cap[0]:
        raise BudgetError("CASE_BUDGET_EXCEEDED")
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
                WHERE a.request_id IS NOT NULL AND (e.state='unknown' OR
                (a.end_event IS NULL AND a.run_id<>?) OR (a.request_id=? AND COALESCE(e.state,'started')<>'not_sent'))""",
                      (audit.run_id, request_id)).fetchone():
            raise BudgetError(UNCONFIRMED)
        if cap:
            status = totals(db)
            if status["committedPoints"] + status["reservedPoints"] + price > cap[0]:
                raise BudgetError("CASE_BUDGET_EXCEEDED")
        parents = (parent,) if parent else ()
        task = digest([audit.run_id, kind, request_id, parents])
        audit._append(db, audit.run_id, task, "gateway." + kind, "started", parents,
                      payment=(request_id, kind, price, account))
    return task, parents


@contextmanager
def paid_request(kind, request_id, *, before_send=None):
    """在真实发送边界登记请求；没有案卷作业的独立调用保持原有协议。"""
    from document_review.task_flow import current, gateway_parent

    flow = current()
    if flow is None or flow.audit is None:
        if before_send is not None:
            before_send()
        yield
        return
    audit = flow.audit
    task, parents = reserve(audit, kind, request_id, gateway_parent())
    state = "not_sent"
    try:
        audit.check_dispatch()
        # 预留成功后才允许落盘发送标记。标记写入失败时尚未进入传输层。
        if before_send is not None:
            before_send()
        state = "unknown"
        yield
        state = "completed"
    except BaseException as error:
        if (getattr(error, "before_send", False) or isinstance(error, URLError)
                and isinstance(error.reason, ConnectionRefusedError)
                or getattr(error, "code", None) == "AI_CONCURRENCY_LIMIT" and getattr(error, "status", None) == 429):
            state = "not_sent"
        raise
    finally:
        with audit.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM attempts WHERE task_id=? AND end_event IS NULL", (task,)).fetchone():
                audit._append(db, audit.run_id, task, "gateway." + kind, state, parents)
