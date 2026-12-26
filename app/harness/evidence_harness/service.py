import asyncio
import json
import socket
import sys
from contextlib import suppress
from hmac import compare_digest
from threading import BoundedSemaphore

from .adapters.qwen import Qwen
from .adapters.retrieval import IndexBinding, LocalSearch
from evidence_harness.runtime.config import Settings, env_name, read_config, read_env_key
from evidence_harness.core.contracts import HarnessError, get_text, read_json, require
from evidence_harness.legal.legal_mcp import LegalMCP
from evidence_harness.api.progress import MEDIA_TYPE, MODEL_OUTPUT_HEADER, ProgressStream, wants_stream
from evidence_harness.verification.review_services import ReviewServices
from evidence_harness.core.service_contracts import bounded_int, fields, load_authority
from evidence_harness.runtime.skill_runtime import preload_skills, preload_foundations
from evidence_harness.verification.batch import verify_batch
from evidence_harness.verification.unified import verify_document
from .verify import Verification


HOST = "127.0.0.1"
DEFAULT_PORT = 8766
MAX_BODY = 1_048_576
READ_TIMEOUT = 5
VERIFY_PATH = "/v2/verify"


def unique_keys(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate field")
        result[name] = value
    return result


def reject_constant(value):
    raise ValueError("invalid JSON constant")


def request_length(headers):
    require(not headers.getlist("transfer-encoding"), "UNSUPPORTED_TRANSFER_ENCODING")
    values = headers.getlist("content-length")
    require(bool(values), "CONTENT_LENGTH_REQUIRED")
    require(len(values) == 1 and values[0].isascii() and values[0].isdecimal(), "INVALID_CONTENT_LENGTH")
    length = values[0].lstrip("0") or "0"
    require(len(length) <= 7 and int(length) <= MAX_BODY, "REQUEST_TOO_LARGE")
    content_types = headers.getlist("content-type")
    require(len(content_types) == 1 and content_types[0].split(";", 1)[0].strip().lower() == "application/json",
            "JSON_REQUIRED")
    return int(length)


async def read_body(request, length):
    body = bytearray()
    more = True
    while more:
        try:
            message = await asyncio.wait_for(request.receive(), timeout=READ_TIMEOUT)
        except TimeoutError:
            raise HarnessError("REQUEST_TIMEOUT") from None
        require(message["type"] == "http.request", "INCOMPLETE_REQUEST_BODY")
        chunk = message.get("body", b"")
        require(len(body) + len(chunk) <= MAX_BODY, "REQUEST_TOO_LARGE")
        require(len(body) + len(chunk) <= length, "INVALID_CONTENT_LENGTH")
        body.extend(chunk)
        more = message.get("more_body", False)
    require(len(body) == length, "INCOMPLETE_REQUEST_BODY")
    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise HarnessError("INVALID_JSON") from None


def create_app(verifier, authority, token, max_concurrent_requests=4, *,
               review_profile=None, legal_sources=None, case_legal_results=None, skill_observer=None,
               request_scope=None, desktop=False):
    try:
        from starlette.concurrency import run_in_threadpool
        from starlette.requests import Request
        from starlette.responses import Response, StreamingResponse
        if desktop:
            from starlette.applications import Starlette
        else:
            from fastapi import FastAPI
    except ModuleNotFoundError as exc:
        raise HarnessError("SERVICE_DEPENDENCIES_REQUIRED") from exc

    require(len(token) >= 24, "INVALID_SERVICE_TOKEN")
    preload_skills()
    preload_foundations()
    review = ReviewServices(authority, verifier.settings.catalog, review_profile, legal_sources, case_legal_results)
    authorization = "Bearer " + token
    verifications = BoundedSemaphore(max_concurrent_requests)
    if desktop:
        app = Starlette()
        app.router.redirect_slashes = False
    else:
        from evidence_harness.api.swagger import DOCS_DESCRIPTION, load_examples, operation_docs, register_swagger
        app = FastAPI(title="律师文书核验 Harness API", description=DOCS_DESCRIPTION, version="2.0",
                      docs_url=None, redoc_url=None, redirect_slashes=False)

    class EarlyReply(Response):
        async def __call__(self, scope, receive, send):
            await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
            await send({"type": "http.response.body", "body": self.body, "more_body": True})
            # 先发完整错误正文，再限时排空连接以避免 Windows 重置已发送的响应。
            with suppress(TimeoutError):
                async with asyncio.timeout(0.25):
                    received = 0
                    while received < MAX_BODY:
                        message = await receive()
                        if message["type"] != "http.request" or not message.get("more_body", False):
                            break
                        received += len(message.get("body", b""))
            await send({"type": "http.response.body", "body": b""})

    def reply(status, payload, extra=None, *, drain=False):
        try:
            data = (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        except ValueError:
            status, data = 500, b'{"error":"INVALID_RESPONSE"}\n'
        response = EarlyReply if drain else Response
        return response(data, status, {"Cache-Control": "no-store", "Connection": "close", **(extra or {})},
                        media_type="application/json; charset=utf-8")

    def path_from_request(request):
        expected = request.scope["path"]
        raw = request.scope.get("raw_path", expected.encode("utf-8"))
        if request.scope["query_string"] or raw != expected.encode("utf-8"):
            return ""
        return expected

    def report_error(error, *, drain=False):
        code = error.code
        status = {
            "SNAPSHOT_MISMATCH": 409, "REQUEST_TIMEOUT": 408,
            "CONTENT_LENGTH_REQUIRED": 411, "REQUEST_TOO_LARGE": 413, "JSON_REQUIRED": 415,
        }.get(code, 400)
        return reply(status, {"error": code}, drain=drain)

    def verify_sync(data, progress):
        try:
            verify = verify_batch if isinstance(data, dict) and "items" in data else verify_document
            from .runtime.skill_runtime import observe_skills
            observer = skill_observer(data) if skill_observer else None
            from contextlib import nullcontext
            with request_scope(data) if request_scope else nullcontext():
                result = observe_skills(observer, verify, verifier, authority, review, data, progress=progress)
            return reply(200, result, {"Vary": "Accept"})
        except HarnessError as error:
            return report_error(error)
        except Exception:
            print("VERIFY_SERVICE_REQUEST_FAILED", file=sys.stderr)
            return reply(500, {"error": "INVALID_RESPONSE"})

    async def missing_route(request: Request, _error):
        path = path_from_request(request)
        if path in {VERIFY_PATH, "/healthz"}:
            allowed = "GET" if path == "/healthz" else "POST"
            return reply(405, {"error": "METHOD_NOT_ALLOWED"}, {"Allow": allowed})
        return reply(404, {"error": "NOT_FOUND"}, drain=request.method == "POST" and not request.headers.get("expect"))

    async def health(request: Request):
        if path_from_request(request) != "/healthz":
            return reply(404, {"error": "NOT_FOUND"})
        if request.method != "GET":
            return await missing_route(request, None)
        return reply(200, {"status": "ok"})

    async def verify(request: Request):
        if path_from_request(request) != VERIFY_PATH:
            return reply(404, {"error": "NOT_FOUND"})
        auth = request.headers.getlist("authorization")
        if len(auth) != 1 or not auth[0].isascii() or not compare_digest(auth[0], authorization):
            return reply(401, {"error": "UNAUTHORIZED"}, {"WWW-Authenticate": "Bearer"},
                         drain=not request.headers.get("expect"))
        try:
            length = request_length(request.headers)
        except HarnessError as error:
            return report_error(error, drain=not request.headers.get("expect"))
        try:
            data = await read_body(request, length)
            if not verifications.acquire(blocking=False):
                return reply(503, {"error": "SERVER_BUSY"})
            progress = None
            if wants_stream(request.headers.getlist("accept")):
                progress = ProgressStream(include_model_output=request.headers.get(MODEL_OUTPUT_HEADER) == "1")
            # 客户端离开后，线程仍计入核验上限，直到同步调用结束。
            task = asyncio.create_task(run_in_threadpool(verify_sync, data, progress))
            task.add_done_callback(lambda _: verifications.release())
            if progress is not None:
                task.add_done_callback(progress.finish)
                if await asyncio.shield(progress.ready):
                    return StreamingResponse(progress.frames(task), media_type=MEDIA_TYPE, headers={
                        "Cache-Control": "no-store", "Connection": "close", "Vary": f"Accept, {MODEL_OUTPUT_HEADER}",
                        "X-Accel-Buffering": "no",
                    })
            return await asyncio.shield(task)
        except HarnessError as error:
            return report_error(error)

    app.add_exception_handler(404, missing_route)
    app.add_exception_handler(405, missing_route)
    if desktop:
        # 桌面子进程仅服务本轮核验，共用同一请求处理、鉴权、并发和进度协议。
        app.add_route("/healthz", health, methods=["GET"])
        app.add_route(VERIFY_PATH, verify, methods=["POST"])
        return app
    examples = load_examples()
    app.add_api_route("/healthz", health, methods=["GET"], **operation_docs(examples["/healthz"]))
    app.add_api_route(VERIFY_PATH, verify, methods=["POST"], **operation_docs(examples[VERIFY_PATH]))
    register_swagger(app)
    return app


def create_server(app, max_concurrent_requests=4):
    try:
        import uvicorn
        from uvicorn.protocols.http.h11_impl import H11Protocol
    except ModuleNotFoundError as exc:
        raise HarnessError("SERVICE_DEPENDENCIES_REQUIRED") from exc

    class HarnessHTTP(H11Protocol):
        header_timeout = None

        def connection_made(self, transport):
            if len(self.connections) >= max_concurrent_requests + 8:
                transport.close()
                return
            super().connection_made(transport)
            self.header_timeout = self.loop.call_later(READ_TIMEOUT, transport.close)

        def data_received(self, data):
            if self.transport is None:
                return
            super().data_received(data)
            if self.header_timeout is not None:
                self.header_timeout.cancel()
                self.header_timeout = None
                if self.scope is None and not self.transport.is_closing():
                    self.header_timeout = self.loop.call_later(READ_TIMEOUT, self.transport.close)

        def connection_lost(self, exc):
            if self.header_timeout is not None:
                self.header_timeout.cancel()
            if self.transport is not None:
                super().connection_lost(exc)

        def send_400_response(self, msg):
            # ASGI 接收请求之前被解析器拒绝的报文仍返回统一的 JSON 错误。
            reason = str(sys.exception())
            code = {
                "bad Content-Length": "INVALID_CONTENT_LENGTH",
                "conflicting Content-Length headers": "INVALID_CONTENT_LENGTH",
                "multiple Transfer-Encoding headers": "UNSUPPORTED_TRANSFER_ENCODING",
                "Only Transfer-Encoding: chunked is supported": "UNSUPPORTED_TRANSFER_ENCODING",
            }.get(reason, "BAD_HTTP_REQUEST")
            body = (json.dumps({"error": code}, separators=(",", ":")) + "\n").encode("ascii")
            self.transport.write(
                b"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json; charset=utf-8\r\n"
                b"Cache-Control: no-store\r\nConnection: close\r\nContent-Length: "
                + str(len(body)).encode("ascii") + b"\r\n\r\n" + body
            )
            self.transport.close()

    return uvicorn.Server(uvicorn.Config(
        app, host=HOST, http=HarnessHTTP, ws="none", loop="asyncio", workers=1,
        proxy_headers=False, access_log=False, server_header=False,
        log_level="warning", timeout_keep_alive=READ_TIMEOUT,
    ))


def serve(config_path):
    data, directory = read_config(config_path)
    settings = Settings._from_config(data, directory)
    code = "INVALID_SERVICE_CONFIG"
    options = fields(data.get("service"), code, ("snapshot",),
                     ("port", "api_key_env", "max_concurrent_requests", "review_profile", "index_generation"))
    port = bounded_int(options.get("port", DEFAULT_PORT), code, 1, 65_535)
    max_concurrent_requests = bounded_int(options.get("max_concurrent_requests", 4), code, 1, 32)
    key_env = env_name(options.get("api_key_env", "HARNESS_SERVICE_TOKEN"))
    require(key_env not in {settings.model.key_env, settings.retrieval.key_env}, "SERVICE_TOKEN_MUST_BE_SEPARATE")
    token = read_env_key(key_env)
    if settings.allow_model_transfer:
        settings.model.key()
    authority = load_authority(directory / get_text(options["snapshot"], code, 1024), settings.catalog)
    profile = (read_json(directory / get_text(options["review_profile"], code, 1024), "INVALID_REVIEW_PROFILE")
               if "review_profile" in options else None)
    generation = get_text(options["index_generation"], code, 160) if "index_generation" in options else None
    binding = IndexBinding(authority.snapshot.case_id, authority.snapshot.snapshot_id, generation)
    verifier = Verification(settings, Qwen(settings), LocalSearch(settings, binding=binding))
    app = create_app(verifier, authority, token, max_concurrent_requests, review_profile=profile,
                     legal_sources=LegalMCP(data.get("legal_mcp")))
    server = create_server(app, max_concurrent_requests)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            listener.bind((HOST, port))
            listener.listen()
        except OSError:
            raise HarnessError("SERVICE_BIND_FAILED") from None
        print(f"Evidence Harness listening on http://{HOST}:{port}", file=sys.stderr, flush=True)
        try:
            server.run(sockets=[listener])
        except KeyboardInterrupt:
            pass
    return 0
