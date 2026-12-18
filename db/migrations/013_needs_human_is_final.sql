-- A run handed to a person, by the workflow or by someone's choice, is closed like a finished or failed one:
-- nothing moves it again, whoever writes the row. A new run is started for the case instead.

CREATE OR REPLACE FUNCTION app.check_run_status() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('done', 'failed', 'needs_human') AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'run % is %; it cannot become %', OLD.id, OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
