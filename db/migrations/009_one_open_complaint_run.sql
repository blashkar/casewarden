-- A case has at most one open complaint run: running, waiting for a person, or stopped and retryable. Two open
-- runs would share the case's confirmed facts, so confirming them in one would void the other's letter. A run
-- that is done or handed to a person no longer counts.

CREATE UNIQUE INDEX runs_one_open_complaint ON app.runs (case_id)
    WHERE workflow = 'complaint' AND status IN ('running', 'waiting', 'stopped');
