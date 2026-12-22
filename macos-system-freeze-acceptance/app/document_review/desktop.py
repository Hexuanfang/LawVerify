"""从原生桌面宿主运行案卷核验。输入路径由宿主分配。"""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from desktop_backend.gateway import GatewayHTTPError

from .association import associate, authority_snapshot, build, get_json, json_bytes, put_json, source_catalog
from .docx import read_document
from .paragraph_marker import QwenParagraphMarker


PREPARATION_MODEL_THREADS = min(4, os.cpu_count() or 1)


class LocalParagraphMarker:
    def mark(self, report):
        blocks = [block for block in report["blocks"]
                  if block["kind"] != "heading" and not block["limitations"]]
        return {**report, "blocks": blocks, "paragraph_selection": {
            "model": None, "examined": len(blocks), "marked": len(blocks),
        }}


def build_empty(work, manifest, corpus):
    from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, initialize
    from retrieval.doclingrag.neural import Encoder, add_vectors, model_directory
    from retrieval.doclingrag.provenance import index_scope, store_provenance

    work.mkdir()
    with closing(sqlite3.connect(work / "index.sqlite")) as db, db:
        db.row_factory = sqlite3.Row
        initialize(db, version=STRUCTURED_INDEX_VERSION)
        add_vectors(db, Encoder(model_directory() / "e5", threads=PREPARATION_MODEL_THREADS))
        store_provenance(db, {key: manifest[key] for key in ("case_id", "snapshot_id")}, {})
        put_json(work / "build.json", {"files": 0, "fragments": 0, "scope": index_scope(db), "corpus": str(corpus)})


def report_phase(progress):
    def report(stage, done=0, total=0):
        if progress is not None:
            progress({"kind": "phase", "stage": stage, "done": done, "total": total})
    return report


def prepare_index(directory, progress=None, *, visual_cloud=True):
    manifest = directory / "manifest.json"
    corpus = directory / "materials"
    work = directory / "review"
    report = report_phase(progress)
    data = get_json(manifest)
    if data["documents"]:
        reused = directory / "reused-sources.json"
        excluded = directory / "excluded-pages.json"
        supplements = directory / "visual-supplements.json"
        build(corpus, manifest, work, 4, projected_sources=projected_sources(directory),
              reused_sources=get_json(reused) if reused.is_file() else None,
              excluded_pages=get_json(excluded) if excluded.is_file() else None,
              progress=report if progress is not None else None, model_threads=PREPARATION_MODEL_THREADS,
              visual_cloud=visual_cloud, visual_supplements=get_json(supplements) if supplements.is_file() else None)
    else:
        report("index_vectors")
        build_empty(work, data, corpus)


def prepare_document(directory, stage, policy, progress=None):
    import tomllib
    from .upstream import event_date, profile_for

    remote_marker = False
    approved = None
    policy_profile = {}
    if policy is not None:
        with policy.open("rb") as source:
            config = tomllib.load(source)
        remote_marker = config.get("case", {}).get("allow_model_transfer", False) is True
        service = config.get("service", {})
        if isinstance(service.get("review_profile"), str):
            profile = get_json(policy.parent / service["review_profile"])
            policy_profile = profile
            direction = profile.get("direction_review")
            if isinstance(direction, dict) and direction.get("approved") is True:
                approved = policy.parent / service["snapshot"]
    work = directory / "review"
    upstream_path = directory / "upstream.json"
    upstream = get_json(upstream_path) if upstream_path.is_file() else None
    procedure_path = directory / "procedure-sources.json"
    procedure_sources = get_json(procedure_path) if procedure_path.is_file() else None
    report = report_phase(progress)
    from desktop_backend.gateway import desktop_gateway
    if desktop_gateway() and not os.environ.get("LAWVERIFY_CLOUD_TOKEN"):
        remote_marker = False
    decomposition_path = directory / "decomposition-input.json"
    decomposition_context = (get_json(decomposition_path) if decomposition_path.is_file() else
                             (upstream or {}).get("decompositionContext", {}))
    legal = policy_profile.get("legal_egress") or {}
    if upstream is not None:
        selected_legal = upstream.get("confirmed", {}).get("legal") or {}
        if not isinstance(selected_legal, dict):
            selected_legal = {}
        online = upstream.get("online") is True
        if not policy_profile:
            legal = {"statutes": online and selected_legal.get("statutes") is True,
                     "guiding_cases": online and selected_legal.get("guidingCases") is True,
                     "external_case_numbers": selected_legal.get("externalCases", []) if online else []}
    decomposition_context = {**decomposition_context, "model_transfer_allowed": remote_marker,
                             "legal_permissions": legal}
    marker = (QwenParagraphMarker(os.environ.get("DOCUMENT_REVIEW_MODEL_BASE_URL", ""),
                                  os.environ.get("DOCUMENT_REVIEW_MODEL_TOKEN", ""),
                                  progress=(lambda done, total: report("paragraph_screening", done, total)) if progress is not None else None)
              if remote_marker else LocalParagraphMarker())
    batch_cache = directory / "claim-batch-cache.json"
    if remote_marker and batch_cache.is_file():
        from .claim_batches import ClaimBatchCache
        checkpoint = get_json(batch_cache)
        marker.claim_batch_cache = ClaimBatchCache(checkpoint["path"], marker.claim_cache_identity,
                                                   checkpoint.get("generation", 0), checkpoint.get("refresh_ids", []),
                                                   checkpoint.get("prior_paths", []), checkpoint.get("retry", False))
    procedure = {"track": "arbitration" if stage == "final_award" else "litigation", "stage": stage}
    if approved is not None:
        scope, documents = source_catalog(work / "index.sqlite")
        try:
            authority_snapshot(scope, documents, read_document(directory / "document.docx"), approved,
                               procedure_sources=procedure_sources)
        except (OSError, ValueError, KeyError, TypeError):
            # 错版的专项配置仍由运行阶段登记，普通核验使用当前生成的快照。
            approved = None
    previous = directory / "reusable-association.json"
    previous_association = get_json(previous) if previous.is_file() else None
    previous_d5 = directory / "reusable-decomposition.json"
    previous_reviewed = get_json(previous_d5) if previous_d5.is_file() else None
    rerank_cache = None
    rerank_cache_path = directory / "rerank-cache.json"
    if rerank_cache_path.is_file():
        from .rerank_cache import RerankBatchCache

        try:
            rerank_cache = RerankBatchCache(get_json(rerank_cache_path)["path"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    associate(work, directory / "document.docx", marker, procedure, approved=approved, top_k=None,
              event_date=event_date(upstream) if upstream else None,
              model_threads=PREPARATION_MODEL_THREADS,
              progress=report if progress is not None else None, upstream=upstream, procedure_sources=procedure_sources,
              previous_association=previous_association, decomposition_context=decomposition_context,
              previous_reviewed=previous_reviewed, rerank_cache=rerank_cache)
    associated = work / "associated"
    candidates = associated / "upstream-candidates.json"
    if upstream is not None and candidates.is_file():
        extracted = get_json(candidates)
        specialty_status = list(upstream.get("staleSpecialties", []))
        profile = profile_for(upstream, get_json(associated / "case.snapshot.json")["snapshot"], extracted,
                              get_json(associated / "review-plan.json"), get_json(associated / "case.catalog.json"),
                              online=upstream.get("online") is True, specialty_status=specialty_status)
        extracted["specialtyStatus"] = specialty_status
        extracted["managedPolicy"] = upstream.get("managedPolicy") is True
        if extracted["managedPolicy"]:
            for status in specialty_status:
                if status["state"] == "BOUND":
                    status.update(state="NEEDS_APPROVAL", reason="本案使用受管审批配置，页面专项需经该配置批准后执行")
        selected_specialties = {(row.get("kind"), row.get("checkId")) for row in specialty_status}
        specialty_status.extend({"id": row["id"], "kind": row["kind"], "label": row["label"], "checkId": row["checkId"], "state": "NOT_REQUESTED"}
                                for row in extracted.get("specialtyCandidates", []) if (row["kind"], row["checkId"]) not in selected_specialties)
        configured = profile.get("direction_review", {}).get("checks", {})
        extracted["approvedChecks"] = sorted(configured)
        requested = upstream.get("confirmed", {}).get("checks", {})
        if isinstance(requested, dict):
            extracted["unmappedApprovals"] = [key for key, value in requested.items() if isinstance(value, dict)
                                             and value.get("approved") is True and key not in configured]
        candidates.write_bytes(json_bytes(extracted))
        (directory / "review-profile.json").write_bytes(json_bytes(profile))


def prepare(directory, stage, policy, progress=None, *, visual_cloud=True):
    prepare_index(directory, progress, visual_cloud=visual_cloud)
    prepare_document(directory, stage, policy, progress)


def projected_sources(directory):
    from retrieval.doclingrag.evidence_v2 import Record
    from retrieval.doclingrag.index import Evidence

    projection = directory / "projected-materials.json"
    if not projection.is_file():
        return {}
    entries = {}
    for name, regions in get_json(projection).items():
        rows = []
        for region in regions:
            page = region["locator"].get("page", 0)
            paragraph = region["locator"].get("paragraph", 0)
            location = region.get("label") or (f"第 {page} 页" if page else f"第 {paragraph} 段" if paragraph else "桌面材料区域")
            position = f"{location} · {region['id']}"
            rows.append((Evidence(name, position, (page,) if page else (), region["text"]), Record(region["id"], "")))
        entries[name] = rows
    return entries


def finish(directory, config, progress=None, *, force_full=False, legal_source_cache=None, legacy_legal_source_cache=None):
    from .run_local import verify
    from .review import DESKTOP_BATCH_TIMEOUT, desktop_document_timeout

    work = directory / "review"
    previous_path = directory / "prior-review.json"
    previous = get_json(previous_path) if previous_path.is_file() and not force_full else None
    selection_path = directory / "claim-selection.json"
    claim_selection = get_json(selection_path) if selection_path.is_file() else None
    connections = get_json(work / "associated" / "connections.json")
    verify(work, config, DESKTOP_BATCH_TIMEOUT, None, bind_desktop_policy=config is not None, progress=progress,
           document_timeout=desktop_document_timeout(connections["blocks"]),
           previous=previous, dependency_output=work / "review-dependencies.json", force_full=force_full,
           legal_source_cache=legal_source_cache, legacy_legal_source_cache=legacy_legal_source_cache, claim_selection=claim_selection)
    result = get_json(work / "final.json")
    projected = directory / "projected-materials.json"
    if projected.is_file() and "coverage" in result:
        names = get_json(projected)
        if names:
            result["coverage"]["status"] = "PARTIAL"
            result["coverage"]["limitations"].extend({"reason": "MATERIAL_PROJECTION_USED", "material": name}
                                                       for name in names)
            if "case_review" in result:
                if result["case_review"]["status"] == "COMPLETE":
                    result["case_review"]["status"] = "PARTIAL"
                result["case_review"]["limitations"].extend({"reason": "MATERIAL_PROJECTION_USED", "material": name}
                                                             for name in names)
            if "claim_review" in result:
                if result["claim_review"]["status"] == "COMPLETE":
                    result["claim_review"]["status"] = "PARTIAL"
                result["claim_review"]["diagnostics"].append({"kind":"MATERIAL_PROJECTION_USED","reason":"MATERIAL_PROJECTION_USED","anchor_refs":[]})
    initial = {block["id"]: block["citations"]["evidence"] for block in connections["blocks"]}
    candidates = work / "associated" / "upstream-candidates.json"
    if candidates.is_file():
        result["specialty_configuration"] = get_json(candidates).get("specialtyStatus", [])
    return {**result, "initial_candidates": initial}


def main():
    os.environ["LAWVERIFY_DESKTOP_GATEWAY"] = "1"
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("parse", "prepare", "index", "associate", "finish"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--stage", choices=("first_instance", "second_instance", "final_award"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--supplement", action="store_true")
    parser.add_argument("--allow-visual-ocr", action="store_true")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--progress-file", type=Path)
    parser.add_argument("--force-full", action="store_true")
    parser.add_argument("--legal-source-cache", type=Path)
    parser.add_argument("--legacy-legal-source-cache", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "parse":
            from .desktop_parse import parse_material

            if args.progress_file is not None:
                with args.progress_file.open("ab", buffering=0) as stream:
                    result = parse_material(args.directory, args.sha256, supplement=args.supplement, cloud=args.allow_visual_ocr,
                                            progress=lambda done, total, phase: stream.write(
                                                (json.dumps([done, total, phase], separators=(",", ":")) + "\n").encode("utf-8")))
            else:
                result = parse_material(args.directory, args.sha256, supplement=args.supplement, cloud=args.allow_visual_ocr)
            sys.stdout.buffer.write(json_bytes(result))
        elif args.command in ("prepare", "index", "associate"):
            if args.command != "index" and args.stage is None:
                parser.error("prepare/associate requires --stage")
            action = (lambda progress: prepare_index(args.directory, progress, visual_cloud=args.allow_visual_ocr)) if args.command == "index" else (
                lambda progress: prepare(args.directory, args.stage, args.config, progress, visual_cloud=args.allow_visual_ocr)
                if args.command == "prepare" else prepare_document(args.directory, args.stage, args.config, progress))
            if args.progress:
                with (args.directory / "progress.jsonl").open("ab", buffering=0) as stream:
                    action(lambda event: stream.write(
                        (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")))
            else:
                action(None)
        else:
            if args.progress:
                with (args.directory / "progress.jsonl").open("ab", buffering=0) as stream:
                    result = finish(args.directory, args.config, lambda event: stream.write(
                        (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")),
                                    force_full=args.force_full, legal_source_cache=args.legal_source_cache,
                                    legacy_legal_source_cache=args.legacy_legal_source_cache)
            else:
                result = finish(args.directory, args.config, force_full=args.force_full,
                                legal_source_cache=args.legal_source_cache,
                                legacy_legal_source_cache=args.legacy_legal_source_cache)
            sys.stdout.buffer.write(json_bytes(result))
    except GatewayHTTPError as error:
        parser.exit(2, f"{error}\n{error.record()}\n")
    except (KeyError, ImportError, OSError, TypeError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"桌面核验失败（{type(error).__name__}）。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
