"""Free public data sources. Each source has a snapshot (context for the model)
and a value lookup (used to grade predictions after their deadline)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import quote, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import GITHUB_TOKEN, LAT, LON, USER_AGENT, WEATHER_STATION

SESSION = requests.Session()
SESSION.headers["User-Agent"] = USER_AGENT
# Retry dropped connections (common right after the laptop wakes) and transient 5xx/429s.
_retry = Retry(total=4, connect=4, read=4, backoff_factor=1.5,
               status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET",))
SESSION.mount("https://", HTTPAdapter(max_retries=_retry))

# Which metrics the model may predict for each source.
METRICS = {
    "hackernews": ["score", "comments", "rank"],
    "weather": ["temp_f", "wind_mph"],
    "github": ["stars"],
    "wikipedia": ["daily_views"],
}


def _get(url, **kw):
    r = SESSION.get(url, timeout=20, **kw)
    r.raise_for_status()
    return r.json()


def utcnow():
    return datetime.now(timezone.utc)


def clear_caches():
    _hn_top_ids.cache_clear()
    _hn_item.cache_clear()


# ---------------------------------------------------------------- Hacker News

HN = "https://hacker-news.firebaseio.com/v0"


@lru_cache(maxsize=1)
def _hn_top_ids():
    return _get(f"{HN}/topstories.json")


@lru_cache(maxsize=1024)
def _hn_item(item_id):
    return _get(f"{HN}/item/{item_id}.json")


def hn_snapshot(n=30):
    ids = _hn_top_ids()[:n]
    with ThreadPoolExecutor(8) as pool:
        items = list(pool.map(_hn_item, ids))
    now = utcnow().timestamp()
    out = []
    for rank, it in enumerate(items, 1):
        if not it:
            continue
        out.append({
            "id": str(it["id"]),
            "rank": rank,
            "title": it.get("title", ""),
            "domain": urlparse(it.get("url", "")).netloc or "news.ycombinator.com",
            "score": it.get("score", 0),
            "comments": it.get("descendants", 0),
            "age_hours": round((now - it.get("time", now)) / 3600, 1),
        })
    return out


def hn_value(story_id, metric):
    if metric == "rank":
        ids = [str(i) for i in _hn_top_ids()]
        # Off the 500-story list counts as rank 999.
        return float(ids.index(story_id) + 1) if story_id in ids else 999.0
    it = _hn_item(int(story_id))
    if not it:
        return None
    return float(it.get("score", 0) if metric == "score" else it.get("descendants", 0))


# ---------------------------------------------------------------- Weather (NWS)

NWS = "https://api.weather.gov"
_NWS_HEADERS = {"Accept": "application/geo+json"}


def _c_to_f(c):
    return None if c is None else round(c * 9 / 5 + 32, 1)


def _kmh_to_mph(k):
    return None if k is None else round(k * 0.621371, 1)


@lru_cache(maxsize=1)
def _forecast_hourly_url():
    return _get(f"{NWS}/points/{LAT},{LON}", headers=_NWS_HEADERS)["properties"]["forecastHourly"]


def weather_snapshot(hours=24):
    obs = _get(f"{NWS}/stations/{WEATHER_STATION}/observations/latest", headers=_NWS_HEADERS)["properties"]
    fc = _get(_forecast_hourly_url(), headers=_NWS_HEADERS)["properties"]["periods"][:hours]
    return {
        "id": WEATHER_STATION,
        "station": f"{WEATHER_STATION} (Boston Logan)",
        "observed_at": obs.get("timestamp"),
        "temp_f": _c_to_f(obs["temperature"]["value"]),
        "wind_mph": _kmh_to_mph(obs["windSpeed"]["value"]),
        "conditions": obs.get("textDescription"),
        "official_hourly_forecast": [
            {
                "time": p["startTime"],
                "temp_f": p["temperature"],
                "wind": p.get("windSpeed"),
                "precip_chance": (p.get("probabilityOfPrecipitation") or {}).get("value"),
                "forecast": p.get("shortForecast"),
            }
            for p in fc
        ],
    }


def weather_value(metric, target: datetime):
    """Observation closest to the target time (within 45 minutes)."""
    start = (target - timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = (target + timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
    feats = _get(
        f"{NWS}/stations/{WEATHER_STATION}/observations",
        params={"start": start, "end": end},
        headers=_NWS_HEADERS,
    )["features"]
    best, best_gap = None, None
    for f in feats:
        p = f["properties"]
        raw = p["temperature"]["value"] if metric == "temp_f" else p["windSpeed"]["value"]
        if raw is None:
            continue
        gap = abs(datetime.fromisoformat(p["timestamp"]) - target)
        if best_gap is None or gap < best_gap:
            best, best_gap = raw, gap
    if best is None:
        return None
    return _c_to_f(best) if metric == "temp_f" else _kmh_to_mph(best)


# ---------------------------------------------------------------- GitHub

GH = "https://api.github.com"


def _gh_headers():
    h = {"Accept": "application/vnd.github+json"}
    if GITHUB_TOKEN:
        h["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return h


def github_snapshot(n=15, days=7):
    since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    data = _get(
        f"{GH}/search/repositories",
        params={"q": f"created:>{since}", "sort": "stars", "order": "desc", "per_page": n},
        headers=_gh_headers(),
    )
    now = utcnow()
    return [
        {
            "id": r["full_name"],
            "stars": r["stargazers_count"],
            "age_days": round((now - datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))).total_seconds() / 86400, 1),
            "language": r.get("language"),
            "description": (r.get("description") or "")[:140],
        }
        for r in data["items"]
    ]


def github_value(full_name, metric="stars"):
    return float(_get(f"{GH}/repos/{full_name}", headers=_gh_headers())["stargazers_count"])


# ---------------------------------------------------------------- Wikipedia

WM = "https://wikimedia.org/api/rest_v1/metrics/pageviews"
_SKIP = ("Main_Page", "Special:", "Wikipedia:", "File:", "Portal:", "Help:", "-")


def wiki_snapshot(n=20):
    """Top English Wikipedia articles for the most recent day with published data."""
    for back in (1, 2, 3):
        day = (utcnow() - timedelta(days=back)).date()
        try:
            data = _get(f"{WM}/top/en.wikipedia/all-access/{day:%Y/%m/%d}")
        except requests.HTTPError:
            continue
        arts = [a for a in data["items"][0]["articles"] if not a["article"].startswith(_SKIP)]
        return {
            "latest_day": day.isoformat(),
            "predict_for_day": (day + timedelta(days=1)).isoformat(),
            "articles": [
                {"id": a["article"], "rank": i, "views": a["views"]}
                for i, a in enumerate(arts[:n], 1)
            ],
        }
    raise RuntimeError("No Wikipedia pageview data in the last 3 days")


def wiki_value(article, day):
    d = day.strftime("%Y%m%d")
    try:
        data = _get(f"{WM}/per-article/en.wikipedia/all-access/user/{quote(article, safe='')}/daily/{d}00/{d}00")
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return None  # not published yet
        raise
    items = data.get("items") or []
    return float(items[0]["views"]) if items else None
