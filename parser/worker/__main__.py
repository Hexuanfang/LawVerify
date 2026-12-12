import json
import os
import sys
from base64 import b64encode
from contextlib import redirect_stdout
from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path

with redirect_stdout(sys.stderr):
    from .material import parse_material, resource_dir
    from .ocr import input_page
    from .provenance import MatchRequest, encode_and_rank
    from .semantic import MAX_SENTENCES, MAX_UPLOAD_BYTES, Sentence, analyze, get_encoder
    from .semantic import merge_sentences, read_word, _sentence_parts


def attachment(request):
    path = Path(request["inputPath"])
    with path.open("rb") as file:
        data = file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise ValueError("文件为空。")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("文件超过 100 MB。")
    if sha256(data).hexdigest() != request["sourceSha256"]:
        raise ValueError("文件已变化，请重新选择。")
    return path, data


def analyze_projection(paragraphs):
    sentences = []
    for section, paragraph in enumerate(paragraphs, 1):
        for index, (content, separator) in enumerate(_sentence_parts(paragraph)):
            if content:
                sentences.append(Sentence(len(sentences) + 1, (), section, content,
                                          "\n" if index == 0 else separator))
    if len(sentences) > MAX_SENTENCES:
        raise ValueError("文书超过 3,000 句。")
    return sentences


def run(request):
    op = request["op"]
    if request["protocolVersion"] != 1:
        raise ValueError("解析消息版本不兼容。")
    if op == "parse":
        path, data = attachment(request)
        artifact = parse_material(data, path.suffix)
        artifact.update({key: request[key] for key in ("jobId", "materialId", "sourceSha256", "parseRevision")})
        artifact["schemaVersion"] = 1
        output = Path(request["outputPath"])
        temporary = output.with_suffix(".tmp")
        with temporary.open("x", encoding="utf-8") as file:
            json.dump(artifact, file, ensure_ascii=False, allow_nan=False)
        os.replace(temporary, output)
        return None
    if op == "render":
        path, data = attachment(request)
        if path.suffix != ".pdf" or not data.startswith(b"%PDF-"):
            raise ValueError("只能预览有效 PDF。")
        with input_page(data, request["page"]) as (image, count), BytesIO() as buffer:
            image.save(buffer, format="JPEG", quality=90)
            return {"count": count, "image": b64encode(buffer.getvalue()).decode("ascii")}
    if op == "word":
        path, data = attachment(request)
        sentences = analyze(read_word(data, suffix=path.suffix, allow_legacy=True))
        return [asdict(sentence) for sentence in sentences]
    if op == "match":
        if request.get("paragraphs"):
            sentences = analyze_projection(request["paragraphs"])
        else:
            sentences = [Sentence(**item) for item in request["sentences"]]
        if not sentences:
            return []
        model_path = resource_dir("LAWVERIFY_E5_MODEL_DIR")
        chunks = merge_sentences(sentences, get_encoder(model_path).encode(sentences),
                                 threshold=0.84, max_chars=600)
        if len(chunks) > 400:
            raise ValueError("Word 超过 400 个语义分片，请缩小核验范围。")
        matches = encode_and_rank(MatchRequest(
            queries=[chunk.text for chunk in chunks], segments=request["segments"],
        ), model_path)
        return [
            {"chunk": asdict(chunk), "matches": [candidate.model_dump() for candidate in candidates]}
            for chunk, candidates in zip(chunks, matches, strict=True)
        ]
    raise ValueError("不支持此解析操作。")


def send(message):
    print(json.dumps(message, ensure_ascii=True, allow_nan=False), flush=True)


def main():
    send({"protocolVersion": 1, "schemaVersion": 1})
    for line in sys.stdin.buffer:
        request = {}
        try:
            request = json.loads(line)
            with redirect_stdout(sys.stderr):
                result = run(request)
            send({"requestId": request["requestId"], "result": result})
        except Exception as error:
            if isinstance(error, ValueError):
                message = str(error) if not isinstance(error, UnicodeError) else "无法按 UTF-8 读取文本。"
            elif isinstance(error, FileNotFoundError):
                message = "解析依赖或模型未就绪，请核对本地资源配置。"
            else:
                message = "无法处理此文件或文本，请检查格式或本地模型配置。"
            send({"requestId": request.get("requestId"), "error": message[:600]})


if __name__ == "__main__":
    main()
