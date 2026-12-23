# ADR-0014: Browser sessions kept on the server

## Context

The browser session was a signed cookie, valid for eight hours on its own. Logging out deleted the cookie from
that browser, but a copy of it (from a shared machine, a stolen backup, a proxy log) kept working until it expired,
and nothing on the server knew a session existed. Idle sessions lived as long as active ones.

## Decision

- **A session is a row on the server.** The agent service keeps `app.web_sessions`: the user, `created_at`,
  `last_seen` and `expires_at`. The cookie is a signed reference to that row, naming the user and the session id.
  Its signature stops tampering; whether the session is live is the server's answer, asked on every request.
- **The id.** 256 bits from the operating system's CSPRNG (`secrets.token_urlsafe(32)`), issued by the agent service
  at sign-in and only then. Only its SHA-256 is stored, so reading the table yields no cookie that works.
- **Ending a session.** Logging out deletes the row, so every copy of the cookie stops working at once. "End all my
  sessions" deletes all of the user's rows. A session ends on the server after 30 minutes without use
  (`CW_SESSION_IDLE_MINUTES`) and 8 hours after sign-in whatever its use (`CW_SESSION_HOURS`); an ended row is
  removed when next presented, and a user's ended rows at their next sign-in.
- **No fixation.** The id is never taken from the browser. Signing in first ends any session the browser already
  holds, then takes a new id, so a session planted in a browser before its user signs in is dead by the time they
  have.
- **Where the rows live, and who can reach them.** The web server still holds no database password
  (`scripts/check-compose-secrets.sh`). It reaches sessions through four routes on the agent service: start, check,
  end, end all. Each is authenticated with the signed agent token for the user concerned, which only the web server
  can make (ADR-0013), and acts for that user only: a session id presented with another user's token is refused.
  The ids travel in request bodies, never in URLs. In the database, the table has forced row-level security and no
  grants: `cw_app` reaches it only through four definer functions that act for the transaction's user.
- **Unchanged.** Cookie flags (HttpOnly, SameSite=Strict, Secure outside the local stack), the CSRF posture, and the
  session cookie's own secret, audience and algorithm.

## Trade-off

The alternative was a minimal database role for the web server, with access to the sessions table only. It would
save one internal request per page, but it would put a database credential on the component that faces browsers,
which the design has so far kept free of one, and it would add a third route into the database to reason about.
Keeping sessions behind the agent service costs a request per page (a single indexed update) and makes an
unreachable agent service an error rather than a sign-out, which is right: without it the pages cannot work anyway.

## Consequences

- A copied cookie stops working when its owner signs out, ends all their sessions, goes idle or reaches eight hours.
- A run page left open while a step is under way refreshes itself, and each refresh is a use of the session: it
  keeps the session from going idle for as long as the page follows the step. That is bounded by the step (the
  page stops refreshing once it ends, within the step budget, ADR-0009) and by the session's eight-hour lifetime.
  Telling these refreshes apart from a person's own requests would need a second, non-extending check on the
  server for one page; the bound makes it not worth it.
- The web server still cannot read or write session rows except as the user its token names; a stolen web server
  can still mint tokens (ADR-0013) and so start sessions, as before.
- Tests: `services/agent/tests/test_sessions.py` (logging out ends a copy at once, a new id at every sign-in, a
  session only for its user, unknown ids refused, idle and absolute expiry on the server, use keeps a session alive,
  ending all of one user's sessions only, only a hash at rest, no direct table access, malformed ids and missing
  tokens refused); `apps/web/e2e/sessions.spec.ts` (a copied cookie in another browser stops working when its owner
  signs out; ending all sessions signs out another browser; signing in ends a planted session and issues a new one).
