"""建库入口与工作目录读写。解析进程只加载需要的模块。"""

import json
from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, open_index
from retrieval.doclingrag.provenance import index_scope


def json_bytes(value, *, compact=False):
    options = {"separators": (",", ":")} if compact else {"indent": 2}
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, **options) + "\n").encode("utf-8")


def put_json(path, value):
    with path.open("xb") as stream:
        stream.write(json_bytes(value))


def get_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def build(corpus, manifest, work, threads, *, projected_sources=None, reused_sources=None, excluded_pages=None,
          progress=None, model_threads=2, visual_cloud=True, visual_supplements=None, export_parsed=True, models=None):
    from retrieval.doclingrag.build import build_index

    corpus = corpus.resolve(strict=True)
    work = work.resolve()
    if work.is_relative_to(corpus):
        raise ValueError("运行目录须放在原材料目录外。")
    work.mkdir()

    def export(path, document):
        output = work / "parsed" / (path + ".json")
        output.parent.mkdir(parents=True, exist_ok=True)
        put_json(output, document.export_to_dict())

    index = work / "index.sqlite"
    files, fragments = build_index(corpus, index, threads, version=STRUCTURED_INDEX_VERSION,
                                   manifest=manifest, on_parsed=export if export_parsed else None,
                                   projected_sources=projected_sources,
                                   reused_sources=reused_sources, excluded_pages=excluded_pages, visual_cloud=visual_cloud,
                                   progress=progress, model_threads=model_threads, visual_supplements=visual_supplements,
                                   models=models)
    with open_index(index) as db:
        result = {"files": files, "fragments": fragments, "scope": index_scope(db)}
    put_json(work / "build.json", {**result, "corpus": str(corpus)})
    return result
