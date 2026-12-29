import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from contextlib import closing, ExitStack
from pathlib import Path
from queue import Empty, SimpleQueue
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .index import INDEX_VERSION, STRUCTURED_INDEX_VERSION, add_evidence, initialize
from .provenance import load_manifest, store_provenance, verify_digest

_VISUAL = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
_FORMATS = _VISUAL | {".docx", ".xlsx", ".csv"}


def build_index(
    corpus: Path,
    output: Path,
    threads: int,
    *,
    version: int = INDEX_VERSION,
    manifest: Path | None = None,
    on_parsed=None,
    projected_sources=None,
    reused_sources=None,
    excluded_pages=None,
    progress=None,
    model_threads=2,
    visual_cloud=True,
    visual_supplements=None,
    models=None,
) -> tuple[int, int]:
    corpus = corpus.resolve()
    output = output.parent.resolve() / output.name
    if not corpus.is_dir():
        raise ValueError(f"找不到语料目录。{corpus}")
    if output.exists() or output.is_symlink():
        raise ValueError(f"索引路径已存在，请指定新路径。{output}")
    if not output.parent.is_dir() or output.suffix.lower() != ".sqlite":
        raise ValueError("请使用已存在的输出目录和 .sqlite 文件名。")
    if not 1 <= threads <= 16:
        raise ValueError("建库线程数须为 1–16。")

    from .reuse import copy_source, included_pages

    projections = projected_sources or {}
    reused = reused_sources or {}
    excluded = excluded_pages or {}
    supplements = set(visual_supplements or ())
    if projections and manifest is None:
        raise ValueError("导入桌面分段需要原材料版本清单。")
    if (reused or excluded) and (manifest is None or version != STRUCTURED_INDEX_VERSION):
        raise ValueError("材料范围更新需要版本化结构索引。")
    sources = [
        path
        for path in sorted(corpus.rglob("*"))
        if (path.suffix.lower() in _FORMATS or path.relative_to(corpus).as_posix() in projections)
        and not path.is_symlink()
        and path.is_file()
        and path.resolve().is_relative_to(corpus)
    ]
    if not sources:
        raise ValueError("语料目录没有可导入的 PDF、图片、DOCX、XLSX 或 CSV。")
    provenance = (
        load_manifest(manifest, (path.relative_to(corpus).as_posix() for path in sources))
        if manifest is not None else None
    )
    if provenance:
        scope, documents = provenance
        if (set(reused) | set(excluded)) - documents.keys():
            raise ValueError("材料范围与来源清单不一致。")
        for path in sources:
            verify_digest(path, documents[path.relative_to(corpus).as_posix()][2])

    if progress is not None:
        progress("index_materials", 0, len(sources))
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    app_root = Path(__file__).resolve().parents[2]
    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))
    engine_root = str(app_root / "parsing" / "docling-cpu")
    if not sys.path or sys.path[0] != engine_root:
        sys.path.insert(0, engine_root)
    converter = None
    word_converter = None

    def convert(path):
        nonlocal converter, word_converter
        if path.suffix.lower() == ".docx":
            if word_converter is None:
                from .parsing.engine import make_word_converter

                word_converter = make_word_converter()
            return word_converter(path, max_file_size=256 * 1024**2)
        if converter is None:
            from .parsing.engine import make_converter

            converter = make_converter(threads)
        return converter.convert(path, raises_on_error=False, max_file_size=256 * 1024**2)
    with NamedTemporaryFile(
        prefix=".doclingrag-", suffix=".tmp", dir=output.parent, delete=False
    ) as tmp:
        temporary = Path(tmp.name)
    try:
        with closing(sqlite3.connect(temporary)) as db, db, ExitStack() as resources:
            initialize(db, version=version)
            structured = version == STRUCTURED_INDEX_VERSION
            from .neural import model_directory, Encoder, SharedEncoder, add_vectors, initialize_vectors, VectorPipeline
            from .model_channel import CHANNEL

            if models is not None:
                encoder = models["encoder"]
            elif os.environ.get(CHANNEL):
                encoder = SharedEncoder(model_directory() / "e5", threads=2)
            else:
                encoder = Encoder(model_directory() / "e5", threads=model_threads)
            preload = None
            rank_preload = None
            pipeline = None
            needs_parse = any(path.relative_to(corpus).as_posix() not in projections
                              and path.relative_to(corpus).as_posix() not in reused for path in sources)
            if structured and needs_parse and all(path.suffix.lower() in _VISUAL or path.suffix.lower() == ".docx"
                                                  for path in sources):
                # 与原生文档或视觉材料解析重叠加载本地模型。纯投影和已有结构行直接进入建库。
                def load_encoder():
                    return encoder.fingerprint, encoder.load()

                pool = resources.enter_context(ThreadPoolExecutor(max_workers=1))
                preload = pool.submit(load_encoder)
                if models is not None:
                    # 同一次完整准备可在解析期间加载后续重排模型。
                    rank_pool = resources.enter_context(ThreadPoolExecutor(max_workers=1))
                    rank_preload = rank_pool.submit(models["reranker"].load)
                if any(path.suffix.lower() in _VISUAL for path in sources):
                    initialize_vectors(db)
                    pipeline = VectorPipeline(db, encoder, pool)

            def parse_visual(path, relative, report):
                from .parsing.cache import parse_cached_visual
                from .parsing.document_ocr import digest_file

                digest = documents[relative][2] if provenance else digest_file(path)
                audit = output.parent / f"{output.name}.ocr-v3" / f"{digest}-{uuid4().hex}"
                return parse_cached_visual(path, digest, audit, threads=threads, cloud=visual_cloud,
                                           supplement=relative in supplements, max_file_size=256 * 1024**2,
                                           progress=report)

            def visual_progress(done, total, _phase):
                if progress is not None:
                    progress("index_material_pages", done, total)

            # 单个视觉工作线程串行持有 PDFium，主线程按原清单顺序写索引和发布进度。
            pending_visual = None
            visual_pool = None
            if pipeline is not None and provenance and threads > 1:
                fresh = [p for p in sources if p.relative_to(corpus).as_posix() not in projections
                         and p.relative_to(corpus).as_posix() not in reused]
                if any(p.suffix.lower() == ".docx" for p in fresh) and any(p.suffix.lower() in _VISUAL for p in fresh):
                    visual_pool = resources.enter_context(ThreadPoolExecutor(max_workers=1))
                    visual_paths = iter(p for p in fresh if p.suffix.lower() in _VISUAL)

            def prefetch_visual():
                path = next(visual_paths, None)
                if path is None:
                    return None
                events = SimpleQueue()
                future = visual_pool.submit(copy_context().run, parse_visual, path, path.relative_to(corpus).as_posix(),
                                            lambda *event: events.put(event))
                return future, events

            if visual_pool is not None:
                pending_visual = prefetch_visual()
            if needs_parse:
                from .parsing.evidence import extract_conversion
            count = 0
            for position, path in enumerate(sources, 1):
                relative = path.relative_to(corpus).as_posix()
                excluded_for_source = set(excluded.get(relative, ()))
                optional_text = relative in projections or bool(excluded_for_source)
                if relative in reused:
                    count += copy_source(db, relative, reused[relative], documents[relative], excluded_for_source)
                    if progress is not None:
                        progress("index_materials", position, len(sources))
                    continue
                if relative in projections:
                    entries = projections[relative]
                else:
                    if path.suffix.lower() in _VISUAL:
                        if pending_visual is None:
                            cached = parse_visual(path, relative, visual_progress)
                        else:
                            future, events = pending_visual
                            while not future.done() or not events.empty():
                                try:
                                    event = events.get(timeout=0.05)
                                except Empty:
                                    continue
                                visual_progress(*event)
                            cached = future.result()
                            pending_visual = None
                        optional_text = optional_text or cached.status == "needs_review" or bool(cached.pending)
                        result = cached.conversion
                    else:
                        result = convert(path)
                        if result.status.value != "success" or result.errors:
                            raise ValueError(f"解析未完整成功。{relative}（{result.status.value}）")
                    if on_parsed is not None:
                        on_parsed(relative, result.document)
                    entries = extract_conversion(
                        result, path, relative, structured=structured
                    )
                if excluded_for_source:
                    entries = (entry for entry in entries if included_pages(entry[0].pages, excluded_for_source))
                written = add_evidence(db, entries, structured=structured)
                if not written and not optional_text:
                    raise ValueError(f"文件没有可检索的文字。{relative}")
                count += written
                if visual_pool is not None and path.suffix.lower() in _VISUAL and relative not in projections:
                    pending_visual = prefetch_visual()
                if pipeline is not None and position < len(sources):
                    pipeline.submit_available()
                if progress is not None:
                    progress("index_materials", position, len(sources))
            if progress is not None:
                progress("index_vectors", 0, 0)
            if preload is not None:
                preload.result()
            if rank_preload is not None:
                rank_preload.result()
            add_vectors(db, encoder, progress=progress, pipeline=pipeline)
            if structured:
                from .rag import build_projection

                build_projection(db, encoder, progress=progress)
            if provenance:
                for path in sources:
                    verify_digest(path, documents[path.relative_to(corpus).as_posix()][2])
                store_provenance(db, scope, documents)
        # 在同一目录原子发布，已存在的目的文件由操作系统保护。
        if os.name == "nt":
            temporary.rename(output)
        else:
            os.link(temporary, output)
        return len(sources), count
    finally:
        temporary.unlink(missing_ok=True)
