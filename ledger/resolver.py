"""Grade predictions whose deadline has passed. Pure code, no LLM calls, so it costs nothing."""

from datetime import datetime, timedelta

from . import sources
from .config import UNRESOLVABLE_AFTER_HOURS
from .observer import value_at

# HN and GitHub values only exist "now", so they're graded from the observation log.
# If nothing was observed near the deadline (e.g. the laptop was asleep), the
# prediction is marked unresolvable rather than graded on a later, biased value.
OBSERVED = {"hackernews", "github"}
OBS_TOLERANCE = timedelta(minutes=10)


def _measure(conn, p, deadline):
    src, metric = p["source"], p["metric"]
    if src in OBSERVED:
        return value_at(conn, src, p["subject_id"], metric, deadline, OBS_TOLERANCE)
    if src == "weather":
        return sources.weather_value(metric, deadline)
    if src == "wikipedia":
        return sources.wiki_value(p["subject_id"], (deadline - timedelta(days=1)).date())
    raise ValueError(f"unknown source {src}")


def resolve(conn):
    now = sources.utcnow()
    sources.clear_caches()
    due = conn.execute(
        "SELECT * FROM predictions WHERE status='open' AND deadline <= ? ORDER BY deadline",
        (now.isoformat(),),
    ).fetchall()

    stats = {"due": len(due), "resolved": 0, "waiting": 0, "unresolvable": 0, "errors": 0}
    for p in due:
        deadline = datetime.fromisoformat(p["deadline"])
        try:
            value = _measure(conn, p, deadline)
        except Exception as e:
            stats["errors"] += 1
            print(f"  resolve error #{p['id']} {p['source']}: {type(e).__name__}: {e}")
            value = None

        if value is None:
            # Observed sources: once the tolerance window has passed, no observation will ever appear.
            gave_up = (p["source"] in OBSERVED and now - deadline > OBS_TOLERANCE) or \
                      now - deadline > timedelta(hours=UNRESOLVABLE_AFTER_HOURS)
            if gave_up:
                conn.execute("UPDATE predictions SET status='unresolvable', resolved_at=? WHERE id=?",
                             (now.isoformat(), p["id"]))
                stats["unresolvable"] += 1
            else:
                stats["waiting"] += 1
            continue

        came_true = value >= p["threshold"] if p["operator"] == ">=" else value <= p["threshold"]
        conn.execute(
            "UPDATE predictions SET status='resolved', actual_value=?, outcome=?, resolved_at=? WHERE id=?",
            (value, int(came_true), now.isoformat(), p["id"]),
        )
        stats["resolved"] += 1
    return stats
