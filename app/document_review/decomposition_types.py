"""兼容已有导入路径，业务实现由 F2 维护。"""
from importlib import import_module
import sys

sys.modules[__name__] = import_module("harness.evidence_harness.skills.harness-document-coverage.scripts.decomposition_types")
