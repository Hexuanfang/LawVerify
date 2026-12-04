import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import median
from xml.etree import ElementTree
from zipfile import ZipFile

def inspect_docx(path):
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with ZipFile(path) as package:
        if package.testzip() is not None:
            raise ValueError(f"Corrupt DOCX archive: {path}")
        parts = {name: ElementTree.fromstring(package.read(name)) for name in package.namelist()
                 if name.startswith("word/") and name.endswith(".xml")}
    body = parts["word/document.xml"]
    text = "".join(node.text or "" for node in body.iter(w + "t"))
    return {
        "tables": sum(1 for _ in body.iter(w + "tbl")),
        "repeatTableHeaders": sum(1 for _ in body.iter(w + "tblHeader")),
        "pageBreakBefore": sum(1 for _ in body.iter(w + "pageBreakBefore")),
        "headerHasText": any("合成案卷" in "".join(n.text or "" for n in content.iter(w + "t"))
                             for name, content in parts.items() if name.startswith("word/header")),
        "footerHasPageField": any(
            "PAGE" in "".join(n.text or "" for n in content.iter(w + "instrText"))
            or any("PAGE" in (n.get(w + "instr") or "") for n in content.iter(w + "fldSimple"))
            for name, content in parts.items() if name.startswith("word/footer")
        ),
        "containsEditedChinese": "中文合成验收" in text,
        "containsLastMarker": "文末定位标记" in text,
        "savedBatchMarkers": sum("并发保存" + suffix in text for suffix in "甲乙丙丁戊己庚辛壬癸"),
    }

results = Path(sys.argv[1]).resolve()
browser = json.loads((results / "browser.json").read_text(encoding="utf-8"))
samples = [json.loads(line) for line in (results / "memory.jsonl").read_text(encoding="utf-8").splitlines()]
assert browser.get("stage") == "completed", browser.get("failure")
assert len(browser["documents"]) == 2 and len(browser["fixtures"]) == 2
saves = [save for save in browser["saves"] if save["phase"] == "batch"]
assert len(saves) == 10 and all(save["overlapsImport"] and save["status"] == 200 for save in saves)
count = sum(batch["files"] for batch in browser["batches"])
assert count == 80
window = [sample for sample in samples if datetime.fromisoformat(browser["loadStart"])
          <= datetime.fromisoformat(sample["at"]) <= datetime.fromisoformat(browser["loadEnd"])]
peak = max(window, key=lambda sample: sample["total"])
summary = {
    "runtime": (results / "runtime.txt").read_text(encoding="utf-8"),
    "files": count,
    "saveSamples": len(saves),
    "uiSaveMs": {"median": median(save["ms"] for save in saves),
                 "min": min(save["ms"] for save in saves), "max": max(save["ms"] for save in saves)},
    "apiSaveMs": {"median": median(save["apiMs"] for save in saves),
                  "min": min(save["apiMs"] for save in saves), "max": max(save["apiMs"] for save in saves)},
    "batchMemorySamples": len(window),
    "workingSetMiB": round(peak["total"] / 2**20, 1),
    "allPhasesPeakWorkingSetMiB": round(max(sample["total"] for sample in samples) / 2**20, 1),
    "peakWorkingSetProcessGroup": peak["processes"],
    "documents": [],
}
if "privateBytes" in peak:
    summary["privateBytesPeakMiB"] = round(max(sample["privateBytes"] for sample in window) / 2**20, 1)
for i, doc in enumerate(browser["documents"]):
    sample = inspect_docx(results.parent / "fixtures" / (doc["name"] + ".docx"))
    exported = inspect_docx(results / f"export-{i+1}.docx")
    assert exported["containsEditedChinese"] and exported["containsLastMarker"]
    assert exported["savedBatchMarkers"] == (10 if i == 0 else 0)
    summary["documents"].append({"name": doc["name"],
        "pagesBefore": len(doc["layoutBefore"]), "pagesAfter": len(doc["layoutAfter"]),
        "source": sample, "export": exported, "compositionEvents": doc["compositionEvents"]})
print(json.dumps(summary, ensure_ascii=False, indent=2))
