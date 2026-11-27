-- Retain only the selected portfolio ID for short-lived, scoped follow-up routing.
ALTER TABLE conversation_sessions
    ADD COLUMN IF NOT EXISTS active_portfolio_id INTEGER;
