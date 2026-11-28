"""streamlit run dashboard.py"""

import json
import sqlite3

import altair as alt
import pandas as pd
import streamlit as st

from ledger.config import BUDGET_USD, DB_PATH, PUBLIC_DIR

st.set_page_config(page_title="Claude vs. Reality", layout="wide")
st.title("Claude vs. Reality")
st.caption("Short-horizon predictions about live public data, graded automatically against what actually happened.")


@st.cache_data(ttl=300)
def load():
    """Local SQLite when running next to the agent, otherwise the CSV export in public/ (hosted)."""
    if DB_PATH.exists():
        conn = sqlite3.connect(DB_PATH)
        tables = {t: pd.read_sql(f"SELECT * FROM {t}", conn) for t in ("predictions", "runs")}
        has_batches = conn.execute("SELECT 1 FROM sqlite_master WHERE name='batches'").fetchone()
        tables["batches"] = pd.read_sql("SELECT * FROM batches", conn) if has_batches else pd.DataFrame()
        return tables["predictions"], tables["runs"], tables["batches"], "live"
    p, r, b = (PUBLIC_DIR / f"{n}.csv" for n in ("predictions", "runs", "batches"))
    if p.exists() and r.exists():
        return pd.read_csv(p), pd.read_csv(r), (pd.read_csv(b) if b.exists() else pd.DataFrame()), "export"
    return None, None, None, None


all_preds, runs, batches, mode = load()
if all_preds is None:
    st.info("No data yet. Run `python run.py --once` first.")
    st.stop()
if mode == "export":
    updated = pd.to_datetime(runs.started_at, format="ISO8601", utc=True).max()
    st.caption(f"Data last published {updated:%Y-%m-%d %H:%M} UTC. The agent pushes new results about once an hour.")

if "arm" not in all_preds:
    all_preds["arm"] = "live"
for col in ("created_at", "deadline", "resolved_at"):
    # Timestamps mix with/without microseconds, so parse each as ISO 8601 individually.
    all_preds[col] = pd.to_datetime(all_preds[col], format="ISO8601", utc=True)
all_preds["brier"] = (all_preds.confidence - all_preds.outcome) ** 2
all_preds["hit"] = ((all_preds.confidence >= 0.5) == (all_preds.outcome == 1)).astype(int)

# Everything above the experiment section is the live agent only.
preds = all_preds[all_preds.arm == "live"].copy()
done = preds[preds.status == "resolved"].copy()

# ------------------------------------------------------------------ headline numbers
spent = runs.cost_usd.sum() + (batches.cost_usd.sum() if len(batches) else 0)
c = st.columns(6)
c[0].metric("Predictions", len(preds))
c[1].metric("Graded", len(done))
c[2].metric("Open", int((preds.status == "open").sum()))
if len(done):
    c[3].metric("Accuracy", f"{done.hit.mean():.0%}", help="Claim marked >=50% came true, or <50% didn't")
    c[4].metric("Brier score", f"{done.brier.mean():.3f}", help="Lower is better. Always saying 50% scores 0.250")
c[5].metric("Spend", f"${spent:.2f}", help=f"Budget cap ${BUDGET_USD:.0f}: {len(runs)} live runs plus hindsight batches")

if done.empty:
    st.info("Nothing graded yet. Predictions resolve 1 to 24 hours after they're made.")
else:
    # -------------------------------------------------------------- calibration
    left, right = st.columns([3, 2])
    with left:
        st.subheader("Calibration")
        st.caption("Each point is a confidence bucket. A perfectly calibrated forecaster sits on the diagonal.")
        done["bucket"] = (done.confidence * 10).clip(upper=9.999).astype(int) / 10 + 0.05
        cal = done.groupby("bucket").agg(observed=("outcome", "mean"), n=("outcome", "size")).reset_index()
        diag = alt.Chart(pd.DataFrame({"x": [0, 1], "y": [0, 1]})).mark_line(strokeDash=[4, 4], color="gray").encode(x="x", y="y")
        pts = alt.Chart(cal).mark_circle(color="#d97757").encode(
            x=alt.X("bucket", title="Stated confidence", scale=alt.Scale(domain=[0, 1])),
            y=alt.Y("observed", title="How often it came true", scale=alt.Scale(domain=[0, 1])),
            size=alt.Size("n", title="Predictions", scale=alt.Scale(range=[40, 600])),
            tooltip=["bucket", alt.Tooltip("observed", format=".0%"), "n"],
        )
        line = alt.Chart(cal).mark_line(color="#d97757").encode(x="bucket", y="observed")
        st.altair_chart((diag + line + pts).properties(height=380), width="stretch")

    with right:
        st.subheader("By source")
        by_src = done.groupby("source").agg(
            graded=("outcome", "size"),
            accuracy=("hit", "mean"),
            brier=("brier", "mean"),
            avg_confidence=("confidence", "mean"),
            came_true=("outcome", "mean"),
        ).reset_index()
        st.dataframe(
            by_src.style.format({"accuracy": "{:.0%}", "brier": "{:.3f}", "avg_confidence": "{:.0%}", "came_true": "{:.0%}"}),
            hide_index=True, width="stretch",
        )

    # -------------------------------------------------------------- over time
    st.subheader("Brier score over time")
    over = done.sort_values("resolved_at").copy()
    over["rolling_brier"] = over.brier.rolling(30, min_periods=5).mean()
    if over.resolved_at.max() - over.resolved_at.min() < pd.Timedelta(hours=1):
        st.caption("Shown once there is at least an hour of grading history.")
    else:
        st.altair_chart(
            alt.Chart(over.dropna(subset=["rolling_brier"])).mark_line(color="#d97757").encode(
                x=alt.X("resolved_at:T", title="Graded at"),
                y=alt.Y("rolling_brier", title="Rolling Brier (last 30)"),
            ).properties(height=220),
            width="stretch",
        )

    # -------------------------------------------------------------- worst misses
    st.subheader("Most confident misses")
    done["miss_conf"] = done.apply(lambda r: r.confidence if r.outcome == 0 else 1 - r.confidence, axis=1)
    misses = done[done.hit == 0].sort_values("miss_conf", ascending=False).head(10)
    st.dataframe(
        misses[["source", "subject_label", "metric", "operator", "threshold", "actual_value", "confidence", "rationale"]],
        hide_index=True, width="stretch",
    )

# ------------------------------------------------------------------ hindsight experiment
arms_present = sorted(set(all_preds.arm) - {"live"})
if arms_present:
    st.subheader("Experiment: same inputs, different models")
    st.caption(
        "Each live run's exact snapshot is replayed through other model and effort settings with the Batch API. "
        "Only runs that every arm has answered are compared, so all arms see identical inputs and are graded "
        "against the same outcomes."
    )
    # Runs answered by every arm (live included).
    per_arm_runs = all_preds.groupby("arm").run_id.agg(set)
    matched = set.intersection(*per_arm_runs.loc[["live", *arms_present]])
    cmp = all_preds[all_preds.run_id.isin(matched)]
    graded = cmp[cmp.status == "resolved"]

    cost = {}
    if len(batches) and "cost_by_arm" in batches:
        for js in batches.cost_by_arm.dropna():
            for arm, v in json.loads(js).items():
                cost[arm] = cost.get(arm, 0) + v
    live_cost = runs[runs.id.isin(matched)].cost_usd.sum()

    summary = graded.groupby("arm").agg(
        graded=("outcome", "size"), brier=("brier", "mean"), accuracy=("hit", "mean"),
        avg_confidence=("confidence", "mean"), came_true=("outcome", "mean"),
    ).reset_index()
    summary["unresolvable"] = summary.arm.map(cmp[cmp.status == "unresolvable"].groupby("arm").size()).fillna(0).astype(int)
    summary["cost_per_run"] = summary.arm.map(
        lambda a: (live_cost if a == "live" else cost.get(a, float("nan"))) / max(len(matched), 1))
    summary = summary.sort_values("brier")

    m = st.columns(3)
    m[0].metric("Runs compared", len(matched))
    m[1].metric("Arms", len(arms_present) + 1)
    m[2].metric("Graded predictions", len(graded))

    if graded.empty:
        st.info("Replayed predictions are waiting for their deadlines. Results appear here as they're graded.")
    else:
        fewest = int(summary.graded.min())
        if fewest < 30:
            st.warning(f"Early results: the smallest arm has only {fewest} graded prediction(s). "
                       "Differences between arms are mostly noise until each has about 30 or more.")
        left, right = st.columns([2, 3])
        with left:
            bars = alt.Chart(summary).mark_bar(color="#d97757").encode(
                x=alt.X("brier", title="Brier score (lower is better)"),
                y=alt.Y("arm", sort="x", title=None),
                tooltip=["arm", alt.Tooltip("brier", format=".3f"), "graded"],
            )
            coin = alt.Chart(pd.DataFrame({"x": [0.25]})).mark_rule(strokeDash=[4, 4], color="gray").encode(x="x")
            st.altair_chart((bars + coin).properties(height=40 * len(summary) + 40), width="stretch")
            st.caption("Dashed line: always saying 50% (Brier 0.25).")
        with right:
            st.dataframe(
                summary.style.format({"brier": "{:.3f}", "accuracy": "{:.0%}", "avg_confidence": "{:.0%}",
                                      "came_true": "{:.0%}", "cost_per_run": "${:.4f}"}),
                hide_index=True, width="stretch",
            )

        g = graded.copy()
        g["bucket"] = (g.confidence * 5).clip(upper=4.999).astype(int) / 5 + 0.1
        cal = g.groupby(["arm", "bucket"]).agg(observed=("outcome", "mean"), n=("outcome", "size")).reset_index()
        diag = alt.Chart(pd.DataFrame({"x": [0, 1], "y": [0, 1]})).mark_line(strokeDash=[4, 4], color="gray").encode(x="x", y="y")
        lines = alt.Chart(cal).mark_line(point=True).encode(
            x=alt.X("bucket", title="Stated confidence", scale=alt.Scale(domain=[0, 1])),
            y=alt.Y("observed", title="How often it came true", scale=alt.Scale(domain=[0, 1])),
            color=alt.Color("arm", title="Arm"),
            tooltip=["arm", "bucket", alt.Tooltip("observed", format=".0%"), "n"],
        )
        st.altair_chart((diag + lines).properties(height=340, title="Calibration by arm (20% buckets)"), width="stretch")

# ------------------------------------------------------------------ recent
st.subheader("Latest predictions")
st.dataframe(
    preds.sort_values("created_at", ascending=False).head(50)[
        ["created_at", "source", "subject_label", "metric", "operator", "threshold", "baseline_value",
         "deadline", "confidence", "status", "actual_value", "outcome", "rationale"]
    ],
    hide_index=True, width="stretch",
)
