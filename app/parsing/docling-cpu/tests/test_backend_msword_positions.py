# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

from docx import Document
from docx.oxml import OxmlElement

from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter


def test_textbox_order_restarts_in_nested_container(tmp_path):
    document = Document()
    pict = OxmlElement("w:pict")
    document.add_paragraph().add_run()._r.append(pict)
    box = OxmlElement("w:txbxContent")
    pict.append(box)

    def add_line(parent, text):
        line = document.add_paragraph(text)
        parent.append(line._p)

    add_line(box, "first")
    box.append(OxmlElement("w:bookmarkEnd"))
    add_line(box, "second")
    nested = OxmlElement("w:sdtContent")
    box.append(nested)
    add_line(nested, "nested first")
    add_line(nested, "nested second")
    add_line(box, "third")
    path = tmp_path / "nested.docx"
    document.save(path)
    result = DocumentConverter(allowed_formats=[InputFormat.DOCX]).convert(path)
    assert [item.text for item in result.document.texts if item.text] == [
        "first",
        "nested first",
        "second",
        "nested second",
        "third",
    ]


def test_resumed_lists_keep_body_order_and_references(tmp_path):
    document = Document()
    for prefix in ("a", "b"):
        document.add_paragraph(f"Section {prefix}")
        for index in range(5):
            if index:
                document.add_paragraph()
                document.add_paragraph("  ")
            document.add_paragraph(f"{prefix}{index}", style="List Number")
    document.add_paragraph("end")
    path = tmp_path / "lists.docx"
    document.save(path)
    converted = (
        DocumentConverter(allowed_formats=[InputFormat.DOCX]).convert(path).document
    )
    assert [item.text for item in converted.texts] == [
        "Section a",
        "a0",
        "a1",
        "a2",
        "a3",
        "a4",
        "Section b",
        "b0",
        "b1",
        "b2",
        "b3",
        "b4",
        "end",
    ]
    for item in converted.texts:
        assert item.get_ref().resolve(converted) is item
        assert item.get_ref() in item.parent.resolve(converted).children
