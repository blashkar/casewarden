-- A run that is done or with a person takes no further approval and queues no letter, whoever writes the row:
-- the service never does, and the database refuses it too.

CREATE FUNCTION app.check_run_open() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE the_run uuid;
BEGIN
    IF TG_TABLE_NAME = 'outbox' THEN
        the_run := NEW.run_id;
    ELSE
        SELECT d.run_id INTO the_run FROM app.drafts d WHERE d.id = NEW.draft_id;
    END IF;
    IF EXISTS (SELECT 1 FROM app.runs r WHERE r.id = the_run AND r.status IN ('needs_human', 'done', 'failed')) THEN
        RAISE EXCEPTION 'the run is closed' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER approvals_run_open BEFORE INSERT ON app.approvals
    FOR EACH ROW EXECUTE FUNCTION app.check_run_open();
CREATE TRIGGER outbox_run_open BEFORE INSERT ON app.outbox
    FOR EACH ROW EXECUTE FUNCTION app.check_run_open();

-- The late-send record covers a letter another dispatcher held or marked failed, and is named for that. Same
-- body as before; the audit action and decisions are unchanged.
CREATE FUNCTION app.record_late_send(letter uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    INSERT INTO app.audit (actor, action, run_id, case_id, decision)
    SELECT NULL, 'sent_after_revocation', o.run_id, o.case_id,
           CASE o.status WHEN 'held' THEN 'sent_after_hold' ELSE 'sent_after_failure' END
    FROM app.outbox o WHERE o.id = letter AND o.status IN ('held', 'failed')
    ON CONFLICT (run_id) WHERE action = 'sent_after_revocation' DO NOTHING
    RETURNING true
$$;

REVOKE ALL ON FUNCTION app.record_late_send(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.record_late_send(uuid) TO cw_dispatch;
DROP FUNCTION app.record_sent_after_hold(uuid);
