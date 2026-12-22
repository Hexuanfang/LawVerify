# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

"""Tests for native slide media preservation."""

import zipfile
from pathlib import Path
from typing import Optional

import pytest

from docling_core.types.doc import (
    DoclingDocument,
)

from docling.datamodel.backend_options import MsPowerpointBackendOptions
from docling.datamodel.base_models import (
    ConversionStatus,
    InputFormat,
)
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import ConvertPipelineOptions
from docling.document_converter import DocumentConverter, PowerpointFormatOption
from docling.pipeline.simple_pipeline import SimplePipeline

_MEDIA_BYTES = b"bytes of the media file"
_TRANSCRIPT = "Spoken words"


def _deck(tmp_path: Path, file_name: str = "clip.mp4"):
    """Return a deck with a title and a video, and the video shape."""
    from pptx import Presentation
    from pptx.util import Inches

    media_path = tmp_path / file_name
    media_path.write_bytes(_MEDIA_BYTES)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    title = slide.shapes.add_textbox(Inches(1), Inches(0.5), Inches(6), Inches(1))
    title.text_frame.text = "Slide with media"
    video = slide.shapes.add_movie(
        str(media_path),
        Inches(1),
        Inches(2),
        Inches(4),
        Inches(2.25),
        mime_type="video/mp4",
    )
    return prs, slide, video


def _convert(
    path: Path,
    do_media_conversion: bool = False,
    backend_options: Optional[MsPowerpointBackendOptions] = None,
    keep_media: bool = False,
) -> ConversionResult:
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PPTX],
        format_options={
            InputFormat.PPTX: PowerpointFormatOption(
                pipeline_options=ConvertPipelineOptions(
                    do_media_conversion=do_media_conversion, keep_media=keep_media
                ),
                backend_options=backend_options,
            )
        },
    )
    return converter.convert(path, raises_on_error=False)


def test_keep_media_holds_the_file_in_its_track(tmp_path: Path):
    """With ``keep_media`` the track holds the media, so a DocLang archive stores it.

    The JSON of the document keeps the reference only.
    """
    prs, _, _ = _deck(tmp_path)
    deck = tmp_path / "deck.pptx"
    prs.save(deck)

    result = _convert(deck, do_media_conversion=False, keep_media=True)

    assert result.status == ConversionStatus.SUCCESS
    doc = result.document
    track = doc.tracks[0]
    assert track.video is not None
    assert track.video._content == _MEDIA_BYTES
    assert Path(track.video.uri).as_posix() == "ppt/media/media1.mp4"
    assert not track.children

    archive = tmp_path / "deck.dclx"
    doc.save_as_doclang_archive(archive)
    with zipfile.ZipFile(archive) as package:
        assert package.read("video/1.mp4") == _MEDIA_BYTES
    loaded = DoclingDocument.model_validate_json(doc.model_dump_json())
    assert loaded.tracks[0].video is not None
    assert loaded.tracks[0].video._content is None


def test_keep_media_follows_the_fetch_options(tmp_path: Path):
    """A linked file that the backend options do not allow is not kept, and is no error."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.oxml.ns import qn

    prs, slide, video = _deck(tmp_path)
    r_id = slide.part.relate_to(
        "https://example.com/talk.mp4", RT.VIDEO, is_external=True
    )
    video._element.xpath("./p:nvPicPr/p:nvPr/a:videoFile")[0].set(qn("r:link"), r_id)
    ext_lst = video._element.xpath("./p:nvPicPr/p:nvPr/p:extLst")[0]
    ext_lst.getparent().remove(ext_lst)
    deck = tmp_path / "remote.pptx"
    prs.save(deck)

    result = _convert(deck, do_media_conversion=False, keep_media=True)

    assert result.status == ConversionStatus.SUCCESS
    track = result.document.tracks[0]
    assert track.video is not None and track.video._content is None
    assert str(track.video.uri) == "https://example.com/talk.mp4"


@pytest.mark.parametrize(
    "option",
    [
        "do_picture_classification",
        "do_picture_description",
        "do_chart_extraction",
        "do_media_conversion",
    ],
)
def test_native_pipeline_rejects_inference_options(option):
    with pytest.raises(ValueError, match="inference is not available"):
        SimplePipeline(ConvertPipelineOptions(**{option: True}))


@pytest.mark.parametrize(
    "kind",
    [
        InputFormat.PDF,
        InputFormat.IMAGE,
        InputFormat.METS_GBS,
        InputFormat.AUDIO,
        InputFormat.VIDEO,
    ],
)
def test_converter_excludes_visual_formats(kind):
    assert kind not in DocumentConverter().allowed_formats
    with pytest.raises(ValueError, match="native document formats only"):
        DocumentConverter(allowed_formats=[kind])
