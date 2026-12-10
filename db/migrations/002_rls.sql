-- Row-level security and the approval rules. Read with docs/adr/0001-permissions-in-the-database.md.
--
-- Membership is resolved by SECURITY DEFINER functions that `casewarden-migrate` hands to cw_acl after this
-- file runs: a NOLOGIN, BYPASSRLS role that can read only membership, grants and a few document and draft
-- columns. Policies call each function once per query (`= ANY (ARRAY(SELECT ...))` is planned as an InitPlan),
-- so access is read fresh at every statement: a grant removed during a pause is gone for the next query.

ALTER TABLE app.outbox ADD CONSTRAINT outbox_one_per_draft UNIQUE (draft_id);  -- I7
ALTER TABLE app.outbox ADD CONSTRAINT outbox_one_per_run UNIQUE (run_id);      -- one letter per run

-- ---- membership -----------------------------------------------------------------------------------------------

CREATE FUNCTION app.readable_documents() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT DISTINCT dg.document_id
    FROM app.document_grants dg
    JOIN app.group_members gm ON gm.group_id = dg.group_id
    WHERE gm.user_id = app.current_user_id()
$$;

CREATE FUNCTION app.customer_cleared_documents() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT d.id FROM app.documents d WHERE d.customer_cleared
$$;

CREATE FUNCTION app.readable_cases() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT DISTINCT cg.case_id
    FROM app.case_grants cg
    JOIN app.group_members gm ON gm.group_id = cg.group_id
    WHERE gm.user_id = app.current_user_id()
$$;

-- The caller's own handle, display name and groups; nothing about anyone else.
CREATE FUNCTION app.whoami() RETURNS TABLE (id uuid, handle text, display_name text, groups text[])
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT u.id, u.handle, u.display_name,
           coalesce(array_agg(g.name ORDER BY g.name) FILTER (WHERE g.name IS NOT NULL), '{}')
    FROM app.users u
    LEFT JOIN app.group_members gm ON gm.user_id = u.id
    LEFT JOIN app.groups g ON g.id = gm.group_id
    WHERE u.id = app.current_user_id()
    GROUP BY u.id
$$;

-- The customer's name on a case the caller may read; NULL otherwise. Nothing else about the customer.
CREATE FUNCTION app.case_customer_name(the_case uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT u.display_name FROM app.cases c JOIN app.users u ON u.id = c.customer_id
    WHERE c.id = the_case AND the_case = ANY (ARRAY(SELECT app.readable_cases()))
$$;

-- A staff member's display name (who confirmed facts, who approved); never a customer's.
CREATE FUNCTION app.staff_name(who uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT u.display_name FROM app.users u WHERE u.id = who AND u.kind = 'staff'
$$;

CREATE FUNCTION app.in_group(group_name text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT EXISTS (
        SELECT 1 FROM app.group_members gm JOIN app.groups g ON g.id = gm.group_id
        WHERE gm.user_id = app.current_user_id() AND g.name = group_name)
$$;

-- ---- letter rules (I2, I4, I6, I7), enforced whatever the caller can see ------------------------------------
-- See docs/adr/0002-approval-is-final-once-queued.md. Every trigger that checks and then writes first takes a
-- transaction-scoped lock on the run, so drafting a new version, deciding, and enqueueing for one run never
-- check concurrently: under READ COMMITTED a check-then-insert is otherwise no guarantee. A run sends at most
-- one letter: the latest version, approved at its current hash by a manager who is not its author and who can
-- still read the case and every source, citing only documents still cleared for customers. Once queued, the
-- run is closed to new versions and decisions.

CREATE FUNCTION app.lock_run(run uuid) RETURNS void
LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS
$$ SELECT pg_advisory_xact_lock(hashtextextended('run:' || run::text, 0)) $$;

-- True when `who` can read `case_id` and every document in `sources` by current grants.
CREATE FUNCTION app.can_read_all(who uuid, case_id uuid, sources uuid[]) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM app.case_grants cg JOIN app.group_members gm ON gm.group_id = cg.group_id
                   WHERE cg.case_id = can_read_all.case_id AND gm.user_id = who)
       AND sources <@ ARRAY(SELECT dg.document_id FROM app.document_grants dg
                            JOIN app.group_members gm ON gm.group_id = dg.group_id WHERE gm.user_id = who)
$$;

-- What a letter to the customer of `letter_case` may quote (ADR-0006): at least one source, and every source a
-- cleared policy (no case) or a cleared document of that same case. Clearance is per case, not global: Jon's call
-- notes are cleared for Jon, never for Maria.
CREATE FUNCTION app.letter_sources_ok(letter_case uuid, sources uuid[]) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT cardinality(sources) > 0 AND NOT EXISTS (
        SELECT 1 FROM unnest(sources) AS s(id) LEFT JOIN app.documents x ON x.id = s.id
        WHERE x.id IS NULL OR NOT x.customer_cleared
           OR NOT ((x.kind = 'policy' AND x.case_id IS NULL) OR x.case_id = letter_case))
$$;

-- True when the draft may still go to its customer: its sources are still cleared for that case (ADR-0006) and
-- the case's confirmed facts are still the ones it was written from (ADR-0007). Re-checked at enqueue, claim and
-- body read.
CREATE FUNCTION app.letter_still_valid(draft uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT coalesce((
        SELECT app.letter_sources_ok(d.case_id, d.source_document_ids)
               AND (d.facts_type, d.facts_event_date, d.facts_version)
                   = (k.confirmed_type, k.confirmed_event_date, k.facts_version)
        FROM app.drafts d JOIN app.complaints k ON k.case_id = d.case_id
        WHERE d.id = draft), false)
$$;

CREATE FUNCTION app.is_manager(who uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM app.group_members gm JOIN app.groups g ON g.id = gm.group_id
                   WHERE gm.user_id = who AND g.name = 'managers')
$$;

-- A new draft version: the run has no queued letter yet, the case's facts are confirmed, and the facts the writer
-- rendered the letter from are still the current ones. They are compared, never copied: copying would record
-- facts the body was not built from if they changed while the model was writing.
CREATE FUNCTION app.check_draft() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE k record;
BEGIN
    PERFORM app.lock_run(NEW.run_id);
    IF EXISTS (SELECT 1 FROM app.outbox o WHERE o.run_id = NEW.run_id) THEN
        RAISE EXCEPTION 'run already has a queued letter' USING ERRCODE = 'check_violation';
    END IF;
    SELECT c.confirmed_type, c.confirmed_event_date, c.facts_version INTO k
    FROM app.complaints c WHERE c.case_id = NEW.case_id;
    IF k.confirmed_type IS NULL OR k.confirmed_event_date IS NULL THEN
        RAISE EXCEPTION 'the facts of this case are not confirmed' USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.facts_type, NEW.facts_event_date, NEW.facts_version)
       IS DISTINCT FROM (k.confirmed_type, k.confirmed_event_date, k.facts_version) THEN
        RAISE EXCEPTION 'facts changed while drafting' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

-- Confirming or changing the facts: who and when are taken from the session, never from the caller, and every
-- change is audited with the old and new values (an enum and a date; no complaint text).
CREATE FUNCTION app.record_facts() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE actor uuid := nullif(current_setting('app.user_id', true), '')::uuid;
BEGIN
    IF (NEW.confirmed_type, NEW.confirmed_event_date) IS NOT DISTINCT FROM
       (OLD.confirmed_type, OLD.confirmed_event_date) THEN
        NEW.confirmed_by := OLD.confirmed_by;
        NEW.confirmed_at := OLD.confirmed_at;
        NEW.facts_version := OLD.facts_version;
        RETURN NEW;
    END IF;
    NEW.confirmed_by := actor;
    NEW.confirmed_at := now();
    NEW.facts_version := OLD.facts_version + 1;
    INSERT INTO app.audit (actor, action, case_id, decision)
    VALUES (actor, 'facts_confirmed', NEW.case_id,
            coalesce(OLD.confirmed_type, '-') || ' ' || coalesce(OLD.confirmed_event_date::text, '-') || ' -> ' ||
            NEW.confirmed_type || ' ' || NEW.confirmed_event_date::text);
    RETURN NEW;
END $$;

CREATE TRIGGER complaints_facts BEFORE UPDATE ON app.complaints
    FOR EACH ROW EXECUTE FUNCTION app.record_facts();

CREATE TRIGGER drafts_check BEFORE INSERT ON app.drafts
    FOR EACH ROW EXECUTE FUNCTION app.check_draft();

-- A decision: on the run's latest version, before anything is queued, by a manager who is not the author.
CREATE FUNCTION app.check_approval() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE d record;
BEGIN
    SELECT dr.run_id, dr.version, dr.author_id INTO d FROM app.drafts dr WHERE dr.id = NEW.draft_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'draft not found' USING ERRCODE = 'foreign_key_violation';
    END IF;
    PERFORM app.lock_run(d.run_id);
    IF EXISTS (SELECT 1 FROM app.outbox o WHERE o.run_id = d.run_id) THEN
        RAISE EXCEPTION 'a letter for this run is already queued; its decision is final'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM app.drafts x WHERE x.run_id = d.run_id AND x.version > d.version) THEN
        RAISE EXCEPTION 'draft is superseded by a later version' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.approver_id = d.author_id THEN
        RAISE EXCEPTION 'the author may not approve their own draft' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT app.is_manager(NEW.approver_id) THEN
        RAISE EXCEPTION 'only managers approve letters' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER approvals_check BEFORE INSERT ON app.approvals
    FOR EACH ROW EXECUTE FUNCTION app.check_approval();

-- An outbox row, with everything re-checked now rather than trusted from when it was decided.
CREATE FUNCTION app.check_outbox() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE d record;
BEGIN
    PERFORM app.lock_run(NEW.run_id);
    SELECT dr.version, dr.author_id, dr.sha256, dr.case_id, dr.source_document_ids INTO d
    FROM app.drafts dr WHERE dr.id = NEW.draft_id;
    IF EXISTS (SELECT 1 FROM app.drafts x WHERE x.run_id = NEW.run_id AND x.version > d.version) THEN
        RAISE EXCEPTION 'draft is superseded by a later version' USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM app.approvals a WHERE a.draft_id = NEW.draft_id AND a.decision = 'reject')
       OR NOT EXISTS (
           SELECT 1 FROM app.approvals a
           WHERE a.draft_id = NEW.draft_id AND a.decision = 'approve' AND a.sha256 = d.sha256
             AND a.approver_id <> d.author_id AND app.is_manager(a.approver_id)
             AND app.can_read_all(a.approver_id, d.case_id, d.source_document_ids)) THEN
        RAISE EXCEPTION 'draft is not approved' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT app.letter_still_valid(NEW.draft_id) THEN
        RAISE EXCEPTION 'letter no longer valid: a source lost clearance or the facts changed' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER outbox_check BEFORE INSERT ON app.outbox
    FOR EACH ROW EXECUTE FUNCTION app.check_outbox();

-- The dispatcher's state machine (ADR-0002, "dispatch"): claim, then send, then mark.
--   queued  -> sending  only while every source is still cleared
--   queued  -> held     only when the letter is no longer valid (visible, audited, never sent)
--   sending -> sent | failed | held, or sending -> sending to retry a stale claim (same idempotency key)
-- Nothing leaves sent, held or failed.
-- How long a claim stays live. A second dispatcher may take over a claim only after it expires.
CREATE FUNCTION app.claim_lease() RETURNS interval
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$ SELECT interval '10 minutes' $$;

-- Bookkeeping (claimed_at, attempts, sent_at) is set here, never by the caller: a dispatcher cannot backdate a
-- claim to steal it, or reset its attempts.
CREATE FUNCTION app.check_outbox_status() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT ((OLD.status = 'queued' AND NEW.status IN ('sending', 'held'))
            OR (OLD.status = 'sending' AND NEW.status IN ('sending', 'sent', 'failed', 'held'))) THEN
        RAISE EXCEPTION 'letter cannot go from % to %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.status = 'sending' AND NEW.status = 'sending' AND OLD.claimed_at >= now() - app.claim_lease() THEN
        RAISE EXCEPTION 'letter is claimed by another dispatcher' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'sending' AND NOT app.letter_still_valid(NEW.draft_id) THEN
        RAISE EXCEPTION 'letter no longer valid: a source lost clearance or the facts changed' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'held' AND app.letter_still_valid(NEW.draft_id) THEN
        RAISE EXCEPTION 'only a letter with an uncleared source is held' USING ERRCODE = 'check_violation';
    END IF;
    NEW.claimed_at := OLD.claimed_at;
    NEW.attempts := OLD.attempts;
    NEW.sent_at := OLD.sent_at;
    IF NEW.status = 'sending' THEN
        NEW.claimed_at := now();
        NEW.attempts := OLD.attempts + 1;
    ELSIF NEW.status = 'sent' THEN
        NEW.sent_at := now();
        IF NOT app.letter_still_valid(NEW.draft_id) THEN
            -- Truthful: it already went out. Recorded so the late revocation is visible.
            INSERT INTO app.audit (actor, action, run_id, case_id, decision)
            VALUES (NULL, 'sent_after_revocation', NEW.run_id, NEW.case_id, 'no_longer_valid');
        END IF;
    ELSIF NEW.status = 'held' THEN
        INSERT INTO app.audit (actor, action, run_id, case_id, decision)
        VALUES (NULL, 'letter_held', NEW.run_id, NEW.case_id, 'no_longer_valid');
    ELSIF NEW.status = 'failed' THEN
        INSERT INTO app.audit (actor, action, run_id, case_id, decision)
        VALUES (NULL, 'letter_failed', NEW.run_id, NEW.case_id, 'gave_up_after_' || OLD.attempts || '_attempts');
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER outbox_status BEFORE UPDATE ON app.outbox
    FOR EACH ROW EXECUTE FUNCTION app.check_outbox_status();

-- Customers are never members of a group: every group grants staff content, and a customer sees their own
-- case only through letters sent to them. An admin mistake here would otherwise open staff data to a customer.
CREATE FUNCTION app.check_member() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT u.kind FROM app.users u WHERE u.id = NEW.user_id) = 'customer' THEN
        RAISE EXCEPTION 'customers cannot join staff groups' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER group_members_check BEFORE INSERT OR UPDATE ON app.group_members
    FOR EACH ROW EXECUTE FUNCTION app.check_member();

-- A user's kind cannot change to customer while they belong to a group.
CREATE FUNCTION app.check_user_kind() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.kind = 'customer' AND EXISTS (SELECT 1 FROM app.group_members gm WHERE gm.user_id = NEW.id) THEN
        RAISE EXCEPTION 'customers cannot join staff groups' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER users_kind_check BEFORE UPDATE OF kind ON app.users
    FOR EACH ROW EXECUTE FUNCTION app.check_user_kind();

-- Runs move forward only: a finished or failed run is never reopened.
CREATE FUNCTION app.check_run_status() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('done', 'failed') AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'run % is %; it cannot become %', OLD.id, OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER runs_status BEFORE UPDATE OF status ON app.runs
    FOR EACH ROW EXECUTE FUNCTION app.check_run_status();

-- ---- policies -------------------------------------------------------------------------------------------------

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['documents', 'chunks', 'cases', 'complaints', 'runs', 'questions', 'answers',
                             'drafts', 'approvals', 'outbox', 'node_results', 'audit']
    LOOP
        EXECUTE format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE app.%I FORCE ROW LEVEL SECURITY', t);
    END LOOP;
END $$;

CREATE POLICY read_granted ON app.documents FOR SELECT TO cw_app
    USING (id = ANY (ARRAY(SELECT app.readable_documents())));
CREATE POLICY purpose ON app.documents AS RESTRICTIVE FOR SELECT TO cw_app
    USING (app.current_purpose() = 'internal' OR id = ANY (ARRAY(SELECT app.customer_cleared_documents())));

CREATE POLICY read_granted ON app.chunks FOR SELECT TO cw_app
    USING (document_id = ANY (ARRAY(SELECT app.readable_documents())));
CREATE POLICY purpose ON app.chunks AS RESTRICTIVE FOR SELECT TO cw_app
    USING (app.current_purpose() = 'internal'
           OR document_id = ANY (ARRAY(SELECT app.customer_cleared_documents())));

CREATE POLICY read_case ON app.cases FOR SELECT TO cw_app
    USING (id = ANY (ARRAY(SELECT app.readable_cases())));

CREATE POLICY read_case ON app.complaints FOR SELECT TO cw_app
    USING (case_id = ANY (ARRAY(SELECT app.readable_cases())));
CREATE POLICY confirm_facts ON app.complaints FOR UPDATE TO cw_app
    USING (case_id = ANY (ARRAY(SELECT app.readable_cases())))
    WITH CHECK (case_id = ANY (ARRAY(SELECT app.readable_cases())));

-- Runs: a case run follows the case; a run without a case (a policy question) belongs to its owner.
CREATE POLICY read_run ON app.runs FOR SELECT TO cw_app
    USING (CASE WHEN case_id IS NULL THEN owner_id = app.current_user_id()
                ELSE case_id = ANY (ARRAY(SELECT app.readable_cases())) END);
CREATE POLICY start_run ON app.runs FOR INSERT TO cw_app
    WITH CHECK (started_by = app.current_user_id() AND owner_id = app.current_user_id()
                AND (case_id IS NULL OR case_id = ANY (ARRAY(SELECT app.readable_cases()))));
CREATE POLICY update_run ON app.runs FOR UPDATE TO cw_app
    USING (CASE WHEN case_id IS NULL THEN owner_id = app.current_user_id()
                ELSE case_id = ANY (ARRAY(SELECT app.readable_cases())) END)
    WITH CHECK (CASE WHEN case_id IS NULL THEN owner_id = app.current_user_id()
                     ELSE case_id = ANY (ARRAY(SELECT app.readable_cases())) END);

CREATE POLICY own_question ON app.questions FOR ALL TO cw_app
    USING (user_id = app.current_user_id())
    WITH CHECK (user_id = app.current_user_id() AND run_id IN (SELECT r.id FROM app.runs r));

-- An answer is readable by its asker, and only while they can read every source it used.
CREATE POLICY own_answer ON app.answers FOR ALL TO cw_app
    USING (user_id = app.current_user_id()
           AND source_document_ids <@ ARRAY(SELECT app.readable_documents()))
    WITH CHECK (user_id = app.current_user_id()
                AND source_document_ids <@ ARRAY(SELECT app.readable_documents())
                AND run_id IN (SELECT r.id FROM app.runs r));

-- I4: a draft needs its case and every source document; the table's CHECK refuses empty sources, which `<@`
-- would accept. Only the current user can be its author.
CREATE POLICY read_case_and_sources ON app.drafts FOR SELECT TO cw_app
    USING (case_id = ANY (ARRAY(SELECT app.readable_cases()))
           AND source_document_ids <@ ARRAY(SELECT app.readable_documents()));
-- Drafts are customer letters (I2): written under the letter purpose, citing only cleared documents.
CREATE POLICY write_own ON app.drafts FOR INSERT TO cw_app
    WITH CHECK (author_id = app.current_user_id()
                AND app.current_purpose() = 'customer_letter'
                AND case_id = ANY (ARRAY(SELECT app.readable_cases()))
                AND source_document_ids <@ ARRAY(SELECT app.readable_documents())
                AND app.letter_sources_ok(case_id, source_document_ids));

CREATE POLICY read_case ON app.approvals FOR SELECT TO cw_app
    USING (case_id = ANY (ARRAY(SELECT app.readable_cases())));
CREATE POLICY approve_own ON app.approvals FOR INSERT TO cw_app
    WITH CHECK (approver_id = app.current_user_id() AND case_id = ANY (ARRAY(SELECT app.readable_cases()))
                AND draft_id IN (SELECT d.id FROM app.drafts d));  -- the approver must be able to read it

CREATE POLICY read_case ON app.outbox FOR SELECT TO cw_app
    USING (case_id = ANY (ARRAY(SELECT app.readable_cases())));
CREATE POLICY enqueue ON app.outbox FOR INSERT TO cw_app
    WITH CHECK (case_id = ANY (ARRAY(SELECT app.readable_cases()))
                AND draft_id IN (SELECT d.id FROM app.drafts d));

CREATE POLICY read_run ON app.node_results FOR ALL TO cw_app
    USING (run_id IN (SELECT r.id FROM app.runs r));

-- The app writes audit rows as itself and reads none; cw_audit reads them all.
CREATE POLICY write_own ON app.audit FOR INSERT TO cw_app
    WITH CHECK (actor IS NULL OR actor = app.current_user_id());
CREATE POLICY read_all ON app.audit FOR SELECT TO cw_audit USING (true);

-- The dispatcher sees outbox rows (ids and status, no content) and may move them along the state machine in
-- check_outbox_status. It can read a letter's body only once it has claimed it (sending) and only while every
-- source is still cleared, so a revoked letter cannot even be read for sending.
CREATE POLICY dispatch_read ON app.outbox FOR SELECT TO cw_dispatch USING (true);
CREATE POLICY dispatch_move ON app.outbox FOR UPDATE TO cw_dispatch
    USING (status IN ('queued', 'sending'))
    WITH CHECK (status IN ('sending', 'sent', 'failed', 'held'));
CREATE POLICY dispatch ON app.drafts FOR SELECT TO cw_dispatch
    USING (id IN (SELECT o.draft_id FROM app.outbox o WHERE o.status = 'sending') AND app.letter_still_valid(id));
CREATE POLICY dispatch_audit ON app.audit FOR INSERT TO cw_acl
    WITH CHECK (action IN ('letter_held', 'sent_after_revocation', 'letter_failed'));

-- ---- privileges -----------------------------------------------------------------------------------------------

REVOKE ALL ON ALL TABLES IN SCHEMA app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;

GRANT USAGE ON SCHEMA app TO cw_app, cw_dispatch, cw_audit, cw_acl;
GRANT EXECUTE ON FUNCTION app.current_user_id(), app.current_purpose(), app.readable_documents(),
    app.customer_cleared_documents(), app.readable_cases(), app.whoami(), app.in_group(text),
    app.case_customer_name(uuid), app.staff_name(uuid) TO cw_app;
GRANT EXECUTE ON FUNCTION app.readable_cases() TO cw_acl;
GRANT EXECUTE ON FUNCTION app.current_user_id() TO cw_acl;
GRANT EXECUTE ON FUNCTION app.body_sha256(text) TO cw_app, cw_acl, cw_dispatch;
GRANT EXECUTE ON FUNCTION app.claim_lease() TO cw_acl, cw_dispatch;
GRANT EXECUTE ON FUNCTION app.lock_run(uuid), app.is_manager(uuid), app.can_read_all(uuid, uuid, uuid[]) TO cw_acl;
GRANT EXECUTE ON FUNCTION app.letter_still_valid(uuid) TO cw_dispatch, cw_acl;
GRANT EXECUTE ON FUNCTION app.letter_sources_ok(uuid, uuid[]) TO cw_app, cw_dispatch, cw_acl;

-- What the definer functions read, and nothing more.
GRANT SELECT ON app.group_members, app.document_grants, app.case_grants, app.users, app.groups TO cw_acl;
GRANT SELECT (id, customer_id) ON app.cases TO cw_acl;
GRANT SELECT (id, customer_cleared, kind, case_id) ON app.documents TO cw_acl;
GRANT SELECT (id, run_id, case_id, version, author_id, sha256, source_document_ids, facts_type, facts_event_date,
              facts_version) ON app.drafts TO cw_acl;
GRANT SELECT (case_id, confirmed_type, confirmed_event_date, facts_version) ON app.complaints TO cw_acl;
GRANT SELECT (draft_id, decision, sha256, approver_id) ON app.approvals TO cw_acl;
GRANT SELECT (draft_id, run_id) ON app.outbox TO cw_acl;

GRANT SELECT ON app.documents, app.chunks, app.cases TO cw_app;
GRANT SELECT, UPDATE (confirmed_type, confirmed_event_date) ON app.complaints TO cw_app;
GRANT SELECT, INSERT, UPDATE (status, assignee) ON app.runs TO cw_app;
GRANT SELECT, INSERT ON app.questions, app.answers, app.drafts, app.approvals, app.outbox, app.node_results
    TO cw_app;
GRANT INSERT ON app.audit TO cw_app;

GRANT SELECT, UPDATE (status) ON app.outbox TO cw_dispatch;
GRANT INSERT ON app.audit TO cw_acl;
GRANT SELECT ON app.drafts TO cw_dispatch;

GRANT SELECT ON app.audit TO cw_audit;
