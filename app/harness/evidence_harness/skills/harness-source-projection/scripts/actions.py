"""原件投影与来源角色。"""
from .source_scope import _statement_evidence as source_role
from .projection import project
from .calculation_inputs import _field_anchor as field, _checked_line as line


ACTIONS = {"field": field, "line": line, "source_role": source_role, "project": project}
