"""Verify that the two files downloaded in the mock workflow contain real DOCX parts."""
import argparse
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

parser = argparse.ArgumentParser()
parser.add_argument("word_files", type=Path)
args = parser.parse_args()
ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}

def words(root):
    return "".join(node.text or "" for node in root.findall(".//w:t", ns))

annotated, = args.word_files.glob("带批注-*.docx")
clean, = args.word_files.glob("清洁版与核验报告-*.docx")
with ZipFile(annotated) as package:
    assert package.testzip() is None
    body = ET.fromstring(package.read("word/document.xml"))
    comments = ET.fromstring(package.read("word/comments.xml"))
    assert "民事起诉状" in words(body) and "5000 元" in words(body)
    assert "赵某已签收书面通知。" in words(body)
    assert "已对照合成材料确认" in words(comments)
    assert body.find(".//w:commentRangeStart", ns) is not None
    assert "核验报告" not in words(body)
with ZipFile(clean) as package:
    assert package.testzip() is None
    body = ET.fromstring(package.read("word/document.xml"))
    assert "word/comments.xml" not in package.namelist()
    paragraphs = body.findall(".//w:p", ns)
    title = next(n for n,p in enumerate(paragraphs) if words(p) == "核验报告")
    assert title > 0 and "5000 元" in "".join(words(p) for p in paragraphs[:title])
    assert "赵某已签收书面通知。" in "".join(words(p) for p in paragraphs[:title])
    assert paragraphs[title].find("./w:pPr/w:pageBreakBefore", ns) is not None
    assert "已对照合成材料确认" in words(body)
print("Both Word files contain the expected body. Comments are anchored and the clean report starts on a new page.")
