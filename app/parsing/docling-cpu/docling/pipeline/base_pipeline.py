# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Callable, List, Optional

from docling_core.types.doc import (
    ContentLayer,
    DocItem,
    DoclingDocument,
    FormItem,
    KeyValueItem,
    NodeItem,
)

from docling.backend.abstract_backend import (
    AbstractDocumentBackend,
)
from docling.datamodel.base_models import (
    ConversionStatus,
    DoclingComponentType,
    ErrorItem,
    FailureCategory,
    Page,
)
from docling.datamodel.document import ConversionResult, InputDocument
from docling.datamodel.pipeline_options import (
    ConvertPipelineOptions,
    PipelineOptions,
)
from docling.datamodel.progress import (
    ENRICHMENT_STEP_LABELS,
    ConversionPhase,
    ProgressReporter,
)
from docling.datamodel.settings import settings
from docling.models.base_model import GenericEnrichmentModel
from docling.utils.profiling import ProfilingScope, TimeRecorder
from docling.utils.utils import chunkify

_log = logging.getLogger(__name__)


def get_expected_page_nos(conv_res: ConversionResult) -> list[int]:
    """The 1-based page numbers to convert, clipped to the requested page range."""
    start_page, end_page = conv_res.input.limits.page_range
    return list(
        range(
            max(1, start_page),
            min(conv_res.input.page_count, end_page) + 1,
        )
    )


class BasePipeline(ABC):
    def __init__(self, pipeline_options: PipelineOptions):
        self.pipeline_options = pipeline_options
        self.keep_images = False
        self.build_pipe: List[Callable] = []
        self.enrichment_pipe: List[GenericEnrichmentModel[Any]] = []

        self.artifacts_path: Optional[Path] = None
        if pipeline_options.artifacts_path is not None:
            self.artifacts_path = Path(pipeline_options.artifacts_path).expanduser()
        elif settings.artifacts_path is not None:
            self.artifacts_path = Path(settings.artifacts_path).expanduser()

        if self.artifacts_path is not None and not self.artifacts_path.is_dir():
            raise RuntimeError(
                f"The value of {self.artifacts_path=} is not valid. "
                "When defined, it must point to a folder containing all models required by the pipeline."
            )

    def execute(
        self,
        in_doc: InputDocument,
        raises_on_error: bool,
        progress: Optional[ProgressReporter] = None,
    ) -> ConversionResult:
        conv_res = ConversionResult(input=in_doc)
        if progress is not None:
            conv_res._progress = progress

        _log.info(f"Processing document {in_doc.file.name}")
        try:
            with TimeRecorder(
                conv_res, "pipeline_total", scope=ProfilingScope.DOCUMENT
            ):
                # These steps are building and assembling the structure of the
                # output DoclingDocument.
                conv_res._progress.phase_started(ConversionPhase.BUILD)
                conv_res = self._build_document(conv_res)
                conv_res._progress.phase_started(ConversionPhase.ASSEMBLE)
                conv_res = self._assemble_document(conv_res)
                # From this stage, all operations should rely only on conv_res.output
                conv_res._progress.phase_started(ConversionPhase.ENRICH)
                conv_res = self._enrich_document(conv_res)
                conv_res.status = self._determine_status(conv_res)
                # A document that completed but recorded errors is not a clean
                # success: never report SUCCESS while conv_res.errors is non-empty.
                if conv_res.status == ConversionStatus.SUCCESS and conv_res.errors:
                    conv_res.status = ConversionStatus.PARTIAL_SUCCESS
        except Exception as e:
            conv_res.status = ConversionStatus.FAILURE
            if not raises_on_error:
                error_item = ErrorItem(
                    component_type=DoclingComponentType.PIPELINE,
                    module_name=self.__class__.__name__,
                    error_message=str(e),
                )
                conv_res.errors.append(error_item)
            else:
                raise RuntimeError(f"Pipeline {self.__class__.__name__} failed") from e
        finally:
            self._unload(conv_res)
            # Do not keep the user callback alive (or unpicklable) in the result.
            conv_res._progress = ProgressReporter()

        return conv_res

    @staticmethod
    def _concatenate_page_documents(
        page_documents: list[tuple[int, DoclingDocument]],
    ) -> DoclingDocument:
        if not page_documents:
            return DoclingDocument(name="")

        document = DoclingDocument.concatenate(
            docs=[page_document for _, page_document in page_documents]
        )
        page_no_map = {
            current_page_no: requested_page_no
            for current_page_no, (requested_page_no, _) in zip(
                sorted(document.pages), page_documents
            )
        }
        document.pages = {
            page_no_map[page_no]: page_item
            for page_no, page_item in document.pages.items()
        }
        for page_no, page_item in document.pages.items():
            page_item.page_no = page_no
        for item, _level in document.iterate_items(
            traverse_pictures=True, included_content_layers=set(ContentLayer)
        ):
            if isinstance(item, DocItem):
                for provenance in item.prov:
                    provenance.page_no = page_no_map[provenance.page_no]
                if isinstance(item, (KeyValueItem, FormItem)):
                    for cell in item.graph.cells:
                        if cell.prov is not None:
                            cell.prov.page_no = page_no_map[cell.prov.page_no]
        return document

    @staticmethod
    def _release_page_resources(page: Page) -> None:
        if page._backend is not None:
            page._backend.unload()
            page._backend = None
        page._image_cache = {}
        page.parsed_page = None

    @abstractmethod
    def _build_document(self, conv_res: ConversionResult) -> ConversionResult:
        pass

    def _assemble_document(self, conv_res: ConversionResult) -> ConversionResult:
        return conv_res

    def _enrich_document(self, conv_res: ConversionResult) -> ConversionResult:
        if any(
            error.category == FailureCategory.TIMEOUT
            for error in getattr(conv_res, "errors", ())
        ):
            return conv_res

        def _prepare_elements(
            conv_res: ConversionResult, model: GenericEnrichmentModel[Any]
        ) -> Iterable[NodeItem]:
            for doc_element, _level in conv_res.document.iterate_items():
                prepared_element = model.prepare_element(
                    conv_res=conv_res, element=doc_element
                )
                if prepared_element is not None:
                    yield prepared_element

        progress = conv_res._progress
        with TimeRecorder(conv_res, "doc_enrich", scope=ProfilingScope.DOCUMENT):
            for model in self.enrichment_pipe:
                step = model.progress_step
                label = ENRICHMENT_STEP_LABELS.get(step, type(model).__name__)
                # Counted right before the step runs: a step may depend on the
                # output of an earlier one (chart extraction on classification).
                total_items = (
                    self._count_processable(conv_res, model) if progress.enabled else 0
                )
                completed_items = 0
                if total_items:
                    progress.enrichment_progress(step, label, 0, total_items)
                for element_batch in chunkify(
                    _prepare_elements(conv_res, model),
                    model.elements_batch_size,
                ):
                    for element in model(
                        doc=conv_res.document, element_batch=element_batch
                    ):  # Must exhaust!
                        pass
                    if total_items:
                        completed_items = min(
                            completed_items + len(element_batch), total_items
                        )
                        progress.enrichment_progress(
                            step, label, completed_items, total_items
                        )
                # Items the model could not prepare (e.g. no image) are skipped.
                if completed_items < total_items:
                    progress.enrichment_progress(step, label, total_items, total_items)

        return conv_res

    @staticmethod
    def _count_processable(
        conv_res: ConversionResult, model: GenericEnrichmentModel[Any]
    ) -> int:
        return sum(
            1
            for element, _level in conv_res.document.iterate_items()
            if model.is_processable(doc=conv_res.document, element=element)
        )

    @abstractmethod
    def _determine_status(self, conv_res: ConversionResult) -> ConversionStatus:
        pass

    def _unload(self, conv_res: ConversionResult):
        pass

    @classmethod
    @abstractmethod
    def get_default_options(cls) -> PipelineOptions:
        pass

    @classmethod
    @abstractmethod
    def is_backend_supported(cls, backend: AbstractDocumentBackend):
        pass


class ConvertPipeline(BasePipeline):
    """Native conversion only; embedded model enrichment has been retired."""

    def __init__(self, pipeline_options: ConvertPipelineOptions):
        super().__init__(pipeline_options)
        self.pipeline_options: ConvertPipelineOptions
        if (
            pipeline_options.do_picture_classification
            or pipeline_options.do_picture_description
            or pipeline_options.do_chart_extraction
            or pipeline_options.do_media_conversion
        ):
            raise ValueError(
                "Local visual and media inference is not available in the embedded native converter."
            )
