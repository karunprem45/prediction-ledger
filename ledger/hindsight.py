"""Hindsight experiment: replay each live run's exact prompt through other model/effort
settings ("arms") with the Batch API (50% off), then grade every arm against the same
reality. Each arm sees only the snapshot that was live at the time, so arms are compared
on identical inputs."""

import json
from datetime import datetime

from . import sources
from .config import ARMS, BUDGET_USD, PRICES
from .db import total_spend
from .observer import snapshot_from_prompt
from .predictor import SCHEMA, SYSTEM, client, validate

BATCH_DISCOUNT = 0.5
# Per-request cost (USD, after discount) measured on the first batches; used only to stay under budget.
EST_COST = {"claude-fable-5-2": 0.09, "claude-opus-5-5": 0.03, "claude-sonnet-5-5": 0.012, "claude-haiku-5-5": 0.001}


def _replayed(conn):
    """Set of (arm, run_id) pairs already submitted."""
    done = set()
    for run_ids, arms in conn.execute("SELECT run_ids, arms FROM batches"):
        done.update((a, r) for a in json.loads(arms) for r in json.loads(run_ids))
    return done


def submit(conn, max_runs=None):
    """Submit one batch covering every (arm, run) pair not yet replayed."""
    runs = conn.execute("SELECT id, prompt FROM runs WHERE prompt IS NOT NULL ORDER BY id").fetchall()
    done = _replayed(conn)
    todo = [(arm, r) for r in runs for arm in ARMS if (arm, r["id"]) not in done]
    if max_runs:
        keep = {r["id"] for r in runs[-max_runs:]}
        todo = [(a, r) for a, r in todo if r["id"] in keep]
    if not todo:
        return {"submitted": 0, "reason": "nothing new to replay"}

    est = sum(EST_COST.get(ARMS[a]["model"], 0.05) for a, _ in todo)
    remaining = BUDGET_USD - total_spend(conn)
    if est > remaining:
        return {"submitted": 0, "reason": f"estimated ${est:.2f} exceeds remaining budget ${remaining:.2f}"}

    requests = [{
        "custom_id": f"{arm}__{r['id']}",
        "params": {
            "model": ARMS[arm]["model"],
            "max_tokens": 16000,
            "system": SYSTEM,
            "messages": [{"role": "user", "content": r["prompt"]}],
            "output_config": {"effort": ARMS[arm]["effort"], "format": {"type": "json_schema", "schema": SCHEMA}},
        },
    } for arm, r in todo]
    batch = client.messages.batches.create(requests=requests)

    run_ids = sorted({r["id"] for _, r in todo})
    arms = sorted({a for a, _ in todo})
    conn.execute("INSERT INTO batches (batch_id, submitted_at, run_ids, arms) VALUES (?, ?, ?, ?)",
                 (batch.id, sources.utcnow().isoformat(), json.dumps(run_ids), json.dumps(arms)))
    return {"submitted": len(requests), "batch_id": batch.id, "runs": len(run_ids), "arms": arms, "est_cost": est}


def _cost(model, usage):
    p_in, p_out, p_cache = PRICES[model]
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return BATCH_DISCOUNT * (usage.input_tokens * p_in + usage.output_tokens * p_out
                             + cache_read * p_cache + cache_write * p_in * 1.25) / 1e6


def collect(conn):
    """Store results for any finished batch. Cheap to call every tick."""
    out = []
    for b in conn.execute("SELECT * FROM batches WHERE status='in_progress'").fetchall():
        status = client.messages.batches.retrieve(b["batch_id"])
        if status.processing_status != "ended":
            out.append({"batch_id": b["batch_id"], "status": status.processing_status,
                        "done": status.request_counts.succeeded + status.request_counts.errored})
            continue

        runs = {r["id"]: r for r in conn.execute(
            f"SELECT id, started_at, prompt FROM runs WHERE id IN ({','.join('?' * len(json.loads(b['run_ids'])))})",
            json.loads(b["run_ids"]))}
        cost, saved, failed, cost_by_arm = 0.0, 0, 0, {}
        for res in client.messages.batches.results(b["batch_id"]):
            arm, run_id = res.custom_id.rsplit("__", 1)
            run = runs[int(run_id)]
            if res.result.type != "succeeded":
                failed += 1
                continue
            msg = res.result.message
            c = _cost(ARMS[arm]["model"], msg.usage)
            cost += c
            cost_by_arm[arm] = cost_by_arm.get(arm, 0) + c
            if msg.stop_reason != "end_turn":
                failed += 1
                continue
            text = next(bl.text for bl in msg.content if bl.type == "text")
            made_at = datetime.fromisoformat(run["started_at"])
            rows, _ = validate(json.loads(text)["predictions"], snapshot_from_prompt(run["prompt"]), made_at)
            for row in rows:
                conn.execute(
                    """INSERT INTO predictions (run_id, created_at, source, subject_id, subject_label, metric,
                       operator, threshold, baseline_value, deadline, confidence, rationale, arm, batch_id)
                       VALUES (:run_id, :created_at, :source, :subject_id, :subject_label, :metric, :operator,
                       :threshold, :baseline_value, :deadline, :confidence, :rationale, :arm, :batch_id)""",
                    {**row, "run_id": run["id"], "created_at": run["started_at"], "arm": arm, "batch_id": b["batch_id"]},
                )
            saved += len(rows)
        conn.execute("UPDATE batches SET status='collected', cost_usd=?, cost_by_arm=?, n_predictions=?, n_failed=? "
                     "WHERE id=?", (cost, json.dumps(cost_by_arm), saved, failed, b["id"]))
        out.append({"batch_id": b["batch_id"], "status": "collected", "saved": saved, "failed": failed, "cost": cost})
    return out
