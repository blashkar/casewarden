-- Handing a run to a person: a user who may see an open run (running, waiting for a person, or stopped) closes
-- it as `needs_human`, for example a run whose step keeps failing, or a draft an officer abandons. The move and
-- its audit row are one definer function, so the app never writes the event itself; the actor is the session's
-- user. A case can then start a new complaint run.

CREATE FUNCTION app.hand_run_to_person(run uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    WITH moved AS (
        UPDATE app.runs r SET status = 'needs_human', stop_code = NULL
        WHERE r.id = run AND r.status IN ('running', 'waiting', 'stopped')
          AND CASE WHEN r.case_id IS NULL THEN r.owner_id = app.current_user_id()
                   ELSE r.case_id = ANY (ARRAY(SELECT app.readable_cases())) END
        RETURNING r.id, r.case_id
    )
    INSERT INTO app.audit (actor, action, run_id, case_id, decision)
    SELECT app.current_user_id(), 'run_handed_to_person', m.id, m.case_id, 'by_request' FROM moved m
    RETURNING true
$$;

REVOKE ALL ON FUNCTION app.hand_run_to_person(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.hand_run_to_person(uuid) TO cw_app;
GRANT SELECT (id, case_id, owner_id, status), UPDATE (status, stop_code) ON app.runs TO cw_acl;
