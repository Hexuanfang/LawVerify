"""文书覆盖账本。"""
from .judgment import sections


def coverage(report, blocks, snapshot):
    from .coverage import make_inventory
    return make_inventory(report, blocks, snapshot)


def structure(report, scope, snapshot, procedure, documents, **options):
    from .decomposition import build_decomposition
    return build_decomposition(report, scope, snapshot, procedure, documents, **options)


def substance(text):
    from unicodedata import category
    return "".join(char for char in text if not char.isspace() and not category(char).startswith("P"))


ACTIONS = {"substance": substance, "sections": sections, "coverage": coverage, "structure": structure}
