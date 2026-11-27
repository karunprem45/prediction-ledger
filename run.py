"""Claude vs. Reality: predict every PREDICT_EVERY ticks, grade every tick.

    python run.py            # loop forever
    python run.py --once     # one predict + resolve cycle
    python run.py --resolve  # grade only (free, no API calls)
"""

import argparse
import time
from datetime import datetime

from ledger import db, predictor, resolver
from ledger.config import BUDGET_USD, PREDICT_EVERY, TICK_SECONDS


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def tick(do_predict):
    with db.connect() as conn:
        if do_predict:
            spent = db.total_spend(conn)
            if spent >= BUDGET_USD:
                log(f"budget reached (${spent:.2f} / ${BUDGET_USD:.2f}), predictions paused")
            else:
                try:
                    r = predictor.predict(conn)
                    log(f"run {r['run_id']}: saved {r['saved']}, rejected {len(r['rejected'])}, "
                        f"cost ${r['cost']:.4f}, total ${spent + r['cost']:.2f}"
                        + (f", note: {r['error']}" if r["error"] else ""))
                    for rej in r["rejected"]:
                        log(f"  rejected: {rej['source']}/{rej['subject_id']} ({rej['reason']})")
                except Exception as e:
                    log(f"predict failed: {type(e).__name__}: {e}")
        s = resolver.resolve(conn)
        if s["due"]:
            log(f"graded {s['resolved']}, waiting {s['waiting']}, unresolvable {s['unresolvable']}, errors {s['errors']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--resolve", action="store_true")
    args = ap.parse_args()

    if args.resolve:
        tick(do_predict=False)
        return
    if args.once:
        tick(do_predict=True)
        return

    log(f"loop: grade every {TICK_SECONDS}s, predict every {TICK_SECONDS * PREDICT_EVERY}s, budget ${BUDGET_USD}")
    n = 0
    while True:
        tick(do_predict=(n % PREDICT_EVERY == 0))
        n += 1
        time.sleep(TICK_SECONDS)


if __name__ == "__main__":
    main()
