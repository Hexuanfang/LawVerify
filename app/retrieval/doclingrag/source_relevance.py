"""根据原始材料的明确用途缩小不相关的召回范围。"""

import re
import unicodedata


AGENCY_FILE = re.compile(r"委托代理合同|委托代理协议|律师服务合同|法律服务合同|律师代理合同|授权委托书")
COURT_NOTICE_FILE = re.compile(r"诉讼风险提示书|司法公开告知书|诉讼权利义务告知书|应诉通知书|举证通知书|传票")
SUBSTANTIVE_QUERY = re.compile(r"投资|证券|股票|炒股|持仓|股价|止损|理财|合伙|出资|亏损|损失|盈利|"
                              r"资金|交易|转账|货款|借款|本金|利息|支付|付款|返还|赔偿|交付|验收|买卖|履行")
IDENTITY_QUERY = re.compile(r"身份证|联系电话|联系方式|住址|住所|出生|民族|身份|原告[:：]|被告[:：]|答辩人[:：]|案号|案由")
AGENCY_QUERY = re.compile(r"委托代理|委托律师|代理人|代理权限|代理事项|代理费|律师费|律师服务|法律服务|法律顾问|授权委托")
COURT_QUERY = re.compile(r"此致|受理法院|法院名称|管辖法院|审理法院|人民法院\s*$|应诉通知|举证通知|"
                         r"举证期限|送达|传票|开庭|诉讼风险|诉讼权利|诉讼义务|司法公开|权利义务|程序告知|诉讼费|案件受理费|保全费|执行费|缴费通知")


def disallowed_sources(db, query, source=None):
    """明确交易事实查询无需通用程序材料；明确程序、身份或代理事项仍可检索。"""
    query = unicodedata.normalize("NFKC", query)
    if source is not None or not SUBSTANTIVE_QUERY.search(query):
        return ()
    identity = bool(IDENTITY_QUERY.search(query))
    agency = identity or bool(AGENCY_QUERY.search(query))
    court = identity or bool(COURT_QUERY.search(query))
    if agency and court:
        return ()
    excluded = []
    for row in db.execute("SELECT DISTINCT source FROM evidence ORDER BY source"):
        path = row[0]
        name = unicodedata.normalize("NFKC", path.replace("\\", "/").rsplit("/", 1)[-1])
        if (not agency and AGENCY_FILE.search(name)) or (not court and COURT_NOTICE_FILE.search(name)):
            excluded.append(path)
    return tuple(excluded)
