import argparse
import os
import sys
from pathlib import Path
from queue import Queue
from threading import Event, Thread

from .account import run_account
from .files import MAX_MESSAGE, RequestError, directory, encode, read_object
from .legal import Legal
from .materials import MaterialParser, process_material
from .model_assets import configure_model_root, prepare_models, require_models
from .platform_tls import configure_bundled_ca
from .release import latest_release_version
from .review import Reviews
from .workspace import Workspace


STORAGE_OPERATIONS = {"listWorkspaceCases", "loadWorkspaceCase", "saveDocumentProjection", "deleteWorkspaceCase",
                      "getCaseBudget", "extendCaseBudget",
                      "storeWorkspaceBlob", "stageWorkspaceBlob", "loadClaimApprovalDraft", "saveClaimApprovalDraft"}
REVIEW_OPERATIONS = {"reconcileEvidenceTaskCharge", "getEvidenceTaskAudit", "startEvidenceReview", "startEvidencePreparation", "getEvidencePreparation", "readEvidenceReview", "cancelEvidenceReview", "listEvidenceReviews",
                     "getEvidenceReview", "appendEvidenceReviewDecision", "getClaimDecompositionPage", "previewClaimEdit", "commitClaimEdit"}
LEGAL_OPERATIONS = {"startLegalSearch", "startLegalDetail", "readLegalJob", "cancelLegalJob"}


def write(value):
    raw = encode(value)
    if len(raw) >= MAX_MESSAGE:
        raw = encode({"error": "本机服务回执过大。"})
    sys.stdout.buffer.write(raw + b"\n")
    sys.stdout.buffer.flush()


def listen(stream, messages, cancelled):
    try:
        while line := stream.readline(MAX_MESSAGE + 1):
            if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
                return
            messages.put(line)
    finally:
        cancelled.set()
        messages.put(None)


def serve(staging, *, root=None, downloads=None):
    messages = Queue(maxsize=1)
    cancelled = Event()
    directory(staging)
    workspace = Workspace(root, staging) if root else None
    reviews = Reviews(workspace) if workspace else None
    legal = Legal(workspace) if workspace else None
    parser = MaterialParser() if not workspace else None
    Thread(target=listen, args=(sys.stdin.buffer, messages, cancelled), daemon=True).start()
    serial = 0
    try:
        while (line := messages.get()) is not None:
            serial += 1
            request_id = "" if workspace else f"task-{serial}"
            op = None
            try:
                request = read_object(line)
                op = request.get("op")
                if type(request.get("protocolVersion")) is not int or request["protocolVersion"] != 1:
                    raise RequestError("本机协议版本不兼容。")
                if not workspace:
                    if op != "render":
                        require_models()
                    result = process_material(staging, request, request_id, cancelled,
                                              lambda done, total, phase: write({"pageProgress": [done, total, phase]}), parser=parser)
                elif op == "publishCheckedWord":
                    if downloads is None:
                        raise RequestError("无法定位下载目录。")
                    result = reviews.history.publish_word(request, downloads)
                elif op in STORAGE_OPERATIONS:
                    result = workspace.handle(request)
                elif op in REVIEW_OPERATIONS:
                    if op in {"startEvidencePreparation", "startEvidenceReview"}:
                        require_models()
                    result = reviews.handle(request)
                elif op in LEGAL_OPERATIONS:
                    keys = ("caseId", "revision", "documentId")
                    binding = tuple(request.get(key) for key in keys) if any(key in request for key in keys) else None
                    result = legal.handle(op, request.get("legal", {}), binding=binding)
                else:
                    raise RequestError("无效的工作区请求。")
                response = {"result": result}
            except RequestError as error:
                response = {"error": str(error)}
            except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, IndexError, RecursionError, OverflowError):
                response = {"error": "本机工作区读写失败，请检查应用数据目录和磁盘空间后重试。"
                            if op in STORAGE_OPERATIONS else "无法处理本机请求，请检查运行配置和所选文件。"}
            write({"requestId": request_id, **response})
    finally:
        if parser:
            parser.close()
        if reviews:
            reviews.close()
        if legal:
            legal.close()


def main():
    configure_bundled_ca()
    os.environ["LAWVERIFY_DESKTOP_GATEWAY"] = "1"
    parser = argparse.ArgumentParser(description="LawVerify Python 桌面服务")
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("account")
    commands.add_parser("prepare-models")
    release = commands.add_parser("check-release")
    release.add_argument("platform")
    release.add_argument("arch")
    workspace = commands.add_parser("workspace")
    workspace.add_argument("root", type=Path)
    workspace.add_argument("staging", type=Path)
    workspace.add_argument("--downloads", type=Path)
    materials = commands.add_parser("materials")
    materials.add_argument("staging", type=Path)
    args = parser.parse_args()
    try:
        configure_model_root()
        if args.mode == "account":
            write(run_account(sys.stdin.buffer))
        elif args.mode == "prepare-models":
            prepare_models(lambda state: write([state["state"], state["done"], state["total"], state.get("message")]))
        elif args.mode == "check-release":
            write(latest_release_version(args.platform, args.arch))
        elif args.mode == "workspace":
            serve(args.staging, root=args.root, downloads=args.downloads)
        else:
            serve(args.staging)
    except RequestError as error:
        sys.stderr.buffer.write((str(error) + "\n").encode("utf-8"))
        return 1
    except (OSError, ValueError):
        sys.stderr.buffer.write("本机服务无法启动或连接已关闭。\n".encode("utf-8"))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
