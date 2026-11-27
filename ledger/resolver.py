"""Grade predictions whose deadline has passed. Pure code, no LLM calls, so it costs nothing."""

from datetime import datetime, timedelta

from . import sources
from .config import UNRESOLVABLE_AFTER_HOURS


def _measure(p, deadline):
    src, metric = p["source"], p["metric"]
    if src == "hackernews":
        return sources.hn_value(p["subject_id"], metric)
    if src == "weather":
        return sources.weather_value(metric, deadline)
    if src == "github":
        return sources.github_value(p["subject_id"], metric)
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
            value = _measure(p, deadline)
        except Exception as e:
            stats["errors"] += 1
            print(f"  resolve error #{p['id']} {p['source']}: {type(e).__name__}: {e}")
            value = None

        if value is None:
            if now - deadline > timedelta(hours=UNRESOLVABLE_AFTER_HOURS):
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
