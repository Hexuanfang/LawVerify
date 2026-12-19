"""混合解析使用的文字、数值与显式关键字段比较。"""

from collections import Counter
from difflib import SequenceMatcher
from decimal import Decimal, InvalidOperation
import re
import unicodedata

from .hybrid_regions import normalized

# 嵌在英文 OCR 乱码或型号中的单个数字不等于独立金额。显式账号、案号和主体
# 仍按完整标签值比较，表格标识列则在对应单元格进行整值核验。
NUMBER_PATTERN = re.compile(r"(?<![A-Za-z0-9])[-+]?\d+(?:[.,/:\-]\d+)*%?(?![A-Za-z0-9])")
IDENTITY_LABEL = re.compile(
    r"(?:账户名称|账户名|户名|账号|帐号|案号|姓名|收款方|付款方|原告|被告|档案编号|登记编号|汇总编号|材料编号|"
    r"票据编号|发票编号|凭证号|交易编号|文书编号|证据编号|"
    r"account\s+holder|account\s+no\.?|a/c\s+no\.?|acc\s+no\.?|"
    r"case\s+(?:number|no\.?)|document\s+(?:number|no\.?)|receipt\s+(?:number|no\.?)|"
    r"so\s+tai\s+khoan|chu\s+tai\s+khoan)\s*[:：]\s*", re.I
)

LABELED_VALUE = re.compile(
    r"(?<![A-Za-z])(?P<label>"
    r"total\s+(?:amt|amount)\s+payable|total\s+payable|amount\s+payable|grand\s+total|"
    r"paid\s+amount|opening\s+balance|closing\s+balance|rounding\s+adjustment|"
    r"价税合计|应付金额|实付金额|合计金额|期初余额|期末余额)"
    r"\s*[:：.]?\s*(?P<value>[+−-]?\d+(?:[.,/:\-]\d+)*)", re.I
)
LABELED_DATE=re.compile(r"(?<![A-Za-z])(?P<label>(?:(?:bill|invoice|receipt|transaction|payment|decision)\s+)?date|"
                       r"(?:办理|签发|文书|开票|交易|受理|登记|支付|确认)?日期)\s*[:：.]?\s*"
                       r"(?P<value>\d{4}年\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})",re.I)
LABELED_ID = re.compile(r"(?<![A-Za-z])(?P<label>案号|档案编号|登记编号|汇总编号|材料编号|票据编号|发票编号|凭证号|交易编号|文书编号|"
                        r"证据编号|账号|帐号|case\s+(?:number|no\.?)|document\s+(?:number|no\.?)|"
                        r"receipt\s+(?:number|no\.?)|account\s+(?:number|no\.?)|a/c\s+no\.?)\s*[:：]\s*"
                        r"(?P<value>[（(]\s*\d{4}\s*[）)][\u3400-\u9fffA-Za-z0-9-]{1,40}号|[A-Za-z0-9]+(?:[-_/][A-Za-z0-9]+)+|\d{4,})",re.I)


def decimal_value(value: str) -> Decimal | None:
    value = unicodedata.normalize("NFKC", value).strip().replace(" ", "").replace("−", "-")
    value = re.sub(r"^(?:[¥￥$€£]|VND|CNY|USD)", "", value, flags=re.I)
    if not re.fullmatch(r"[-+]?\d+(?:[,.]\d+)*", value):
        return None
    if "," in value and "." in value:
        sep = "," if value.rfind(",") > value.rfind(".") else "."
        value = value.replace("." if sep == "," else ",", "").replace(sep, ".")
    elif "," in value:
        value = value.replace(",", "") if re.fullmatch(r"[-+]?\d{1,3}(?:,\d{3})+", value) else value.replace(",", ".")
    elif value.count(".") > 1:
        if not re.fullmatch(r"[-+]?\d{1,3}(?:\.\d{3})+", value):
            return None
        value = value.replace(".", "")
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def numeric_key(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).replace("−", "-")
    # 日期、时间、带前导零的编号不能改写成金额。
    if re.fullmatch(r"\d{1,4}[/\-]\d{1,2}[/\-]\d{1,4}", value):
        return "date:" + "-".join(str(int(part)) for part in re.split(r"[/\-]", value))
    if re.fullmatch(r"0\d+", value):
        return "id:" + value
    suffix = "%" if value.endswith("%") else ""
    decimal = decimal_value(value.removesuffix("%"))
    return "number:" + str(decimal.normalize()) + suffix if decimal is not None else "raw:" + value


def numeric_tokens(text: str):
    return [(match.start(), match.end(), match.group(), numeric_key(match.group()))
            for match in NUMBER_PATTERN.finditer(unicodedata.normalize("NFKC", text).replace("−", "-"))]


def atoms(text: str) -> Counter:
    return Counter(token[3] for token in numeric_tokens(text))


def identity_values(text: str) -> dict[str, tuple[str, ...]]:
    result = {}
    for match in IDENTITY_LABEL.finditer(text):
        # 标签、分隔符及多个身份字段共同界定值范围。
        tail = text[match.end():match.end() + 80]
        next_label = IDENTITY_LABEL.search(tail)
        if next_label:
            tail = tail[:next_label.start()]
        value = re.split(r"[\n\t;；，,。]|\b(?:period|opening\s+balance|closing\s+balance)\b", tail, maxsplit=1, flags=re.I)[0].strip()
        if value:
            key = normalized(match.group().rstrip(":： "))
            result.setdefault(key, []).append(normalized(value))
    return {key: tuple(values) for key, values in result.items()}


def labeled_values(text: str) -> list[tuple[str,str,str,str]]:
    """显式标签、原件全文片段、原始值、规范化值。"""
    fields=[]
    for pattern,kind in ((LABELED_VALUE,"number"),(LABELED_DATE,"date"),(LABELED_ID,"id")):
        for match in pattern.finditer(text):
            value=match.group("value")
            if kind=="id":key="id:"+normalized(value)
            elif kind=="date" and "年" in value:key="date:"+"-".join(str(int(part)) for part in re.findall(r"\d+",value))
            else:key=numeric_key(value)
            fields.append((match.start(),(normalized(match.group("label")),match.group(),value,key)))
    return [field for _,field in sorted(fields)]


def formula_signature(text: str) -> str:
    """仅消除已知渲染语法，保留运算符、括号、上下标和数值。"""
    value=unicodedata.normalize("NFKC",text).replace("−","-").replace("×",r"\times").replace("÷",r"\div")
    value=re.sub(r"\\(?:left|right|displaystyle|,|;|!)|\\[()\[\]]|\$|\s+","",value)
    value=re.sub(r"\\(?:mathrm|text|mathbf)\{([A-Za-z0-9]+)\}",r"\1",value)
    return value


def text_similarity(left: str, right: str) -> float:
    a, b = normalized(left), normalized(right)
    if not a or not b:
        return float(a == b)
    return SequenceMatcher(None, a, b, autojunk=len(a) + len(b) > 5000).ratio()


def line_supported(text: str, candidate: str, *, threshold: float = .87) -> bool:
    """原始行可以横跨候选单元格，允许局部 OCR 字符差异但验证数字完整性。"""
    line, other = normalized(text), normalized(candidate)
    if not line:
        return True
    if not other:
        return False
    if atoms(text) - atoms(candidate):
        return False
    if line in other:
        return True
    if len(line) < 4:
        return False
    matcher = SequenceMatcher(None, line, other, autojunk=False)
    matches = [m for m in matcher.get_matching_blocks() if m.size]
    if not matches:
        return False
    span = matches[-1].b + matches[-1].size - matches[0].b
    return sum(m.size for m in matches) / len(line) >= threshold and span <= len(line) * 1.25 + 2
