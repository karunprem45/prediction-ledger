# Claude vs. Reality

An agent that makes short-horizon, machine-checkable predictions about live public data every 15 minutes, then grades itself against what actually happened.

**Live dashboard: [prediction-ledger.streamlit.app](https://prediction-ledger.streamlit.app/)** (data refreshes about hourly)

![Dashboard: headline metrics, calibration curve, accuracy by source, and most confident misses](docs/dashboard.png)

*Early snapshot: 82 live predictions (17 graded), plus the first hindsight batch across five model arms. Each arm has only a few graded predictions so far, so the arm ranking isn't meaningful yet.*

| Source | What it predicts | Graded against |
|---|---|---|
| Hacker News | score, comments, or front-page rank of a story | HN Firebase API |
| Boston weather | temperature / wind at Logan (KBOS) | NWS observations |
| GitHub | stars on new trending repos | GitHub REST API |
| Wikipedia | daily views of top articles | Wikimedia pageviews API |

Every prediction is a numeric claim (`metric operator threshold` at a deadline) with a stated probability, so grading is plain code: no LLM judge, no cost, and it keeps working after API credit runs out.

## How it works

1. **Snapshot**: pull live data from all four sources.
2. **Predict** (Claude Opus 5.5, structured JSON output): about 6 claims per run, each with a confidence and a 1–24h deadline. Claims about subjects that aren't in the snapshot are rejected.
3. **Grade** (every 5 min): measure each due claim and record whether it came true.
4. **Dashboard**: calibration curve, Brier score, accuracy by source, most confident misses.

A spend cap (`LEDGER_BUDGET_USD`, default $60) pauses predictions while grading continues.

## Run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
ant auth login                                  # or put ANTHROPIC_API_KEY in .env (gitignored)
.venv/bin/python run.py --once                  # one cycle
caffeinate -dims .venv/bin/python run.py | tee -a data/run.log   # loop; caffeinate keeps the Mac awake (not with the lid closed on battery)
.venv/bin/streamlit run dashboard.py
```

Optional: `GITHUB_TOKEN=$(gh auth token)` in `.env` for higher GitHub rate limits.

### Hosted dashboard

With `LEDGER_PUBLISH=1`, the loop exports the ledger to `public/*.csv` every hour and pushes it to GitHub. The same `dashboard.py` deployed on Streamlit Community Cloud reads those CSVs when there's no local database, and redeploys on each push.

| Setting (env or `.env`) | Default |
|---|---|
| `LEDGER_MODEL` | `claude-opus-5-5` |
| `LEDGER_EFFORT` | `medium` |
| `LEDGER_PREDICTIONS_PER_RUN` | `6` |
| `LEDGER_BUDGET_USD` | `60` |
| `LEDGER_TICK_SECONDS` / `LEDGER_PREDICT_EVERY` | `300` / `3` (grade every 5 min, predict every 15) |

After the credit runs out, `LEDGER_MODEL=claude-haiku-5-5` costs a few dollars a month, and `run.py --resolve` grades the remaining open predictions for free.

## Hindsight experiment: same inputs, different models

Every live run saves its exact prompt. With `LEDGER_HINDSIGHT=1`, the loop replays new runs every few hours (`LEDGER_HINDSIGHT_EVERY_HOURS`, default 3) through the Batch API (50% off) for each arm:

| Arm | Model | Effort |
|---|---|---|
| `live` | Claude Opus 5.5 | medium (the live agent) |
| `fable-high` | Claude Fable 5.2 | high |
| `opus-high` / `opus-low` | Claude Opus 5.5 | high / low |
| `sonnet-medium` | Claude Sonnet 5.5 | medium |
| `haiku-medium` | Claude Haiku 5.5 | medium |

Each arm sees only the snapshot that was live at the time, and every arm is graded against the same outcomes. The dashboard compares Brier score, accuracy, calibration and cost per run on the runs that every arm answered.

Hacker News and GitHub values only exist "now", so the loop logs them every 5 minutes and every prediction (live or replayed) is graded on the value observed closest to its deadline. If nothing was observed within 10 minutes of a deadline (e.g. the laptop was asleep), the prediction is marked unresolvable instead of being graded on a later, biased value.

## Metrics

- **Brier score**: mean of (confidence − outcome)². Always guessing 50% scores 0.25; lower is better.
- **Calibration**: within each 10% confidence bucket, how often claims came true. A well-calibrated forecaster sits on the diagonal.
