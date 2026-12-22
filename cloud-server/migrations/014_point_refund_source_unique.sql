-- 迁移前若存在历史重复退款，本索引创建失败并保留全部原始账务，待核查后重试。
CREATE UNIQUE INDEX IF NOT EXISTS idx_cloud_point_ledger_refund_source
  ON point_ledger_entries (related_entry_id)
  WHERE entry_type = 'refund' AND related_entry_id IS NOT NULL;

-- UUID 文本大小写等价，也约束升级前写入的请求编号。
CREATE UNIQUE INDEX IF NOT EXISTS idx_cloud_ai_gateway_request_id_normalized
  ON ai_gateway_requests (lower(id));
