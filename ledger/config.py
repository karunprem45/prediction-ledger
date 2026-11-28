import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Load KEY=VALUE lines from .env (gitignored) without overriding the real environment.
_env = ROOT / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
DATA_DIR = ROOT / "data"
DB_PATH = Path(os.environ.get("LEDGER_DB", DATA_DIR / "ledger.db"))
PUBLIC_DIR = ROOT / "public"  # CSV export committed to GitHub for the hosted dashboard

# Export + push public/ to GitHub every PUBLISH_EVERY_MINUTES when LEDGER_PUBLISH=1.
PUBLISH = os.environ.get("LEDGER_PUBLISH") == "1"
PUBLISH_EVERY_MINUTES = int(os.environ.get("LEDGER_PUBLISH_EVERY_MINUTES", "60"))

MODEL = os.environ.get("LEDGER_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("LEDGER_EFFORT", "medium")
PREDICTIONS_PER_RUN = int(os.environ.get("LEDGER_PREDICTIONS_PER_RUN", "6"))

# Stop making new predictions once this much has been spent (resolving is free and keeps going).
BUDGET_USD = float(os.environ.get("LEDGER_BUDGET_USD", "60"))

# Loop timing: resolve every tick, predict every PREDICT_EVERY ticks.
TICK_SECONDS = int(os.environ.get("LEDGER_TICK_SECONDS", "300"))
PREDICT_EVERY = int(os.environ.get("LEDGER_PREDICT_EVERY", "3"))

# Give up on a prediction if its value still can't be measured this long after the deadline.
UNRESOLVABLE_AFTER_HOURS = 72

# Boston
LAT, LON = 42.3601, -71.0589
WEATHER_STATION = "KBOS"

def _gh_cli_token():
    """Fall back to the GitHub CLI's login so observation polling isn't capped at 60 requests/hour."""
    import subprocess
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN") or _gh_cli_token()
USER_AGENT = "prediction-ledger/0.1 (personal research project)"

# Hindsight experiment arms. The live loop itself is arm "live" (MODEL at EFFORT).
ARMS = {
    "fable-high": {"model": "claude-fable-5-2", "effort": "high"},
    "opus-high": {"model": "claude-opus-5-5", "effort": "high"},
    "opus-low": {"model": "claude-opus-5-5", "effort": "low"},
    "sonnet-medium": {"model": "claude-sonnet-5-5", "effort": "medium"},
    "haiku-medium": {"model": "claude-haiku-5-5", "effort": "medium"},
}
# Submit a new hindsight batch this often when LEDGER_HINDSIGHT=1 (finished batches are collected every tick).
HINDSIGHT = os.environ.get("LEDGER_HINDSIGHT") == "1"
HINDSIGHT_EVERY_HOURS = float(os.environ.get("LEDGER_HINDSIGHT_EVERY_HOURS", "3"))

# $ per 1M tokens (input, output, cache read). Unknown models fall back to the MODEL price.
PRICES = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
