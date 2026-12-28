PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('organizer', 'student', 'expert')),
    salt TEXT NOT NULL,
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf TEXT NOT NULL,
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS contests (
    id INTEGER PRIMARY KEY,
    organizer_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    deadline TEXT NOT NULL,
    budget INTEGER NOT NULL CHECK (budget >= 0),
    published_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY,
    contest_id INTEGER NOT NULL REFERENCES contests(id),
    student_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount >= 0),
    status TEXT NOT NULL DEFAULT 'submitted'
        CHECK (status IN ('submitted', 'review', 'approved', 'rejected')),
    comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (contest_id, student_id)
);
CREATE TABLE IF NOT EXISTS status_events (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    actor_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL CHECK (status IN ('submitted', 'review', 'approved', 'rejected')),
    comment TEXT NOT NULL DEFAULT '',
    happened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS contest_review (
    contest_id INTEGER PRIMARY KEY REFERENCES contests(id),
    total_budget INTEGER NOT NULL CHECK(total_budget >= 0),
    evaluation TEXT NOT NULL DEFAULT 'expert' CHECK(evaluation IN ('expert','direct'))
);
CREATE TABLE IF NOT EXISTS expert_reviews (
    application_id INTEGER NOT NULL REFERENCES applications(id),
    expert_id INTEGER NOT NULL REFERENCES users(id),
    impact INTEGER CHECK(impact BETWEEN 0 AND 5),
    feasibility INTEGER CHECK(feasibility BETWEEN 0 AND 5),
    budget_score INTEGER CHECK(budget_score BETWEEN 0 AND 5),
    submitted_at TEXT,
    PRIMARY KEY (application_id, expert_id),
    CHECK ((submitted_at IS NULL AND impact IS NULL AND feasibility IS NULL AND budget_score IS NULL)
        OR (submitted_at IS NOT NULL AND impact IS NOT NULL AND feasibility IS NOT NULL AND budget_score IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS contest_reporting (
    contest_id INTEGER PRIMARY KEY REFERENCES contests(id),
    expenses_required INTEGER NOT NULL CHECK(expenses_required IN (0,1))
);
CREATE TABLE IF NOT EXISTS project_reports (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    result TEXT NOT NULL,
    expenses INTEGER CHECK(expenses >= 0),
    photo_type TEXT NOT NULL CHECK(photo_type IN ('image/jpeg','image/png')),
    photo BLOB NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','returned','accepted')),
    feedback TEXT NOT NULL DEFAULT '',
    submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS project_reports_by_application ON project_reports(application_id, id DESC);

CREATE TABLE IF NOT EXISTS finance_policy (
    contest_id INTEGER PRIMARY KEY REFERENCES contests(id),
    labor_limit INTEGER NOT NULL CHECK(labor_limit BETWEEN 0 AND 100)
);
CREATE TABLE IF NOT EXISTS budget_versions (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    state TEXT NOT NULL DEFAULT 'review' CHECK(state IN ('review','returned','approved')),
    note TEXT NOT NULL DEFAULT '',
    previous_scores TEXT,
    submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS budget_versions_application ON budget_versions(application_id,id DESC);
CREATE TABLE IF NOT EXISTS budget_items (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES budget_versions(id),
    category TEXT NOT NULL CHECK(category IN ('equipment','services','supplies','labor','other')),
    title TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    unit_price INTEGER NOT NULL CHECK(unit_price > 0),
    justification TEXT NOT NULL,
    source_url TEXT NOT NULL,
    reviewer_note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS expense_receipts (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES budget_items(id),
    amount INTEGER NOT NULL CHECK(amount > 0),
    document_type TEXT NOT NULL CHECK(document_type IN ('image/jpeg','image/png','application/pdf')),
    document BLOB NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','accepted','returned')),
    note TEXT NOT NULL DEFAULT '',
    submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS expense_receipts_item ON expense_receipts(item_id);
CREATE TABLE IF NOT EXISTS expense_receipt_links (
    receipt_id INTEGER PRIMARY KEY REFERENCES expense_receipts(id),
    url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS milestones (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    title TEXT NOT NULL,
    due TEXT NOT NULL,
    expected TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '',
    evidence_url TEXT NOT NULL DEFAULT '',
    submitted_at TEXT,
    accepted_at TEXT
);

CREATE TABLE IF NOT EXISTS grant_profiles (
    contest_id INTEGER PRIMARY KEY REFERENCES contests(id),
    track TEXT NOT NULL CHECK(track IN ('startup','social','travel')),
    finance_mode TEXT NOT NULL CHECK(finance_mode IN ('detailed','simple','none'))
);
CREATE TABLE IF NOT EXISTS grant_criteria (
    id INTEGER PRIMARY KEY,
    contest_id INTEGER NOT NULL REFERENCES contests(id),
    title TEXT NOT NULL,
    max_points INTEGER NOT NULL CHECK(max_points BETWEEN 1 AND 100)
);
CREATE TABLE IF NOT EXISTS coordinator_scores (
    application_id INTEGER NOT NULL REFERENCES applications(id),
    criterion_id INTEGER NOT NULL REFERENCES grant_criteria(id),
    points INTEGER NOT NULL CHECK(points >= 0),
    PRIMARY KEY (application_id, criterion_id)
);
CREATE TABLE IF NOT EXISTS application_drafts (
    contest_id INTEGER NOT NULL REFERENCES contests(id),
    student_id INTEGER NOT NULL REFERENCES users(id),
    content TEXT NOT NULL,
    PRIMARY KEY (contest_id, student_id)
);
CREATE TABLE IF NOT EXISTS budget_changes (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    version_id INTEGER NOT NULL REFERENCES budget_versions(id),
    proposal TEXT NOT NULL,
    reason TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','accepted','rejected')),
    feedback TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS pending_budget_change ON budget_changes(application_id) WHERE state='pending';
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY
);
