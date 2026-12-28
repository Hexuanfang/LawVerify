CREATE TABLE IF NOT EXISTS ai_review_runs (
  id TEXT PRIMARY KEY,
  organization_id UUID NOT NULL,
  user_id UUID NOT NULL,
  membership_id TEXT NOT NULL,
  role TEXT NOT NULL,
  closed_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE ai_gateway_requests ADD COLUMN IF NOT EXISTS review_id TEXT REFERENCES ai_review_runs(id);
CREATE INDEX IF NOT EXISTS ai_gateway_requests_review_idx ON ai_gateway_requests(review_id, status);
CREATE INDEX IF NOT EXISTS ai_review_runs_expiry_idx ON ai_review_runs(updated_at) WHERE closed_at IS NULL;
