"""兼容已有导入路径，业务实现由 F9 维护。"""
from importlib import import_module
import sys

sys.modules[__name__] = import_module("harness.evidence_harness.skills.harness-independent-audit.scripts.claim_results")
