# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

import logging

from docling_core.types.doc import (
    MediaRef,
)

from docling.backend.abstract_backend import (
    AbstractDocumentBackend,
    DeclarativeDocumentBackend,
)
from docling.backend.utils.media import (
    media_location,
    track_media,
)
from docling.datamodel.base_models import (
    ConversionStatus,
    DoclingComponentType,
    ErrorItem,
)
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import ConvertPipelineOptions
from docling.exceptions import OperationNotAllowed
from docling.pipeline.base_pipeline import ConvertPipeline
from docling.utils.profiling import ProfilingScope, TimeRecorder

_log = logging.getLogger(__name__)


class SimplePipeline(ConvertPipeline):
    """SimpleModelPipeline.

    This class is used at the moment for formats / backends
    which produce straight DoclingDocument output.
    """

    def __init__(self, pipeline_options: ConvertPipelineOptions):
        super().__init__(pipeline_options)

    def _build_document(self, conv_res: ConversionResult) -> ConversionResult:
        backend = conv_res.input._backend
        if not isinstance(backend, DeclarativeDocumentBackend):
            raise RuntimeError(
                f"The selected backend {type(backend).__name__} for {conv_res.input.file} is not a declarative backend. "
                f"Can not convert this with simple pipeline. "
                f"Please check your format configuration on DocumentConverter."
            )
            # conv_res.status = ConversionStatus.FAILURE
            # return conv_res

        # Instead of running a page-level pipeline to build up the document structure,
        # the backend is expected to be of type DeclarativeDocumentBackend, which can output
        # a DoclingDocument straight.
        with TimeRecorder(conv_res, "doc_build", scope=ProfilingScope.DOCUMENT):
            conv_res.document = backend.convert()

        options = self.pipeline_options
        if options.keep_media:
            with TimeRecorder(conv_res, "media_convert", scope=ProfilingScope.DOCUMENT):
                self._process_media(conv_res, backend)
        return conv_res

    def _process_media(
        self, conv_res: ConversionResult, backend: DeclarativeDocumentBackend
    ) -> None:
        """Retain referenced media without running inference."""
        loaded: dict[str, bytes | None] = {}
        for track in list(conv_res.document.tracks):
            if (media := track_media(track)) is None:
                continue
            kind, ref = media
            location = media_location(ref)
            if location not in loaded:
                loaded[location] = self._load_media_file(conv_res, backend, location)
            if (data := loaded[location]) is not None:
                setattr(
                    track,
                    kind,
                    MediaRef.from_bytes(data, mimetype=ref.mimetype, uri=ref.uri),
                )

    def _load_media_file(
        self,
        conv_res: ConversionResult,
        backend: DeclarativeDocumentBackend,
        location: str,
    ) -> bytes | None:
        """Load one media file; return None when it is not loaded."""
        try:
            data = backend.load_media(location)
        except OperationNotAllowed as exc:
            # The fetch rules of the backend options decide this, as for images.
            _log.warning("Media file %s is not loaded: %s", location, exc)
            return None
        except Exception as exc:
            self._add_media_error(conv_res, location, f"cannot be loaded: {exc}")
            return None
        return data or None

    @staticmethod
    def _add_media_error(
        conv_res: ConversionResult, location: str, message: str
    ) -> None:
        _log.warning("Media file %s %s", location, message)
        conv_res.errors.append(
            ErrorItem(
                component_type=DoclingComponentType.PIPELINE,
                module_name=SimplePipeline.__name__,
                error_message=f"Media file {location} {message}",
            )
        )

    def _determine_status(self, conv_res: ConversionResult) -> ConversionStatus:
        # This is called only if the previous steps didn't raise.
        # Since we don't have anything else to evaluate, we can
        # safely return SUCCESS.
        return ConversionStatus.SUCCESS

    @classmethod
    def get_default_options(cls) -> ConvertPipelineOptions:
        return ConvertPipelineOptions()

    @classmethod
    def is_backend_supported(cls, backend: AbstractDocumentBackend):
        return isinstance(backend, DeclarativeDocumentBackend)
