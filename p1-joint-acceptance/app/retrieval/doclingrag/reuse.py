"""复用已发布的原始证据行，检索词项与结构字段沿用原索引。"""

import json
from pathlib import Path

from .index import STRUCTURED_INDEX_VERSION, open_index


def included_pages(pages, excluded):
    return not excluded or bool(pages) and not excluded.intersection(pages)


def copy_source(db, source, previous, identity, excluded):
    with open_index(Path(previous)) as old:
        proof = old.execute("SELECT document_id,document_version,sha256 FROM index_documents WHERE path=?", (source,)).fetchone()
        if old.execute("PRAGMA user_version").fetchone()[0] != STRUCTURED_INDEX_VERSION or proof is None or tuple(proof) != identity:
            raise ValueError("复用索引的材料身份或版本与本轮不符。")
        rows = old.execute("""SELECT e.*,t.body AS body_terms,t.context AS context_terms,
                                      r.record_key,r.title,r.kind,r.is_reference
                               FROM evidence e JOIN terms t ON t.rowid=e.id
                               JOIN evidence_record r ON r.evidence_id=e.id
                               WHERE e.source=? ORDER BY e.id""", (source,))
        count = examined = 0
        for row in rows:
            examined += 1
            if not included_pages(json.loads(row["pages"]), excluded):
                continue
            key = db.execute("INSERT INTO evidence(source,position,pages,body,normalized_body) VALUES (?,?,?,?,?)",
                             (source, row["position"], row["pages"], row["body"], row["normalized_body"])).lastrowid
            db.execute("INSERT INTO terms(rowid,body,context) VALUES (?,?,?)", (key, row["body_terms"], row["context_terms"]))
            db.execute("INSERT INTO evidence_record VALUES (?,?,?,?,?)",
                       (key, row["record_key"], row["title"], row["kind"], row["is_reference"]))
            db.executemany("INSERT INTO evidence_assertion VALUES (?,?,?,?,?,?,?)", (
                (key, *entry) for entry in old.execute("SELECT field,owner,qualifier,value,start,end FROM evidence_assertion WHERE evidence_id=?", (row["id"],))))
            db.executemany("INSERT INTO evidence_cell VALUES (?,?,?,?,?)", (
                (key, *entry) for entry in old.execute("SELECT column_number,label,start,end FROM evidence_cell WHERE evidence_id=?", (row["id"],))))
            count += 1
        if examined != old.execute("SELECT count(*) FROM evidence WHERE source=?", (source,)).fetchone()[0]:
            raise ValueError("复用索引的原文、词项或结构字段不完整。")
        return count
