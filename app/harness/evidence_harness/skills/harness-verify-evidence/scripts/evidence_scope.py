"""兼容已有导入路径，业务实现由 F4 维护。"""
from importlib import import_module
import sys

sys.modules[__name__] = import_module("evidence_harness.skills.harness-event-identification.scripts.evidence_scope")
