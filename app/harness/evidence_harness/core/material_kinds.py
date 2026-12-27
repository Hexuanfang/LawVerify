"""需要与普通原始证据隔离的当事人陈述类型。"""

import re
import unicodedata

PARTY_STATEMENT_KINDS = {
    "民事起诉状", "民事答辩状", "民事反诉状",
    "起诉状", "答辩状", "反诉状", "上诉状", "二审答辩状", "再审申请书",
    "仲裁申请书", "仲裁答辩书", "仲裁反请求申请书", "代理词", "代理意见",
    "答辩意见", "举证意见", "质证意见", "庭审举证质证意见表", "举证质证意见表",
    "证据清单", "证据目录",
}

# 机构规则仅作为专项来源加载，不能进入普通事实证据目录。
PROCEDURE_SOURCE_KINDS = PARTY_STATEMENT_KINDS | {"机构仲裁规则"}


def statement_path(path):
    name = unicodedata.normalize("NFKC", path.replace("\\", "/").rsplit("/", 1)[-1])
    # 明确的单份文书路径可为旧快照提供补充识别；合订材料必须按实际页范围判断。
    mixed = re.search(r"附件|相关材料|证据材料|合集|汇编|判决书|裁定书|裁决书", name)
    return not mixed and any(kind in name for kind in PARTY_STATEMENT_KINDS)
