-- A case has one complaint: the complaint workflow reads it, and confirming facts updates it, by case. A database
-- that already holds two complaints for one case is refused here, by name, before the constraint is added: decide
-- which one stands and remove the other first.
--
-- Migrations run as cw_owner, and app.complaints forces row-level security with no policy for it, so a query of
-- its rows sees none. The check lifts FORCE for its own query and restores it in the same transaction: if the
-- migration fails, the rollback restores it too. A later migration that checks table contents does the same.

ALTER TABLE app.complaints NO FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
    dup uuid;
BEGIN
    SELECT case_id INTO dup FROM app.complaints GROUP BY case_id HAVING count(*) > 1 LIMIT 1;
    IF dup IS NOT NULL THEN
        RAISE EXCEPTION 'case % has more than one complaint; keep one, then migrate again', dup;
    END IF;
END $$;

ALTER TABLE app.complaints FORCE ROW LEVEL SECURITY;

ALTER TABLE app.complaints ADD CONSTRAINT complaints_one_per_case UNIQUE (case_id);
