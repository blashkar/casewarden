-- A run whose step raised an error is `stopped`, with the step's error code: a short code, never content. It is
-- not finished: the step can be retried from the run's last checkpoint, which moves it back to `running`.

ALTER TABLE app.runs DROP CONSTRAINT runs_status_check;
ALTER TABLE app.runs ADD CONSTRAINT runs_status_check
    CHECK (status IN ('running', 'waiting', 'stopped', 'needs_human', 'done', 'failed'));
ALTER TABLE app.runs ADD COLUMN stop_code text CHECK (stop_code ~ '^[a-z_]{1,64}$');
ALTER TABLE app.runs ADD CONSTRAINT runs_stop_code_when_stopped CHECK ((status = 'stopped') = (stop_code IS NOT NULL));

GRANT UPDATE (stop_code) ON app.runs TO cw_app;
