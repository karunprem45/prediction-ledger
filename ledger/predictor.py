"""Ask Claude for short-horizon, machine-checkable predictions about live public data."""

import json
from datetime import datetime, timedelta, timezone

import anthropic

from . import sources
from .config import EFFORT, MODEL, PREDICTIONS_PER_RUN, PRICES

client = anthropic.Anthropic()

SYSTEM = """You are a forecaster whose every prediction is graded automatically against live public data.

Each prediction is a numeric claim: <metric of subject> <operator> <threshold>, measured exactly at the deadline.
- hackernews: score (points), comments, or rank on the front-page list (1 = top; dropped off the 500-story list = 999)
- weather: temp_f or wind_mph observed at Boston Logan (KBOS) closest to the deadline
- github: stars on the repo
- wikipedia: daily_views of the article (all-access, human users) on the day given as predict_for_day; horizon_hours is ignored for this source

Rules:
- subject_id must be copied exactly from the snapshot (story id, "KBOS", repo full name, or article title).
- horizon_hours is 1-24.
- confidence is your probability (0.01-0.99) that the claim comes TRUE. Be honestly calibrated: your claims will be scored with a Brier score and a calibration curve.
- Avoid trivial claims (e.g. "score >= current score"). Prefer thresholds where you are genuinely uncertain, and spread your confidences across the whole range rather than clustering near 0.5 or 0.9.
- Cover several sources. Keep each rationale to one sentence."""

SCHEMA = {
    "type": "object",
    "properties": {
        "predictions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "enum": list(sources.METRICS)},
                    "subject_id": {"type": "string"},
                    "metric": {"type": "string", "enum": sorted({m for ms in sources.METRICS.values() for m in ms})},
                    "operator": {"type": "string", "enum": [">=", "<="]},
                    "threshold": {"type": "number"},
                    "horizon_hours": {"type": "integer"},
                    "confidence": {"type": "number"},
                    "rationale": {"type": "string"},
                },
                "required": ["source", "subject_id", "metric", "operator", "threshold",
                             "horizon_hours", "confidence", "rationale"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["predictions"],
    "additionalProperties": False,
}


def gather_snapshot():
    snap, errors = {}, {}
    for name, fn in [("hackernews", sources.hn_snapshot), ("weather", sources.weather_snapshot),
                     ("github", sources.github_snapshot), ("wikipedia", sources.wiki_snapshot)]:
        try:
            snap[name] = fn()
        except Exception as e:  # one dead source shouldn't stop the run
            errors[name] = f"{type(e).__name__}: {e}"
    return snap, errors


def _cost(model, usage):
    p_in, p_out, p_cache = PRICES.get(model, PRICES[MODEL])
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return (usage.input_tokens * p_in + usage.output_tokens * p_out
            + cache_read * p_cache + cache_write * p_in * 1.25) / 1e6


def _lookup(snap, source, subject_id):
    """Return (label, baseline dict) if subject_id exists in the snapshot."""
    if source == "hackernews":
        for s in snap.get("hackernews", []):
            if s["id"] == subject_id:
                return s["title"], s
    elif source == "weather":
        w = snap.get("weather")
        if w and subject_id == w["id"]:
            return w["station"], w
    elif source == "github":
        for r in snap.get("github", []):
            if r["id"] == subject_id:
                return r["id"], r
    elif source == "wikipedia":
        for a in (snap.get("wikipedia") or {}).get("articles", []):
            if a["id"] == subject_id:
                return a["id"].replace("_", " "), {"daily_views": a["views"]}
    return None, None


def validate(raw, snap, now):
    """Turn model output into DB rows; drop anything ungradeable."""
    rows, rejected = [], []
    for p in raw:
        src, metric = p["source"], p["metric"]
        label, base = _lookup(snap, src, p["subject_id"])
        problem = None
        if metric not in sources.METRICS.get(src, []):
            problem = "metric not valid for source"
        elif label is None:
            problem = "subject_id not in snapshot"
        elif src != "wikipedia" and not 1 <= p["horizon_hours"] <= 24:
            problem = "horizon out of range"
        if problem:
            rejected.append({**p, "reason": problem})
            continue

        if src == "wikipedia":
            day = datetime.fromisoformat(snap["wikipedia"]["predict_for_day"]).replace(tzinfo=timezone.utc)
            deadline = day + timedelta(days=1)  # end of that UTC day
        else:
            deadline = now + timedelta(hours=p["horizon_hours"])

        rows.append({
            "source": src,
            "subject_id": p["subject_id"],
            "subject_label": label,
            "metric": metric,
            "operator": p["operator"],
            "threshold": float(p["threshold"]),
            "baseline_value": base.get(metric),
            "deadline": deadline.isoformat(),
            "confidence": min(max(float(p["confidence"]), 0.01), 0.99),
            "rationale": p["rationale"],
        })
    return rows, rejected


def predict(conn):
    now = sources.utcnow()
    sources.clear_caches()
    snap, source_errors = gather_snapshot()
    if not snap:
        raise RuntimeError(f"All sources failed: {source_errors}")

    user = (
        f"Current time (UTC): {now.isoformat(timespec='minutes')}\n"
        f"Make {PREDICTIONS_PER_RUN} predictions.\n\n"
        f"Live snapshot:\n{json.dumps(snap, separators=(',', ':'))}"
    )
    run_id = conn.execute("INSERT INTO runs (started_at, model, prompt) VALUES (?, ?, ?)",
                          (now.isoformat(), MODEL, user)).lastrowid
    conn.commit()

    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.APIError as e:
        conn.execute("UPDATE runs SET error=? WHERE id=?", (f"{type(e).__name__}: {e}", run_id))
        raise

    cost = _cost(resp.model, resp.usage)
    error = None
    rows, rejected = [], []
    if resp.stop_reason == "refusal":
        error = f"refusal: {getattr(resp.stop_details, 'category', None)}"
    elif resp.stop_reason == "max_tokens":
        error = "hit max_tokens"
    else:
        text = next(b.text for b in resp.content if b.type == "text")
        rows, rejected = validate(json.loads(text)["predictions"], snap, now)

    for r in rows:
        conn.execute(
            """INSERT INTO predictions (run_id, created_at, source, subject_id, subject_label, metric,
               operator, threshold, baseline_value, deadline, confidence, rationale)
               VALUES (:run_id, :created_at, :source, :subject_id, :subject_label, :metric,
               :operator, :threshold, :baseline_value, :deadline, :confidence, :rationale)""",
            {**r, "run_id": run_id, "created_at": now.isoformat()},
        )
    if source_errors:
        error = "; ".join(filter(None, [error, f"source errors: {source_errors}"]))
    conn.execute(
        """UPDATE runs SET model=?, input_tokens=?, output_tokens=?, cache_read_tokens=?,
           cache_write_tokens=?, cost_usd=?, n_predictions=?, n_rejected=?, error=? WHERE id=?""",
        (resp.model, resp.usage.input_tokens, resp.usage.output_tokens,
         getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
         getattr(resp.usage, "cache_creation_input_tokens", 0) or 0,
         cost, len(rows), len(rejected), error, run_id),
    )
    return {"run_id": run_id, "saved": len(rows), "rejected": rejected, "cost": cost, "error": error}
