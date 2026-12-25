-- Handing a run to a person takes the run's lock first, as an approval and a queued letter do (app.lock_run), so
-- at the database level a handoff and an approval or enqueue of the same run happen one after the other, never
-- interleaved: an approval or a letter for a run handed over meanwhile meets the closed run and is refused. Same
-- move and audit row as before (010_hand_run_to_person.sql).

CREATE OR REPLACE FUNCTION app.hand_run_to_person(run uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE moved boolean;
BEGIN
    PERFORM app.lock_run(run);
    WITH m AS (
        UPDATE app.runs r SET status = 'needs_human', stop_code = NULL
        WHERE r.id = run AND r.status IN ('running', 'waiting', 'stopped')
          AND CASE WHEN r.case_id IS NULL THEN r.owner_id = app.current_user_id()
                   ELSE r.case_id = ANY (ARRAY(SELECT app.readable_cases())) END
        RETURNING r.id, r.case_id
    ), audited AS (
        INSERT INTO app.audit (actor, action, run_id, case_id, decision)
        SELECT app.current_user_id(), 'run_handed_to_person', m.id, m.case_id, 'by_request' FROM m
        RETURNING true
    )
    SELECT EXISTS (SELECT 1 FROM audited) INTO moved;
    RETURN CASE WHEN moved THEN true END;  -- NULL when nothing moved, as before
END $$;

REVOKE ALL ON FUNCTION app.hand_run_to_person(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.hand_run_to_person(uuid) TO cw_app;
