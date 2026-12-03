-- 0001_init: postings, scores, applications, events, source_runs.
--
-- Note on applications: it deliberately carries NO foreign key to postings,
-- and snapshots company/title. Application history must survive a posting
-- row being deleted, re-keyed, or re-normalized. specs.md: "never lose
-- application history".

CREATE TABLE postings (
    id                 TEXT PRIMARY KEY,
    source             TEXT NOT NULL,
    source_native_id   TEXT NOT NULL,
    dedupe_key         TEXT NOT NULL,
    title              TEXT NOT NULL,
    company            TEXT NOT NULL,
    company_key        TEXT NOT NULL,
    location           TEXT,
    remote             TEXT NOT NULL DEFAULT 'unknown',
    url                TEXT NOT NULL,
    description        TEXT,
    posted_at          TEXT,
    salary_min         REAL,
    salary_max         REAL,
    salary_currency    TEXT,
    salary_period      TEXT,
    salary_raw         TEXT,
    raw_hash           TEXT NOT NULL,
    raw_payload        TEXT NOT NULL DEFAULT '{}',
    source_token       TEXT,
    first_seen_at      TEXT NOT NULL,
    last_seen_at       TEXT NOT NULL,
    content_changed_at TEXT,
    times_seen         INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX idx_postings_dedupe  ON postings (dedupe_key);
CREATE INDEX idx_postings_company ON postings (company_key);
CREATE INDEX idx_postings_source  ON postings (source);
CREATE INDEX idx_postings_posted  ON postings (posted_at);

-- Rule rejections (kind='filter') and LLM fit scores (kind='fit') both land
-- here. Every rejection must carry a reason: a posting that disappears
-- without a logged reason is a bug, not a filter.
CREATE TABLE scores (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    posting_id        TEXT NOT NULL REFERENCES postings (id) ON DELETE CASCADE,
    kind              TEXT NOT NULL CHECK (kind IN ('filter', 'fit')),
    verdict           TEXT NOT NULL CHECK (verdict IN ('pass', 'reject', 'error')),
    score             REAL,
    rule              TEXT,
    reason            TEXT NOT NULL,
    detail            TEXT,
    profile_hash      TEXT,
    raw_hash_at_score TEXT,
    model             TEXT,
    created_at        TEXT NOT NULL
);

CREATE INDEX idx_scores_posting ON scores (posting_id);
CREATE INDEX idx_scores_kind    ON scores (kind, verdict);
CREATE INDEX idx_scores_cache   ON scores (posting_id, kind, raw_hash_at_score, profile_hash);

CREATE TABLE applications (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    posting_id    TEXT NOT NULL,
    company_key   TEXT NOT NULL,
    company       TEXT NOT NULL,
    title         TEXT NOT NULL,
    url           TEXT,
    status        TEXT NOT NULL,
    approved_at   TEXT,
    submitted_at  TEXT,
    material_dir  TEXT,
    cv_path       TEXT,
    letter_path   TEXT,
    destination   TEXT,
    notes         TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE INDEX idx_applications_company ON applications (company_key);
CREATE INDEX idx_applications_posting ON applications (posting_id);
CREATE INDEX idx_applications_status  ON applications (status);

-- Append-only audit trail.
CREATE TABLE events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    event       TEXT NOT NULL,
    payload     TEXT,
    created_at  TEXT NOT NULL
);

CREATE INDEX idx_events_entity ON events (entity_type, entity_id);

-- One row per source per run. A source that fails must leave evidence.
CREATE TABLE source_runs (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id             TEXT NOT NULL,
    source             TEXT NOT NULL,
    source_token       TEXT,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    status             TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    records_fetched    INTEGER NOT NULL DEFAULT 0,
    postings_new       INTEGER NOT NULL DEFAULT 0,
    postings_updated   INTEGER NOT NULL DEFAULT 0,
    postings_unchanged INTEGER NOT NULL DEFAULT 0,
    error_kind         TEXT,
    error_message      TEXT
);

CREATE INDEX idx_source_runs_run ON source_runs (run_id);
