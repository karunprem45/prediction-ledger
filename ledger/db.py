import sqlite3
from contextlib import contextmanager

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    model TEXT,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    cost_usd REAL DEFAULT 0,
    n_predictions INTEGER DEFAULT 0,
    n_rejected INTEGER DEFAULT 0,
    error TEXT
);

CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES runs(id),
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    subject_label TEXT,
    metric TEXT NOT NULL,
    operator TEXT NOT NULL,
    threshold REAL NOT NULL,
    baseline_value REAL,
    deadline TEXT NOT NULL,
    confidence REAL NOT NULL,
    rationale TEXT,
    status TEXT NOT NULL DEFAULT 'open',   -- open | resolved | unresolvable
    actual_value REAL,
    outcome INTEGER,                        -- 1 = claim came true, 0 = it didn't
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_pred_status_deadline ON predictions(status, deadline);

-- Point-in-time values for metrics that only exist "now" (HN, GitHub), so any
-- prediction can be graded on the value at its deadline, even if it arrives late.
CREATE TABLE IF NOT EXISTS observations (
    ts TEXT NOT NULL,
    source TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs ON observations(source, subject_id, metric, ts);

-- Hindsight experiment: saved run prompts replayed through the Batch API per arm.
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT UNIQUE NOT NULL,
    submitted_at TEXT NOT NULL,
    run_ids TEXT NOT NULL,          -- JSON list of run ids
    arms TEXT NOT NULL,             -- JSON list of arm names
    status TEXT NOT NULL DEFAULT 'in_progress',   -- in_progress | collected
    cost_usd REAL DEFAULT 0,
    n_predictions INTEGER DEFAULT 0,
    n_failed INTEGER DEFAULT 0
);
"""

_MIGRATIONS = {
    "runs": {"prompt": "TEXT"},  # exact model input, kept so runs can be replayed later
    "predictions": {"arm": "TEXT NOT NULL DEFAULT 'live'", "batch_id": "TEXT"},
    "batches": {"cost_by_arm": "TEXT"},  # JSON {arm: usd}
}


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for table, cols in _MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def total_spend(conn) -> float:
    live = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM runs").fetchone()[0]
    batch = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM batches").fetchone()[0]
    return live + batch
