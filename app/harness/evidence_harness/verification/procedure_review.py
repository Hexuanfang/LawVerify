"""兼容已有导入路径，专业规则由 S2 维护。"""
from importlib import import_module
import sys

sys.modules[__name__] = import_module("evidence_harness.skills.harness-verify-document-consistency.scripts.procedure")
