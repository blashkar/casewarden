-- Per-user rate limits on the calls that reach a model. One count per user and fixed window, kept here so that the
-- API and the MCP server, separate processes, share one budget per user. The user is the session's, never an
-- argument: the caller chooses only the limit it enforces.

CREATE TABLE app.rate_counts (
    user_id      uuid NOT NULL REFERENCES app.users (id) ON DELETE CASCADE,
    window_start timestamptz NOT NULL,
    calls        int NOT NULL CHECK (calls > 0),
    PRIMARY KEY (user_id, window_start)
);
-- No role but the definer function below reads or writes it.
ALTER TABLE app.rate_counts ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.rate_counts FORCE ROW LEVEL SECURITY;

-- Count one call for the session's user and say how long to wait: 0 when the call is within `per_window` calls in
-- the current window of `window_seconds`, otherwise the whole seconds until the window ends. One upsert, so
-- concurrent calls at the limit let exactly `per_window` through.
CREATE FUNCTION app.take_call(per_window int, window_seconds int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    who uuid := app.current_user_id();
    at timestamptz := clock_timestamp();
    start timestamptz;
    n int;
BEGIN
    IF per_window < 1 OR window_seconds < 1 THEN
        RAISE EXCEPTION 'a rate limit needs at least one call per window of at least one second'
            USING ERRCODE = 'check_violation';
    END IF;
    start := to_timestamp(floor(extract(epoch FROM at) / window_seconds) * window_seconds);
    INSERT INTO app.rate_counts AS r (user_id, window_start, calls) VALUES (who, start, 1)
        ON CONFLICT (user_id, window_start) DO UPDATE SET calls = r.calls + 1
        RETURNING r.calls INTO n;
    DELETE FROM app.rate_counts WHERE user_id = who AND window_start < start;
    IF n <= per_window THEN
        RETURN 0;
    END IF;
    RETURN greatest(1, ceil(extract(epoch FROM start + make_interval(secs => window_seconds) - at)))::int;
END $$;

REVOKE ALL ON FUNCTION app.take_call(int, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.take_call(int, int) TO cw_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.rate_counts TO cw_acl;
