-- Who writes which audit rows. The app writes only its own reads, as the user it acts for. Every other row is
-- written by a definer function or trigger: confirmed facts (the actor taken from the session), and the
-- dispatcher's held, failed and late-send rows (no actor). So no app connection can write a system event, or
-- one in another user's name.

DROP POLICY write_own ON app.audit;
CREATE POLICY write_own_reads ON app.audit FOR INSERT TO cw_app
    WITH CHECK (actor = app.current_user_id() AND action = 'read');

-- Confirmed facts are audited by their trigger, which now runs with the definer's rights, not the app's.
ALTER FUNCTION app.record_facts() SECURITY DEFINER;
