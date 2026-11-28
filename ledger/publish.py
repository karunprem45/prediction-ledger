"""Export the ledger to CSV in public/ and push it to GitHub so the hosted dashboard can read it."""

import csv
import subprocess

from .config import PUBLIC_DIR, ROOT

PRED_COLS = ["id", "run_id", "created_at", "source", "subject_id", "subject_label", "metric", "operator",
             "threshold", "baseline_value", "deadline", "confidence", "rationale", "status",
             "actual_value", "outcome", "resolved_at", "arm"]
BATCH_COLS = ["id", "batch_id", "submitted_at", "run_ids", "arms", "status", "cost_usd", "cost_by_arm", "n_predictions", "n_failed"]
# Prompts are left out: they're large and only needed locally for replay.
RUN_COLS = ["id", "started_at", "model", "input_tokens", "output_tokens", "cost_usd",
            "n_predictions", "n_rejected", "error"]


def export(conn):
    PUBLIC_DIR.mkdir(exist_ok=True)
    for name, table, cols in [("predictions.csv", "predictions", PRED_COLS), ("runs.csv", "runs", RUN_COLS),
                              ("batches.csv", "batches", BATCH_COLS)]:
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY id").fetchall()
        with open(PUBLIC_DIR / name, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows(rows)


def _git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def push():
    """Commit public/ if it changed and push. Returns a short status string."""
    _git("add", "public")
    if _git("diff", "--cached", "--quiet", "--", "public").returncode == 0:
        return "no data changes"
    c = _git("commit", "-m", "Update ledger data", "--", "public")
    if c.returncode != 0:
        return f"commit failed: {c.stderr.strip()[:200]}"
    p = _git("push", "--quiet")
    if p.returncode != 0:
        return f"push failed: {p.stderr.strip()[:200]}"
    return "pushed"
