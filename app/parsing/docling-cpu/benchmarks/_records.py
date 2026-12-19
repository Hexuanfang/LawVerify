"""对照测试共用的输入校验和输出摘要。"""

import hashlib
import json


def hashed(obj):
    data = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def record(result):
    assert result.status.value == "success" and not result.errors
    data = result.document
    return {
        "doc": hashed(data.model_dump(mode="json")),
        "md": hashed(data.export_to_markdown()),
        "rich": hashed(data.export_to_markdown(traverse_pictures=True)),
        "cell": hashed(
            [
                (
                    p.page_no,
                    cell.text,
                    cell.index,
                    cell.from_ocr,
                    cell.rect.model_dump(mode="json"),
                    cell.confidence,
                )
                for p in result.pages
                for cell in p.cells
            ]
        ),
        "bbox": hashed(
            [
                (
                    item.label.value,
                    [
                        (pv.page_no, pv.bbox.model_dump(mode="json"), pv.charspan)
                        for pv in item.prov
                    ],
                )
                for item, _ in data.iterate_items()
            ]
        ),
        "score": hashed(result.confidence.model_dump(mode="json")["pages"]),
    }


def inputs(folder, expected):
    source = {}
    for f in sorted(folder.rglob("*"), key=lambda p: (len(p.parts), str(p))):
        if (
            f.suffix.lower() not in {".pdf", ".png", ".jpg", ".docx", ".md"}
            or not f.is_file()
        ):
            continue
        assert f.resolve().is_relative_to(folder)
        with f.open("rb") as stream:
            source.setdefault(hashlib.file_digest(stream, "sha256").hexdigest(), f)
    assert len(expected) == 37 and set(source) == set(expected.values())
    return {key: source[h] for key, h in expected.items()}
