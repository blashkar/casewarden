-- A draft quotes only policy versions in force on the date its facts state. The draft's other checks are
-- unchanged: no letter queued yet, facts confirmed, and the facts the writer rendered from still current.

CREATE OR REPLACE FUNCTION app.check_draft() RETURNS trigger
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
    IF EXISTS (
        SELECT 1 FROM app.documents x
        WHERE x.id = ANY (NEW.source_document_ids) AND x.kind = 'policy'
          AND NOT (x.valid_from <= NEW.facts_event_date
                   AND (x.valid_to IS NULL OR NEW.facts_event_date < x.valid_to))
    ) THEN
        RAISE EXCEPTION 'a quoted policy is not in force on the facts date' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

-- The check above runs as cw_acl, which may now also read when each document version is in force.
GRANT SELECT (valid_from, valid_to) ON app.documents TO cw_acl;
