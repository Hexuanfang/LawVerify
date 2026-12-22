from evidence_harness.legal.citation_policy import CitationPolicy
from evidence_harness.core.contracts import get_object, get_text, require
from evidence_harness.core.service_contracts import fields
from evidence_harness.legal.legal_egress import LegalEgress


class ReviewServices:
    def __init__(self, authority, catalog, profile=None, legal_sources=None, case_legal_results=None):
        self.authority = authority
        self.catalog = catalog
        self.profile = get_object(profile if profile is not None else {}, "INVALID_REVIEW_PROFILE")
        self.egress = LegalEgress.load(self.profile.get("legal_egress"))
        self.citation_policy = (CitationPolicy(authority, self.profile["citation_policy"])
                                if "citation_policy" in self.profile else None)
        self.legal_sources = legal_sources
        self.legal_query_scope = object()
        self.case_legal_results = case_legal_results
        self.case_context = None
        if "case_context" in self.profile:
            code = "INVALID_CASE_CONTEXT"
            context = fields(self.profile["case_context"], code, ("case", "scope"))
            values = fields(context["case"], code, (), ("type", "plaintiff", "defendant", "side", "court", "range", "document_type", "stage", "document_roles"))
            require(context["scope"] in ("full", "facts", "requests"), code)
            self.case_context = {"case": {key: get_text(value, code, 500) for key, value in values.items() if value != ""},
                                 "scope": context["scope"]}

    def profile_section(self, name):
        value = self.profile.get(name)
        return get_object(value, "INVALID_REVIEW_PROFILE") if value is not None else None

    def approved_excerpt(self, evidence_id):
        key = get_text(evidence_id, "INVALID_REVIEW_PROFILE", 160)
        evidence = self.catalog.initial.get(key)
        if evidence is None:
            return None
        scope = self.authority.materials.get(evidence.document.document_id)
        return evidence.public() if scope is not None and scope.document == evidence.document else None
