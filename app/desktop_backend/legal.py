import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import uuid4

from .account import NoRedirect, server_origin
from .files import RequestError, encode
from .legal_sources import backup_query, provider, search_sources, source_detail, source_query, statute_citations, value


class GatewayError(RequestError):
    def __init__(self, message, *, unknown=False):
        super().__init__(message)
        self.unknown = unknown


def parse_rpc(raw, media, request_id):
    if media.startswith("text/event-stream"):
        frames = [b"\n".join(line[5:].strip() for line in event.splitlines() if line.startswith(b"data:"))
                  for event in raw.replace(b"\r\n", b"\n").split(b"\n\n")]
    else:
        frames = [raw]
    for frame in frames:
        try:
            reply = json.loads(frame)
        except ValueError:
            continue
        if isinstance(reply, dict) and reply.get("id") == request_id:
            if reply.get("error") is not None or "result" not in reply:
                raise RequestError("MCP 返回工具错误。")
            return reply["result"]
    raise RequestError("MCP 回执格式或请求编号无效。")


def tool_body(result, tool):
    if not isinstance(result, dict) or result.get("isError"):
        raise RequestError("MCP 工具调用失败或供应商暂无访问权限。")
    body = result.get("structuredContent")
    if body is None:
        for content in result.get("content") or []:
            try:
                body = json.loads(value(content,"text"))
            except ValueError:
                continue
            if isinstance(body, dict):
                break
    if (not isinstance(body, dict) or body.get("success") is False
            or provider(tool) != "pkulaw" and body.get("success") is not True):
        raise RequestError("供应商未返回有效法源结果。")
    return body


def valid_chunks(chunks):
    if not isinstance(chunks, list) or not 1 <= len(chunks) <= 400:
        return False
    previous = 0
    for index, chunk in enumerate(chunks, 1):
        if (chunk.get("id") != index or chunk.get("start") != previous + 1 or type(chunk.get("end")) is not int
                or not chunk["start"] <= chunk["end"] <= 3000 or not value(chunk,"text")):
            return False
        previous = chunk["end"]
    return True


class Legal:
    def __init__(self):
        try:
            self.origin = server_origin(os.environ.get("LAWVERIFY_CLOUD_URL", ""))
        except RequestError:
            self.origin = None
        self.token = os.environ.get("LAWVERIFY_CLOUD_TOKEN", "").strip()
        try:
            budget = int(os.environ.get("LAWVERIFY_MCP_CALL_BUDGET", "24"))
        except ValueError:
            budget = 24
        self.budget = budget if 1 <= budget <= 200 else 24
        self.primary = os.environ.get("LAWVERIFY_MCP_PRIMARY")
        self.jobs = {}
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.sessions = {}
        self.last_request = ""

    def rpc(self, tool, lane, method, parameters=None):
        request_id = self.last_request = str(uuid4())
        request = {"jsonrpc": "2.0", "method": method}
        notification = method.startswith("notifications/")
        if not notification:
            request["id"] = request_id
        if tool == "search_law_articles":
            parameters = {**(parameters or {}), "_meta": {"lawverify/source": "statute"}}
        if parameters is not None:
            request["params"] = parameters
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream", "X-Ai-Request-Id": request_id}
        session = self.sessions.get(lane)
        if session and method != "initialize":
            headers["Mcp-Session-Id"] = session
        address = f"{self.origin}/api/ai/mcp/{provider(tool)}"
        try:
            with build_opener(NoRedirect()).open(Request(address, encode(request), headers, method="POST"), timeout=18) as response:
                session_id = response.headers.get("Mcp-Session-Id")
                if session_id:
                    self.sessions[lane] = session_id
                if notification:
                    return None
                data = response.read(3 * 1024**2 + 1)
                if len(data) > 3 * 1024**2:
                    raise GatewayError(f"法源响应超过大小限制，编号 {request_id}。", unknown=True)
                return parse_rpc(data, response.headers.get("Content-Type", ""), request_id)
        except HTTPError as error:
            self.sessions.pop(lane, None)
            with error:
                try:
                    code = json.loads(error.read(8192)).get("error", {}).get("code")
                except (ValueError, AttributeError):
                    code = None
            message = f"云端法源请求返回 HTTP {error.code}，编号 {request_id}。"
            if code in ("AI_UPSTREAM_FAILED", "MCP_NOT_CONFIGURED", "AI_CONFIG_INVALID", "MCP_TOOL_FORBIDDEN"):
                raise RequestError(message) from None
            raise GatewayError(message) from None
        except (URLError, OSError):
            self.sessions.pop(lane, None)
            raise GatewayError(f"云端法源请求状态未知，可按请求编号 {request_id} 查询。", unknown=True) from None
        except RequestError as error:
            if isinstance(error, GatewayError):
                self.sessions.pop(lane, None)
                raise
            raise RequestError(f"{error} 请求编号 {request_id}。") from None

    def call(self, query, job):
        tool, fields = query
        lane = provider(tool) + (":statute" if tool == "search_law_articles" else "")
        if job["cancelled"].is_set():
            raise RequestError("法源任务已取消。")
        if lane not in self.sessions:
            try:
                self.rpc(tool, lane, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                                    "clientInfo": {"name": "LawVerify", "version": "1"}})
                if job["cancelled"].is_set():
                    raise RequestError("法源任务已取消。")
                self.rpc(tool, lane, "notifications/initialized")
                self.sessions.setdefault(lane, "")
            except RequestError:
                self.sessions.pop(lane, None)
                raise
        if job["cancelled"].is_set():
            raise RequestError("法源任务已取消。")
        return tool_body(self.rpc(tool, lane, "tools/call", {"name": tool, "arguments": fields}), tool)

    def search(self, query, kind, job):
        tool, fields = query
        self.last_request = ""
        try:
            sources = search_sources(self.call(query, job), query, kind)
            return {"tool": tool, "query": fields, "requestId": self.last_request,
                    "sources": sources, "state": "ready" if sources else "empty"}, None
        except RequestError as error:
            return {"tool": tool, "query": fields, "requestId": self.last_request,
                    "state": "failed", "message": str(error)}, error

    def run(self, job, request):
        try:
            source = request.get("source")
            if source:
                if source["id"].startswith("pkulaw:"):
                    job["detail"] = source
                    return
                case = source["kind"] == "case"
                query = ("yuandian_get_case_detail", {"case_id": source["id"]}) if case else (
                    "yuandian_get_legal_article_detail", {"article_id": source["id"]})
                job["detail"] = source_detail(self.call(query, job), source)
                return
            reused = {}
            for key in request.get("completedArticles", []):
                for citation in statute_citations(key):
                    reused.setdefault(citation["key"], key)
            completed = request.get("completed", {})
            cache, tried, stopped, failure = {}, 0, "", ""
            limited = False

            def lookup(chunk, kind, query, article=None):
                nonlocal tried, stopped, failure, limited
                tool, fields = query
                key = article["key"] if article else (tool, encode(fields))
                if key not in cache:
                    if not tool:
                        result = {"state": "skipped", "message": "缺少可用于检索的引用或争点。"}
                    elif stopped:
                        result = {"state": "paused", "message": stopped}
                    elif tried >= self.budget:
                        limited = True
                        result = {"state": "paused", "message": "已达本轮法源检索调用上限。"}
                    else:
                        tried += 1
                        primary, backup = query, backup_query(query, kind)
                        if self.primary == "pkulaw":
                            primary, backup = backup, primary
                        result, error = self.search(primary, kind, job)
                        if ((error or article and result["state"] == "empty") and not isinstance(error, GatewayError)
                                and not job["cancelled"].is_set()):
                            if tried < self.budget:
                                tried += 1
                                first = result
                                result, error = self.search(backup, kind, job)
                                if error:
                                    result["message"] = (f"{provider(primary[0])}（请求 {first['requestId']}）"
                                                         f"{first.get('message', '未命中对应法条。')}；{provider(backup[0])}：{error}")
                            elif error:
                                limited = True
                                result["state"] = "paused"
                        result["checkedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                        if error:
                            failure = failure or result["message"]
                            if isinstance(error, GatewayError):
                                stopped = result["message"]
                                if error.unknown:
                                    result["state"] = "unknown"
                    cache[key] = result
                row = {**cache[key], "chunkId": chunk, "kind": kind}
                if article:
                    row["articleKey"] = article["key"]
                job["updates"].append(row)

            for chunk in request["chunks"]:
                if job["cancelled"].is_set() or monotonic() > job["deadline"]:
                    return
                chunk_id, text = chunk["id"], chunk["text"]
                skip = completed.get(str(chunk_id), {})
                articles = statute_citations(text)
                if articles:
                    for article in articles:
                        if article["key"] in reused:
                            article["reuseKey"] = reused[article["key"]]
                    job["updates"].append({"chunkId": chunk_id, "kind": "statute", "state": "running", "articles": articles})
                    for article in articles:
                        if job["cancelled"].is_set() or monotonic() > job["deadline"]:
                            return
                        if "reuseKey" not in article:
                            lookup(chunk_id, "statute", ("yuandian_search_legal_articles", {"regulation_name": article["regulation"],
                                   "keyword": article["article"], "top_k": 3}), article)
                elif not skip.get("statute"):
                    lookup(chunk_id, "statute", source_query(text,"statute"))
                if not skip.get("case") and not job["cancelled"].is_set():
                    lookup(chunk_id, "case", source_query(text,"case"))
            job["message"] = "已达本轮法源检索调用上限。可继续检索剩余法源。" if limited else failure
        except RequestError as error:
            job["message"] = str(error)
        except (KeyError, TypeError, ValueError, OSError):
            job["message"] = "法源请求或供应商回执无效。"

    def handle(self, op, request):
        if op in ("startLegalSearch", "startLegalDetail"):
            source = request.get("source")
            if op == "startLegalSearch" and (not valid_chunks(request.get("chunks")) or source is not None):
                raise RequestError("文书分片无效。")
            if (op == "startLegalDetail" and (request.get("chunks") or not isinstance(source, dict) or not 0 < len(value(source,"id")) <= 200
                                               or source.get("kind") not in ("statute", "case"))):
                raise RequestError("法源引用无效。")
            if not self.origin or not self.token:
                return {"state": "disabled", "message": "在线法源会话未配置。"}
            if len(self.jobs) >= 16:
                raise RequestError("法源任务过多，请稍后再试。")
            job_id, job = uuid4().hex, {"updates": [], "cancelled": Event(), "deadline": monotonic() + 720}
            job["future"] = self.pool.submit(self.run, job, request)
            self.jobs[job_id] = job
            return {"jobId": job_id, "state": "running"}
        job_id = request.get("jobId")
        job = self.jobs.get(job_id)
        if not job:
            raise RequestError("法源任务已结束或本机服务已重启，请重新核验。")
        if op == "cancelLegalJob":
            job["cancelled"].set()
            job["future"].cancel()
            del self.jobs[job_id]
            return True
        done, updates = job["future"].done(), job["updates"]
        offset = request.get("after", 0)
        if type(offset) is not int or not 0 <= offset <= len(updates):
            raise RequestError("法源任务进度无效。")
        end = min(offset + 32, len(updates))
        more = end < len(updates)
        return {"updates": updates[offset:end], "after": end, "more": more, "done": done and not more,
                "detail": job.get("detail"), "message": job.get("message", "")}

    def close(self):
        for job in self.jobs.values():
            job["cancelled"].set()
        self.pool.shutdown(wait=False, cancel_futures=True)
