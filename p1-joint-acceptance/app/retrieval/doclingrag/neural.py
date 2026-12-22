import hashlib
import heapq
import math
import os
from collections import Counter
from functools import cached_property
from pathlib import Path


class OnnxModel:
    def __init__(self, directory, max_tokens, *, threads=2):
        self.directory = Path(directory)
        self.max_tokens = max_tokens
        self.threads = threads

    @cached_property
    def fingerprint(self):
        digest = hashlib.sha256()
        for name in ("model.onnx", "tokenizer.json"):
            with (self.directory / name).open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        return digest.hexdigest()

    @cached_property
    def tokenizer(self):
        from tokenizers import Tokenizer

        tokenizer = Tokenizer.from_file(str(self.directory / "tokenizer.json"))
        tokenizer.enable_truncation(max_length=self.max_tokens)
        return tokenizer

    @cached_property
    def session(self):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1
        return ort.InferenceSession(
            str(self.directory / "model.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )

    def run(self, inputs):
        import numpy as np

        encodings = self.tokenizer.encode_batch(inputs)
        width = max(len(encoding.ids) for encoding in encodings)
        pad_id = self.tokenizer.token_to_id("[PAD]")
        if pad_id is None:
            pad_id = self.tokenizer.token_to_id("<pad>")
        if pad_id is None:
            raise ValueError("模型分词器缺少填充标记")
        ids = np.full((len(encodings), width), pad_id, dtype=np.int64)
        mask = np.zeros_like(ids)
        types = np.zeros_like(ids)
        for i, encoding in enumerate(encodings):
            size = len(encoding.ids)
            ids[i, :size] = encoding.ids
            mask[i, :size] = encoding.attention_mask
            types[i, :size] = encoding.type_ids
        arrays = {"input_ids": ids, "attention_mask": mask, "token_type_ids": types}
        feed = {item.name: arrays[item.name] for item in self.session.get_inputs()}
        return self.session.run(None, feed)[0], mask


class Encoder(OnnxModel):
    def __init__(self, directory, *, threads=2):
        super().__init__(directory, 512, threads=threads)

    def encode(self, texts, *, query=False):
        import numpy as np

        prefix = "query: " if query else "passage: "
        output, mask = self.run([prefix + text for text in texts])
        if output.ndim != 3:
            raise ValueError("E5 模型需输出 token 隐藏状态")
        pooled = (output * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1)[:, None]
        norm = np.linalg.norm(pooled, axis=1, keepdims=True)
        return (pooled / np.maximum(norm, 1e-12)).astype("<f4")


class Reranker(OnnxModel):
    def __init__(self, directory, *, threads=2, batch_workers=1, batch_cache=None):
        super().__init__(directory, 384, threads=threads)
        self.batch_workers = batch_workers
        self.batch_cache = batch_cache

    def score(self, query, texts):
        output, _ = self.run([(query, text) for text in texts])
        return output.reshape(-1).tolist()


def add_vectors(db, encoder, *, progress=None):
    db.execute("CREATE TABLE e5_meta (fingerprint TEXT NOT NULL)")
    db.execute("CREATE TABLE e5_vector (id INTEGER PRIMARY KEY, vector BLOB NOT NULL)")
    db.execute("INSERT INTO e5_meta VALUES (?)", (encoder.fingerprint,))
    if progress is not None:
        total = db.execute("SELECT count(*) FROM evidence").fetchone()[0]
        done = 0
        progress("index_vectors", done, total)
    cursor = db.execute("SELECT id,body FROM evidence ORDER BY id")
    while rows := cursor.fetchmany(4):
        vectors = encoder.encode([text for _, text in rows])
        db.executemany(
            "INSERT INTO e5_vector VALUES (?,?)",
            [
                (row[0], vector.tobytes())
                for row, vector in zip(rows, vectors, strict=True)
            ],
        )
        if progress is not None:
            done += len(rows)
            progress("index_vectors", done, total)


def semantic_ids(db, encoder, query, source, phrases, limit, excluded=()):
    import numpy as np

    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='e5_meta'").fetchone():
        raise ValueError("当前索引缺少 E5 向量，请用 build 重新建库。")
    if (
        db.execute("SELECT fingerprint FROM e5_meta").fetchone()[0]
        != encoder.fingerprint
    ):
        raise ValueError("模型指纹与 E5 索引不符。")
    vector = encoder.encode([query], query=True)[0]
    sql = "SELECT v.id,v.vector FROM e5_vector v JOIN evidence e ON e.id=v.id WHERE 1=1"
    args = []
    if source is not None:
        sql += " AND e.source=?"
        args.append(source)
    if excluded:
        sql += " AND e.source NOT IN (" + ",".join("?" for _ in excluded) + ")"
        args.extend(excluded)
    for phrase in phrases:
        sql += " AND instr(e.normalized_body,?)>0"
        args.append(phrase)
    cursor = db.execute(sql, args)
    best = []
    while rows := cursor.fetchmany(256):
        matrix = np.frombuffer(b"".join(v for _, v in rows), dtype="<f4").reshape(
            len(rows), -1
        )
        scores = matrix @ vector
        best = heapq.nlargest(
            limit, best + [(float(s), -r[0]) for s, r in zip(scores, rows)]
        )
    return [-n for _, n in best]


def rerank(rows, model, query):
    subset = rows[:20]
    scores = []
    for i in range(0, len(subset), 4):
        scores.extend(model.score(query, [row["body"] for row in subset[i : i + 4]]))
    if len(scores) != len(subset) or not all(map(math.isfinite, scores)):
        raise ValueError("重排模型分数异常。")
    return [r for _, r in sorted(zip(scores, subset), key=lambda x: -x[0])] + rows[20:]


def fuse(lexical, dense, limit):
    scores = Counter()
    for ranking in (lexical, dense):
        for rank, number in enumerate(ranking, 1):
            scores[number] += 1 / (60 + rank)
    return sorted(scores, key=lambda n: (-scores[n], n))[:limit]


MODEL_DIR = Path(__file__).resolve().parent.parent / "models"

def model_directory():
    configured = os.environ.get("LAWVERIFY_MODEL_ROOT")
    return Path(configured) / "retrieval/models" if configured else MODEL_DIR


def bundled_models(*, threads=None, rerank_workers=1, rerank_cache=None, direct_query=False):
    directory = model_directory()
    # 结构化单查询的E5较短，单线程避免空转及竞争；批量关联仍使用调用方的预算。
    encoder_threads = threads
    if encoder_threads is None:
        encoder_threads = 1 if direct_query else min(6, max(2, (os.cpu_count() or 4) // 2))
    reranker_threads = 2 if threads is None else threads
    return {
        "encoder": Encoder(directory / "e5", threads=encoder_threads),
        "reranker": Reranker(directory / "rerank", threads=reranker_threads, batch_workers=rerank_workers, batch_cache=rerank_cache),
    }
