-- A dispatcher whose claim outlived its lease while the sender was slow may find, after the sender accepted the
-- letter, that another dispatcher has held it. The letter went out all the same, so the dispatcher records it:
-- only for a held letter, as the same audit action as a letter sent after its clearance was withdrawn.

CREATE FUNCTION app.record_sent_after_hold(letter uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    INSERT INTO app.audit (actor, action, run_id, case_id, decision)
    SELECT NULL, 'sent_after_revocation', o.run_id, o.case_id, 'sent_after_hold'
    FROM app.outbox o WHERE o.id = letter AND o.status = 'held'
    RETURNING true
$$;

REVOKE ALL ON FUNCTION app.record_sent_after_hold(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.record_sent_after_hold(uuid) TO cw_dispatch;
GRANT SELECT (id, case_id, status) ON app.outbox TO cw_acl;
