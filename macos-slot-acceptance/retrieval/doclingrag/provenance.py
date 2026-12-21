"""把来源证明连同索引内容一起发布。"""

from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import re
from uuid import uuid4


def _text(value, limit):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > limit:
        raise ValueError("来源清单的名称或版本无效。")
    return value


def load_manifest(path: Path, sources):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict) or set(value) != {"case_id", "snapshot_id", "documents"}:
        raise ValueError("来源清单须包含 case_id、snapshot_id 和 documents。")
    scope = {key: _text(value[key], 160) for key in ("case_id", "snapshot_id")}
    documents = value["documents"]
    if not isinstance(documents, list) or not documents:
        raise ValueError("来源清单缺少材料。")
    by_path, ids = {}, set()
    for row in documents:
        if not isinstance(row, dict) or set(row) != {"path", "document_id", "document_version", "sha256"}:
            raise ValueError("来源清单材料须包含路径、ID、版本和 SHA-256。")
        name = _text(row["path"], 500)
        normalized = PurePosixPath(name)
        if (normalized.is_absolute() or str(normalized) != name or ".." in normalized.parts
                or name == "." or "\\" in name or ":" in name or name in by_path):
            raise ValueError("材料须使用唯一的规范相对路径。")
        doc_id = _text(row["document_id"], 500)
        doc_version = _text(row["document_version"], 160)
        digest = _text(row["sha256"], 64).lower()
        if doc_id in ids or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("材料 ID 重复或 SHA-256 无效。")
        ids.add(doc_id)
        by_path[name] = (doc_id, doc_version, digest)
    if set(by_path) != set(sources):
        raise ValueError("来源清单与实际入库的文件不一致。")
    return scope, by_path


def verify_digest(path, expected):
    with path.open("rb") as source:
        actual = file_digest(source, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"原文件哈希与来源清单不一致。{path.name}")


def store_provenance(db, scope, documents):
    db.execute("""CREATE TABLE index_scope (
        singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
        case_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, index_generation TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE index_documents (
        path TEXT PRIMARY KEY,
        document_id TEXT NOT NULL UNIQUE, document_version TEXT NOT NULL, sha256 TEXT NOT NULL
    )""")
    db.execute("INSERT INTO index_scope VALUES (1, ?, ?, ?)",
               (scope["case_id"], scope["snapshot_id"], uuid4().hex))
    db.executemany("INSERT INTO index_documents VALUES (?, ?, ?, ?)",
                   ((path, *identity) for path, identity in documents.items()))


def index_scope(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'index_scope'").fetchone():
        return None
    scope = db.execute(
        "SELECT case_id, snapshot_id, index_generation FROM index_scope WHERE singleton = 1"
    ).fetchone()
    if scope is None:
        raise ValueError("索引的来源范围缺失。")
    return dict(scope)


def source_identity(db, path):
    row = db.execute(
        "SELECT document_id, document_version FROM index_documents WHERE path = ?", (path,)
    ).fetchone()
    if row is None:
        raise ValueError("索引候选缺少材料版本。")
    return dict(row)
