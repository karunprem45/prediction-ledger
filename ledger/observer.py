"""Record current HN and GitHub values every tick, so predictions are graded on the
value at their deadline rather than whenever the grader happens to run."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from . import sources

SNAPSHOT_MARKER = "Live snapshot:\n"
LOOKBACK_HOURS = 26  # longest horizon is 24h; replayed runs can be a little older


def snapshot_from_prompt(prompt):
    return json.loads(prompt.split(SNAPSHOT_MARKER, 1)[1])


def _subjects(conn, now):
    """HN story ids and GitHub repos that any recent run could have predicted on."""
    hn, gh = set(), set()
    since = (now - timedelta(hours=LOOKBACK_HOURS)).isoformat()
    for (prompt,) in conn.execute("SELECT prompt FROM runs WHERE prompt IS NOT NULL AND started_at >= ?", (since,)):
        snap = snapshot_from_prompt(prompt)
        hn.update(s["id"] for s in snap.get("hackernews", []))
        gh.update(r["id"] for r in snap.get("github", []))
    for src, sid in conn.execute("SELECT source, subject_id FROM predictions WHERE status='open'"):
        (hn if src == "hackernews" else gh if src == "github" else set()).add(sid)
    return hn, gh


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


def observe(conn):
    now = sources.utcnow()
    sources.clear_caches()
    hn, gh = _subjects(conn, now)
    rows = []

    top = _safe(sources._hn_top_ids)
    if top is not None:
        rank = {str(i): r for r, i in enumerate(top, 1)}
        with ThreadPoolExecutor(8) as pool:
            items = dict(zip(hn, pool.map(lambda s: _safe(sources._hn_item, int(s)), hn)))
        for sid, it in items.items():
            rows.append(("hackernews", sid, "rank", float(rank.get(sid, 999))))
            if it:
                rows.append(("hackernews", sid, "score", float(it.get("score", 0))))
                rows.append(("hackernews", sid, "comments", float(it.get("descendants", 0))))

    with ThreadPoolExecutor(8) as pool:
        stars = dict(zip(gh, pool.map(lambda r: _safe(sources.github_value, r), gh)))
    rows += [("github", repo, "stars", v) for repo, v in stars.items() if v is not None]

    ts = now.isoformat()
    conn.executemany("INSERT INTO observations (ts, source, subject_id, metric, value) VALUES (?, ?, ?, ?, ?)",
                     [(ts, *r) for r in rows])
    return {"hn": len(hn), "github": len(gh), "rows": len(rows)}


def value_at(conn, source, subject_id, metric, when, tolerance=timedelta(minutes=10)):
    """Observed value closest to `when`, or None if nothing was recorded within the tolerance."""
    lo, hi = (when - tolerance).isoformat(), (when + tolerance).isoformat()
    rows = conn.execute(
        "SELECT ts, value FROM observations WHERE source=? AND subject_id=? AND metric=? AND ts BETWEEN ? AND ?",
        (source, subject_id, metric, lo, hi),
    ).fetchall()
    if not rows:
        return None
    return min(rows, key=lambda r: abs(datetime.fromisoformat(r["ts"]) - when))["value"]
