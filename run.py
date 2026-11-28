"""Claude vs. Reality: observe and grade every tick, predict every PREDICT_EVERY ticks.

    python run.py                 # loop forever
    python run.py --once          # one predict + grade cycle
    python run.py --resolve       # observe + grade only (free, no API calls)
    python run.py --hindsight     # submit a hindsight batch now, then collect finished ones
"""

import argparse
import time
from datetime import datetime, timedelta

from ledger import db, hindsight, observer, predictor, publish, resolver, sources
from ledger.config import (BUDGET_USD, HINDSIGHT, HINDSIGHT_EVERY_HOURS, PREDICT_EVERY, PUBLISH,
                           PUBLISH_EVERY_MINUTES, TICK_SECONDS)


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def _try(label, fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        log(f"{label} failed: {type(e).__name__}: {e}")
        return None


def hindsight_due(conn):
    last = conn.execute("SELECT MAX(submitted_at) FROM batches").fetchone()[0]
    return last is None or sources.utcnow() - datetime.fromisoformat(last) >= timedelta(hours=HINDSIGHT_EVERY_HOURS)


def run_hindsight(conn, submit):
    for c in _try("hindsight collect", hindsight.collect, conn) or []:
        if c["status"] == "collected":
            log(f"hindsight batch {c['batch_id']}: saved {c['saved']} predictions, "
                f"{c['failed']} failed, cost ${c['cost']:.2f}")
    if submit:
        r = _try("hindsight submit", hindsight.submit, conn)
        if r:
            log(f"hindsight submit: {r['submitted']} requests"
                + (f" ({r['runs']} runs x {len(r['arms'])} arms, est ${r['est_cost']:.2f})" if r["submitted"] else f" ({r['reason']})"))


def tick(do_predict, do_publish=False, do_hindsight=False):
    with db.connect() as conn:
        if do_predict:
            spent = db.total_spend(conn)
            if spent >= BUDGET_USD:
                log(f"budget reached (${spent:.2f} / ${BUDGET_USD:.2f}), predictions paused")
            else:
                r = _try("predict", predictor.predict, conn)
                if r:
                    log(f"run {r['run_id']}: saved {r['saved']}, rejected {len(r['rejected'])}, "
                        f"cost ${r['cost']:.4f}, total ${spent + r['cost']:.2f}"
                        + (f", note: {r['error']}" if r["error"] else ""))
                    for rej in r["rejected"]:
                        log(f"  rejected: {rej['source']}/{rej['subject_id']} ({rej['reason']})")
        conn.commit()
        _try("observe", observer.observe, conn)
        if do_hindsight:
            run_hindsight(conn, submit=hindsight_due(conn))
        s = resolver.resolve(conn)
        if s["due"]:
            log(f"graded {s['resolved']}, waiting {s['waiting']}, unresolvable {s['unresolvable']}, errors {s['errors']}")
        if do_publish:
            publish.export(conn)
    if do_publish:
        log(f"publish: {publish.push()}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--resolve", action="store_true")
    ap.add_argument("--hindsight", action="store_true")
    args = ap.parse_args()

    if args.hindsight:
        with db.connect() as conn:
            run_hindsight(conn, submit=True)
        return
    if args.resolve or args.once:
        tick(do_predict=args.once)
        return

    log(f"loop: grade every {TICK_SECONDS}s, predict every {TICK_SECONDS * PREDICT_EVERY}s, budget ${BUDGET_USD}"
        + (f", publish every {PUBLISH_EVERY_MINUTES} min" if PUBLISH else "")
        + (f", hindsight batch every {HINDSIGHT_EVERY_HOURS:g}h" if HINDSIGHT else ""))
    n, last_publish = 0, 0.0
    while True:
        due = PUBLISH and time.time() - last_publish >= PUBLISH_EVERY_MINUTES * 60
        tick(do_predict=(n % PREDICT_EVERY == 0), do_publish=due, do_hindsight=HINDSIGHT)
        if due:
            last_publish = time.time()
        n += 1
        time.sleep(TICK_SECONDS)


if __name__ == "__main__":
    main()
