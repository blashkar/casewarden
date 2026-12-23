-- Browser sessions, kept on the server so that logging out ends a session everywhere it was copied, and so that an
-- idle or too-old session ends whatever the cookie says (docs/adr/0014). The web server holds no database password:
-- it reaches these rows through the agent service, as the signed-in user, so every function below acts for the
-- transaction's user only and the caller never names one.
--
-- Only a SHA-256 hash of each session id is stored: the id is 256 random bits, so reading this table yields no
-- cookie that works.

CREATE TABLE app.web_sessions (
    id_hash    bytea PRIMARY KEY CHECK (octet_length(id_hash) = 32),
    user_id    uuid NOT NULL REFERENCES app.users (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen  timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > created_at)
);
CREATE INDEX web_sessions_user ON app.web_sessions (user_id);
-- No role but the definer functions below reads or writes it.
ALTER TABLE app.web_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.web_sessions FORCE ROW LEVEL SECURITY;

-- A new session for the transaction's user, ending at the absolute lifetime. The user's sessions that have already
-- ended are removed on the way.
CREATE FUNCTION app.start_web_session(id_hash bytea, lifetime_seconds int) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    who uuid := app.current_user_id();
BEGIN
    IF lifetime_seconds < 1 THEN
        RAISE EXCEPTION 'a session needs a lifetime' USING ERRCODE = 'check_violation';
    END IF;
    DELETE FROM app.web_sessions s WHERE s.user_id = who AND s.expires_at <= now();
    INSERT INTO app.web_sessions (id_hash, user_id, expires_at)
        VALUES (start_web_session.id_hash, who, now() + make_interval(secs => lifetime_seconds));
END $$;

-- Whether the session is the transaction's user's and still live: within its absolute lifetime and used within the
-- idle timeout. A live session's last use becomes now; an ended one is removed.
CREATE FUNCTION app.touch_web_session(id_hash bytea, idle_seconds int) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    who uuid := app.current_user_id();
BEGIN
    UPDATE app.web_sessions s SET last_seen = now()
        WHERE s.id_hash = touch_web_session.id_hash AND s.user_id = who
          AND s.expires_at > now() AND s.last_seen > now() - make_interval(secs => idle_seconds);
    IF FOUND THEN
        RETURN true;
    END IF;
    DELETE FROM app.web_sessions s WHERE s.id_hash = touch_web_session.id_hash AND s.user_id = who;
    RETURN false;
END $$;

-- Ends one of the transaction's user's sessions (logging out).
CREATE FUNCTION app.end_web_session(id_hash bytea) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DELETE FROM app.web_sessions s WHERE s.id_hash = end_web_session.id_hash AND s.user_id = app.current_user_id();
$$;

-- Ends every session of the transaction's user (logging out everywhere); returns how many there were.
CREATE FUNCTION app.end_all_web_sessions() RETURNS int
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    WITH gone AS (DELETE FROM app.web_sessions s WHERE s.user_id = app.current_user_id() RETURNING 1)
    SELECT count(*)::int FROM gone;
$$;

REVOKE ALL ON FUNCTION app.start_web_session(bytea, int) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.touch_web_session(bytea, int) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.end_web_session(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.end_all_web_sessions() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.start_web_session(bytea, int) TO cw_app;
GRANT EXECUTE ON FUNCTION app.touch_web_session(bytea, int) TO cw_app;
GRANT EXECUTE ON FUNCTION app.end_web_session(bytea) TO cw_app;
GRANT EXECUTE ON FUNCTION app.end_all_web_sessions() TO cw_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.web_sessions TO cw_acl;
