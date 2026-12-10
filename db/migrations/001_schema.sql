-- casewarden schema. Applied by `casewarden-migrate` as cw_owner, after the roles exist.
-- Every table that holds document, complaint, draft or answer text has row-level security, FORCEd so
-- that the owner is bound too. The app role reads membership only through the definer functions.

CREATE SCHEMA app;

-- ---- people and groups (not readable by cw_app) ------------------------------------------------------------

CREATE TABLE app.users (
    id           uuid PRIMARY KEY,
    handle       text NOT NULL UNIQUE,
    display_name text NOT NULL,
    kind         text NOT NULL CHECK (kind IN ('staff', 'customer'))
);

CREATE TABLE app.groups (
    id   uuid PRIMARY KEY,
    name text NOT NULL UNIQUE
);

CREATE TABLE app.group_members (
    group_id uuid NOT NULL REFERENCES app.groups (id) ON DELETE CASCADE,
    user_id  uuid NOT NULL REFERENCES app.users (id) ON DELETE CASCADE,
    PRIMARY KEY (group_id, user_id)
);

-- ---- cases and documents --------------------------------------------------------------------------------

CREATE TABLE app.cases (
    id          uuid PRIMARY KEY,
    customer_id uuid NOT NULL REFERENCES app.users (id),
    opened_on   date NOT NULL
);

CREATE TABLE app.case_grants (
    case_id  uuid NOT NULL REFERENCES app.cases (id) ON DELETE CASCADE,
    group_id uuid NOT NULL REFERENCES app.groups (id) ON DELETE CASCADE,
    PRIMARY KEY (case_id, group_id)
);

CREATE TABLE app.documents (
    id               uuid PRIMARY KEY,
    kind             text NOT NULL CHECK (kind IN ('policy', 'call_notes', 'fraud_file', 'letter_template')),
    title            text NOT NULL,
    policy_key       text,
    case_id          uuid REFERENCES app.cases (id),
    valid_from       date NOT NULL,
    valid_to         date,
    customer_cleared boolean NOT NULL DEFAULT false,
    CHECK (valid_to IS NULL OR valid_to > valid_from),
    CHECK ((kind = 'policy') = (policy_key IS NOT NULL)),
    -- Two versions of one policy may not be in force on the same day.
    EXCLUDE USING gist (policy_key WITH =, daterange(valid_from, valid_to) WITH &&) WHERE (kind = 'policy')
);

CREATE TABLE app.document_grants (
    document_id uuid NOT NULL REFERENCES app.documents (id) ON DELETE CASCADE,
    group_id    uuid NOT NULL REFERENCES app.groups (id) ON DELETE CASCADE,
    PRIMARY KEY (document_id, group_id)
);

CREATE TABLE app.chunks (
    id          uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES app.documents (id) ON DELETE CASCADE,
    ord         int NOT NULL,
    text        text NOT NULL,
    tsv         tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
    embedding   vector(768) NOT NULL,
    embed_model text NOT NULL,
    UNIQUE (document_id, ord)
);
CREATE INDEX chunks_document ON app.chunks (document_id);
CREATE INDEX chunks_tsv ON app.chunks USING gin (tsv);

CREATE TABLE app.complaints (
    id                   uuid PRIMARY KEY,
    case_id              uuid NOT NULL REFERENCES app.cases (id),
    body                 text NOT NULL,
    received_on          date NOT NULL,
    confirmed_type       text CHECK (confirmed_type IN ('transfer_scam', 'account_fees', 'card_disputes', 'other')),
    confirmed_event_date date,
    -- Set by a trigger from the acting user and the clock, never by the caller (ADR-0007).
    confirmed_by         uuid REFERENCES app.users (id),
    confirmed_at         timestamptz,
    -- Incremented on every change, so a change and its revert (A -> B -> A) still differ from A.
    facts_version        int NOT NULL DEFAULT 0
);

-- ---- runs and their results ------------------------------------------------------------------------------

CREATE TABLE app.runs (
    id         uuid PRIMARY KEY,
    case_id    uuid REFERENCES app.cases (id),
    owner_id   uuid NOT NULL REFERENCES app.users (id),  -- for runs without a case (policy questions)
    thread_id  text NOT NULL UNIQUE,
    workflow   text NOT NULL CHECK (workflow IN ('complaint', 'policy_qa', 'policy_qa_agent')),
    status     text NOT NULL CHECK (status IN ('running', 'waiting', 'needs_human', 'done', 'failed')),
    started_by uuid NOT NULL REFERENCES app.users (id),
    assignee   uuid REFERENCES app.users (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, case_id)
);

-- Questions asked in policy_qa; state holds the id only.
CREATE TABLE app.questions (
    id      uuid PRIMARY KEY,
    run_id  uuid NOT NULL REFERENCES app.runs (id),
    user_id uuid NOT NULL REFERENCES app.users (id),
    body    text NOT NULL,
    as_of   date NOT NULL
);

CREATE TABLE app.answers (
    id                  uuid PRIMARY KEY,
    run_id              uuid NOT NULL REFERENCES app.runs (id),
    user_id             uuid NOT NULL REFERENCES app.users (id),
    attempt             int NOT NULL,
    abstained           boolean NOT NULL,
    body                text NOT NULL,
    claims              jsonb NOT NULL,
    source_document_ids uuid[] NOT NULL,
    UNIQUE (run_id, attempt)
);

-- Hex SHA-256 of a text's UTF-8 bytes. convert_to is only STABLE in general; the database is created with
-- UTF8 encoding and the target is fixed, so the result cannot change and IMMUTABLE is safe.
CREATE FUNCTION app.body_sha256(body text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$ SELECT encode(sha256(convert_to(body, 'UTF8')), 'hex') $$;

-- Foreign-key checks bypass RLS, so every link that carries a case_id is a composite key: a row in case A
-- can never point to a run, draft or approval of case B.
CREATE TABLE app.drafts (
    id                  uuid PRIMARY KEY,
    run_id              uuid NOT NULL,
    case_id             uuid NOT NULL REFERENCES app.cases (id),
    version             int NOT NULL,
    body                text NOT NULL,
    claims              jsonb NOT NULL,
    -- Computed by the database, so the stored hash always matches the body.
    sha256              text GENERATED ALWAYS AS (app.body_sha256(body)) STORED,
    author_id           uuid NOT NULL REFERENCES app.users (id),
    source_document_ids uuid[] NOT NULL CHECK (cardinality(source_document_ids) > 0),
    -- The confirmed facts the letter was rendered from, stated by the writer and checked at insert (ADR-0007).
    facts_type          text NOT NULL,
    facts_event_date    date NOT NULL,
    facts_version       int NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, version),
    UNIQUE (id, run_id, case_id),
    UNIQUE (id, case_id, sha256),
    FOREIGN KEY (run_id, case_id) REFERENCES app.runs (id, case_id)
);

CREATE TABLE app.approvals (
    id          uuid PRIMARY KEY,
    draft_id    uuid NOT NULL,
    case_id     uuid NOT NULL,
    sha256      text NOT NULL,
    approver_id uuid NOT NULL REFERENCES app.users (id),
    decision    text NOT NULL CHECK (decision IN ('approve', 'reject')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (draft_id, approver_id),
    FOREIGN KEY (draft_id, case_id, sha256) REFERENCES app.drafts (id, case_id, sha256)
);

CREATE TABLE app.outbox (
    id         uuid PRIMARY KEY,
    run_id     uuid NOT NULL,
    draft_id   uuid NOT NULL,
    case_id    uuid NOT NULL,
    status     text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sending', 'sent', 'held', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    claimed_at timestamptz,
    attempts   int NOT NULL DEFAULT 0,
    sent_at    timestamptz,
    CHECK ((status = 'sent') = (sent_at IS NOT NULL)),
    UNIQUE (run_id, draft_id),
    FOREIGN KEY (draft_id, run_id, case_id) REFERENCES app.drafts (id, run_id, case_id)
);

-- Results of nodes with effects, keyed so that a rerun of the node finds the stored row.
CREATE TABLE app.node_results (
    run_id  uuid NOT NULL REFERENCES app.runs (id),
    node    text NOT NULL,
    attempt int NOT NULL,
    result  jsonb NOT NULL,
    PRIMARY KEY (run_id, node, attempt)
);

CREATE TABLE app.audit (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    actor       uuid,
    action      text NOT NULL,
    run_id      uuid,
    case_id     uuid,
    document_id uuid,
    decision    text,
    channel     text CHECK (channel IN ('api', 'mcp'))  -- for 'read' rows: how the text left the service
);

-- ---- who is asking ------------------------------------------------------------------------------------------

-- The user and purpose are set per transaction with set_config(..., true). Missing or empty values raise,
-- so a forgotten SET LOCAL fails closed instead of reading as nobody or as anybody.
CREATE FUNCTION app.current_user_id() RETURNS uuid
LANGUAGE plpgsql STABLE AS $$
DECLARE v text := current_setting('app.user_id', true);
BEGIN
    IF v IS NULL OR v = '' THEN
        RAISE EXCEPTION 'app.user_id is not set' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN v::uuid;
END $$;

CREATE FUNCTION app.current_purpose() RETURNS text
LANGUAGE plpgsql STABLE AS $$
DECLARE v text := current_setting('app.purpose', true);
BEGIN
    IF v IS NULL OR v NOT IN ('internal', 'customer_letter') THEN
        RAISE EXCEPTION 'app.purpose is not set' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN v;
END $$;
