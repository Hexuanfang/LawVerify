"""D3、D5、D7 共用主张语义和批准绑定。"""
from copy import deepcopy
import re


def canonical_claim(check):
    fields = ("check_id", "element_type", "statement", "speaker", "polarity", "modality",
              "stance", "anchors", "fields", "group_ids")
    semantics = {key: check.get(key) for key in fields}
    if check.get("manual_edit_id"):
        semantics["manual_edit_id"] = check["manual_edit_id"]
    return deepcopy(semantics)



def statement_role(quote):
    if re.search(r"假设|即便|即使|如果|如若|倘若", quote):
        return "HYPOTHETICAL"
    if re.search(r"本院认定|法院认定|裁判认定|仲裁庭认为|判决认定", quote):
        return "REPORTED_ADJUDICATION"
    if re.search(r"(?:原告|被告|对方|证人)(?:称|主张|辩称|表示|陈述)|据称", quote):
        return "REPORTED_PARTY_STATEMENT"
    if re.search(r"合同约定|约定支付|约定交付", quote):
        return "REPORTED_CONTRACT_TERM"
    if re.search(r"否认|并未|未支付|未交付|没有|不认可|不存在", quote):
        return "NEGATED_STATEMENT"
    return "PARTY_STATEMENT"
