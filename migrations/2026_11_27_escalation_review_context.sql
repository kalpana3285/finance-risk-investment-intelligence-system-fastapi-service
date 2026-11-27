-- Preserve synthesis validation and quality details for specialist review.
ALTER TABLE escalations
    ADD COLUMN IF NOT EXISTS review_context JSON NOT NULL DEFAULT '{}'::json;
