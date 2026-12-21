import json
from pathlib import Path

from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from evidence_harness.api.progress import MEDIA_TYPE


HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "swagger_assets"
AUTH_SCHEME = "HarnessBearer"
DOCS_DESCRIPTION = (
    "通过一次 `POST /v2/verify` 提交轨道、阶段、文书片段和首轮证据，接收证据及法条、案例的核对结果。"
    "选择单片段示例，或用 `items` 在同一案卷中一次核验最多 4 个片段。"
    "示例使用合成案卷。调试时点击 **Authorize**，填入当前服务的令牌本身。"
    "使用当前服务授权的案卷材料。"
)


def load_examples():
    with (HERE / "swagger_examples.json").open(encoding="utf-8") as stream:
        return json.load(stream)


def json_content(example, batch_example=None):
    media = {"schema": {"type": "object"}}
    if batch_example is None:
        media["example"] = example
    else:
        media["examples"] = {"single": {"summary": "单片段核验", "value": example},
                             "batch": {"summary": "同案卷批量核验", "value": batch_example}}
    return {"application/json": media}


def operation_docs(entry):
    success = json_content(entry["response"], entry.get("batch_response"))
    if "citation_policy_example" in entry:
        base = entry["response"]
        policy_example = base | {"legal_references": base["legal_references"] |
                                 {"citation_policy": entry["citation_policy_example"]}}
        success["application/json"]["examples"]["citation_policy"] = {
            "summary": "单片段核验含援引规则", "value": policy_example,
        }
    responses = {
        200: {"description": "请求已处理。业务结论以响应字段为准。",
              "content": success},
    }
    metadata = {"summary": entry["summary"], "responses": responses}
    if "request" not in entry:
        return metadata

    success[MEDIA_TYPE] = {
        "schema": {"type": "string"},
        "example": 'event: progress\ndata: {"seq": 1, "run_id": "sample", "elapsed_ms": 0, '
                   '"stage": "accepted", "state": "completed"}\n\n',
    }
    request = entry["request"]
    request_content = json_content(request, entry.get("batch_request"))
    if "direction_request" in entry:
        request_content["application/json"]["examples"]["structured_review"] = {
            "summary": "已评审检查项（需启用对应案卷规则）", "value": entry["direction_request"],
        }
        request_content["application/json"]["examples"]["anchored_review"] = {
            "summary": "含快照原文坐标的单片段核验",
            "value": entry["direction_request"] | {"fragment_anchor": {"start": 0,
                                                                       "end": len(entry["direction_request"]["fragment"])}},
        }
        success["application/json"]["examples"]["structured_review"] = {
            "summary": "已评审检查项及覆盖结果", "value": entry["direction_response"],
        }
    errors = {
        400: ("请求不符合接口约定。", "INVALID_JSON"),
        401: ("请通过 Authorize 提交服务 Bearer Token。", "UNAUTHORIZED"),
        413: ("请求体超过 1 MiB。", "REQUEST_TOO_LARGE"),
        415: ("请使用 application/json。", "JSON_REQUIRED"),
        503: ("服务的核验并发已满。", "SERVER_BUSY"),
    }
    if "snapshot" in request:
        errors[409] = ("请求提供的快照与当前实例不匹配。", "SNAPSHOT_MISMATCH")
    for status, (description, code) in errors.items():
        responses[status] = {"description": description, "content": json_content({"error": code})}
    return metadata | {
        "description": (entry.get("description", "") + "\n\n"
                        "默认返回 JSON。要逐条读取进度，请发送 Accept: text/event-stream。"
                        "需要同时接收已授权模型的内容增量时，附加 X-Harness-Model-Output: 1。"),
        "openapi_extra": {
            "security": [{AUTH_SCHEME: []}],
            "requestBody": {"required": True, "content": request_content},
        },
    }


def register_swagger(app):
    original_openapi = app.openapi

    def openapi():
        schema = original_openapi()
        schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
        schemes[AUTH_SCHEME] = {
            "type": "http", "scheme": "bearer", "description": "输入服务令牌本身，Swagger UI 会添加 Bearer 前缀。",
        }
        return schema

    app.openapi = openapi
    app.mount("/docs/assets", StaticFiles(directory=ASSETS), name="swagger-assets")

    @app.get("/docs", include_in_schema=False)
    async def swagger_page():
        return FileResponse(HERE / "swagger_page.html", headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
            ),
        })
