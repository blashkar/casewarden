-- A letter the sender accepted after another dispatcher closed it (held it, or marked it failed once its own
-- attempts ran out) is recorded once per run: a repeated call, after a lost connection for example, writes
-- nothing more. A run sends at most one letter, so at most one such row exists for it.

CREATE UNIQUE INDEX audit_one_sent_after_revocation ON app.audit (run_id) WHERE action = 'sent_after_revocation';
-- Checking that index on insert reads these two columns, which carry ids and an action name only.
GRANT SELECT (run_id, action) ON app.audit TO cw_acl;

CREATE OR REPLACE FUNCTION app.record_sent_after_hold(letter uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    INSERT INTO app.audit (actor, action, run_id, case_id, decision)
    SELECT NULL, 'sent_after_revocation', o.run_id, o.case_id,
           CASE o.status WHEN 'held' THEN 'sent_after_hold' ELSE 'sent_after_failure' END
    FROM app.outbox o WHERE o.id = letter AND o.status IN ('held', 'failed')
    ON CONFLICT (run_id) WHERE action = 'sent_after_revocation' DO NOTHING
    RETURNING true
$$;

-- cw_acl bypasses row-level security, so a policy for it is never evaluated. The definer functions and triggers
-- that write audit rows as cw_acl are the control; this policy only looked like one.
DROP POLICY dispatch_audit ON app.audit;
