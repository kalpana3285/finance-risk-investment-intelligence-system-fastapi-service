-- Persist the validated synthesis sections for the research UI.
ALTER TABLE query_requests
    ADD COLUMN IF NOT EXISTS answer_content JSON;
