"""streamlit run dashboard.py"""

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
        return pd.read_sql("SELECT * FROM predictions", conn), pd.read_sql("SELECT * FROM runs", conn), "live"
    p, r = PUBLIC_DIR / "predictions.csv", PUBLIC_DIR / "runs.csv"
    if p.exists() and r.exists():
        return pd.read_csv(p), pd.read_csv(r), "export"
    return None, None, None


preds, runs, mode = load()
if preds is None:
    st.info("No data yet. Run `python run.py --once` first.")
    st.stop()
if mode == "export":
    updated = pd.to_datetime(runs.started_at, format="ISO8601", utc=True).max()
    st.caption(f"Data last published {updated:%Y-%m-%d %H:%M} UTC. The agent pushes new results about once an hour.")

for col in ("created_at", "deadline", "resolved_at"):
    # Timestamps mix with/without microseconds, so parse each as ISO 8601 individually.
    preds[col] = pd.to_datetime(preds[col], format="ISO8601", utc=True)
done =preds[preds.status == "resolved"].copy()

# ------------------------------------------------------------------ headline numbers
spent = runs.cost_usd.sum()
c = st.columns(6)
c[0].metric("Predictions", len(preds))
c[1].metric("Graded", len(done))
c[2].metric("Open", int((preds.status == "open").sum()))
if len(done):
    done["brier"] = (done.confidence - done.outcome) ** 2
    done["hit"] = ((done.confidence >= 0.5) == (done.outcome == 1)).astype(int)
    c[3].metric("Accuracy", f"{done.hit.mean():.0%}", help="Claim marked >=50% came true, or <50% didn't")
    c[4].metric("Brier score", f"{done.brier.mean():.3f}", help="Lower is better. Always saying 50% scores 0.250")
c[5].metric("Spend", f"${spent:.2f}", help=f"Budget cap ${BUDGET_USD:.0f} across {len(runs)} runs")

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

# ------------------------------------------------------------------ recent
st.subheader("Latest predictions")
st.dataframe(
    preds.sort_values("created_at", ascending=False).head(50)[
        ["created_at", "source", "subject_label", "metric", "operator", "threshold", "baseline_value",
         "deadline", "confidence", "status", "actual_value", "outcome", "rationale"]
    ],
    hide_index=True, width="stretch",
)
