"""兼容原交易记录导入路径。"""
from importlib import import_module

_package = __package__.rsplit(".", 1)[0] if __package__ else "harness.evidence_harness"
_records = import_module(f"{_package}.skills.harness-source-projection.scripts.payment_records")
PaymentRecord = _records.PaymentRecord
PAYMENT_SOURCE_KINDS = _records.PAYMENT_SOURCE_KINDS
payment_record = _records.payment_record
payment_records = _records.payment_records
