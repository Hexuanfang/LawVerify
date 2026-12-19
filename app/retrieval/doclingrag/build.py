import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .index import INDEX_VERSION, STRUCTURED_INDEX_VERSION, add_evidence, initialize
from .provenance import load_manifest, store_provenance, verify_digest

_FORMATS = {".pdf", ".docx", ".xlsx", ".csv"}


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
        raise ValueError("语料目录没有可导入的 PDF、DOCX、XLSX 或 CSV。")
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
    from .parsing.evidence import extract_conversion

    converter = None

    def convert(path):
        nonlocal converter
        options = {"max_num_pages": 500} if path.suffix.lower() == ".pdf" else {}
        if options and progress is not None:
            # 页数仅用于展示，读取失败仍由既有解析入口处理。
            import pypdfium2 as pdfium

            total = 0
            try:
                with closing(pdfium.PdfDocument(path)) as pdf:
                    total = len(pdf)
            except (OSError, ValueError, pdfium.PdfiumError):
                pass
            progress("index_material_pages", 0, total)

            def conversion_progress(event):
                if event.kind == "page_completed":
                    progress("index_material_pages", event.completed_pages, event.total_pages)

            options["progress_callback"] = conversion_progress
        if converter is None:
            from .parsing.engine import make_converter

            converter = make_converter(threads)
        return converter.convert(path, raises_on_error=False, max_file_size=256 * 1024**2, **options)
    with NamedTemporaryFile(
        prefix=".doclingrag-", suffix=".tmp", dir=output.parent, delete=False
    ) as tmp:
        temporary = Path(tmp.name)
    try:
        with closing(sqlite3.connect(temporary)) as db, db:
            initialize(db, version=version)
            structured = version == STRUCTURED_INDEX_VERSION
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
                    if path.suffix.lower() == ".pdf":
                        from .parsing.cache import parse_cached_visual
                        from .parsing.pipeline import digest_file

                        digest = documents[relative][2] if provenance else digest_file(path)
                        audit = output.parent / f"{output.name}.ocr-v3" / f"{digest}-{uuid4().hex}"
                        cached = parse_cached_visual(path, digest, lambda: convert(path), audit, threads=threads,
                                                     max_file_size=256 * 1024**2)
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
                if progress is not None:
                    progress("index_materials", position, len(sources))
            from .neural import MODEL_DIR, Encoder, add_vectors

            if progress is not None:
                progress("index_vectors", 0, 0)
            encoder = Encoder(MODEL_DIR / "e5", threads=model_threads)
            add_vectors(db, encoder, progress=progress)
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
