"""常驻 JSONL worker。stdout 仅用于协议，推理日志使用 stderr。"""
import contextlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import tempfile

from worker_limits import MEMORY_LIMIT_EXIT, current_worker_memory_mb, is_memory_limit_error, start_worker_limits


def watch_parent(parent):
    """不用阻塞式 stdin 线程，避免 Windows 原生库/子进程继承 stdio 锁。"""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        handle = kernel.OpenProcess(0x100000, False, parent)
        if handle:
            kernel.WaitForSingleObject(handle, 0xFFFFFFFF)
            os._exit(0)
        if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER，父进程已退出。
            os._exit(0)
    else:
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(0)


def respond(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def pdf_page_count(path):
    from pypdfium2 import PdfDocument

    with PdfDocument(path) as document:
        return len(document)


@contextlib.contextmanager
def pdf_segment(path, output_path, page_range):
    from pypdfium2 import PdfDocument

    first, last = page_range
    with tempfile.TemporaryDirectory(prefix="pdf-part-", dir=Path(output_path).parent) as directory:
        target = Path(directory) / "pages.pdf"
        with PdfDocument(path) as document, PdfDocument.new() as segment:
            if not 1 <= first <= last <= len(document) <= 1000 or last - first >= 20:
                raise ValueError("PDF 分段页码无效")
            segment.import_pages(document, pages=list(range(first - 1, last)))
            segment.save(target)
        yield target


def main():
    threads = str(start_worker_limits())
    configured_memory = os.environ.get("LAWVERIFY_PARSER_MEMORY_MB", "").strip()
    memory_mb = int(configured_memory) if configured_memory.isdecimal() else 0
    limited = memory_mb > 0
    disk_backed = limited and os.environ.get("LAWVERIFY_PARSER_DISK_BACKED") == "1"
    threading.Thread(target=watch_parent, args=(os.getppid(),), daemon=True).start()
    root = Path(os.environ["LAWVERIFY_PARSER_ROOT"])
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / "temp"
    temporary.mkdir(exist_ok=True)
    os.environ.update(OMP_NUM_THREADS=threads, TEMP=str(temporary), TMP=str(temporary))
    if limited:
        os.environ.update({name: threads for name in ("MKL_NUM_THREADS",
                            "OPENBLAS_NUM_THREADS", "BLIS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS")})
    with contextlib.redirect_stdout(sys.stderr):
        try:
            from parsing import Parser, save_result

            timeout = int(os.environ.get("LAWVERIFY_PARSER_TIMEOUT_MS", "900000")) / 1000
            parser = Parser(os.environ["LAWVERIFY_TEXTUALIZATION_MODELS"], int(threads), timeout=timeout)
            parser.engine.get_ocr()
        except Exception as error:
            if limited and is_memory_limit_error(error):
                os._exit(MEMORY_LIMIT_EXIT)
            raise
    respond({"type": "ready", "device": parser.device, "providers": parser.providers, "version": parser.version,
             "memoryMB": current_worker_memory_mb(),
             "pid": os.getpid()})
    while True:
        line = sys.stdin.readline(65537)
        if not line or len(line) > 65536:
            return
        job = json.loads(line)
        try:
            if job.get("action") == "warmup":
                respond({"id": job["id"], "memoryMB": current_worker_memory_mb(), "result": {"pid": os.getpid()}})
                continue
            if job.get("action") == "release-models":
                with contextlib.redirect_stdout(sys.stderr):
                    parser.release_models()
                respond({"id": job["id"], "memoryMB": current_worker_memory_mb(), "result": {"pid": os.getpid()}})
                continue
            action = job.get("action")
            if action not in ("parse", "pdf-info"):
                raise ValueError("不支持的解析操作")
            path = Path(job["inputPath"])
            if not path.is_file() or path.stat().st_size > 512 * 1024 * 1024:
                raise ValueError("原件不存在或超过512MB")
            if action == "pdf-info" or (job.get("pdfWhole") and (disk_backed or 0 < memory_mb < 3072)):
                pages = pdf_page_count(path)
                if not 1 <= pages <= 1000:
                    raise ValueError("PDF 页数无效或超过1000页")
                if action == "pdf-info" or disk_backed or pages > 20:
                    info = {"pdfPages": pages, "engineVersion": parser.version}
                    if disk_backed:
                        info["pdfSegmentPages"] = 4
                    respond({"id": job["id"], "memoryMB": current_worker_memory_mb(),
                             "result": info})
                    continue
            with contextlib.redirect_stdout(sys.stderr):
                source = pdf_segment(path, job["outputPath"], job["pdfRange"]) if "pdfRange" in job else contextlib.nullcontext(path)
                with source as material:
                    page_offset = job["pdfRange"][0] - 1 if "pdfRange" in job else 0
                    result = parser.parse(material, job.get("mode", "auto"), job.get("fileName"),
                                          job.get("mimeType") or "", page_offset=page_offset)
                    save_result(result, job["outputPath"])
            respond({"id": job["id"], "memoryMB": current_worker_memory_mb(),
                     "result": {"outputPath": job["outputPath"], "pid": os.getpid(), "device": parser.device,
                                "providers": parser.providers}})
        except Exception as error:
            if limited and is_memory_limit_error(error):
                code = "PARSER_MEMORY_LIMIT"
                message = "材料解析已达到本机内存上限，请拆分后重试。"
            elif isinstance(error, TimeoutError):
                code = "PARSER_TIMEOUT"
                message = str(error)
            else:
                code = "PARSE_FAILED"
                message = str(error)[:1200]
            # 详细异常保留在本机协议中，调用端按材料保存错误供审核。
            respond({"id": job["id"], "memoryMB": current_worker_memory_mb(), "error": message, "code": code})


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--word-text":
        from word_blocks import parse_word

        blocks, _ = parse_word(Path(sys.argv[2]))
        respond({"text": "\n\n".join(block["text"] for block in blocks)})
    else:
        main()
