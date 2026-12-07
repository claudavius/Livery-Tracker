#!/usr/bin/env python3
"""One sweep over every tail in liveries.csv, for the online tracker.

Run by GitHub Actions on a schedule (.github/workflows/update.yml). Reads the
previous positions from data/state.json, asks the free ADS-B feeds about each
tail, then writes:
  data/state.json   - last-seen memory (kept between runs)
  docs/status.json  - what the web page (docs/index.html) shows
"""
import json
import time
from pathlib import Path

import tracker as t

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "state.json"
OUT = ROOT / "docs" / "status.json"


def main():
    STATE.parent.mkdir(exist_ok=True)
    OUT.parent.mkdir(exist_ok=True)
    try:
        t.state = json.loads(STATE.read_text())
    except Exception:
        t.state = {}
    t.airports = t.load_airports()
    liveries = t.load_liveries()
    ok = fail = 0
    for i, l in enumerate(liveries):
        reg = l["registration"].upper()
        res = t.query(reg, i)
        if res is None:
            fail += 1
        else:
            t.update_from(reg, res)
            ok += 1
        time.sleep(t.REQUEST_GAP)
    t.fetch_routes()
    STATE.write_text(json.dumps(t.state, separators=(",", ":")))
    OUT.write_text(t.status_json())
    print(f"checked {ok} tails, {fail} failed, "
          f"{sum(1 for k, s in t.state.items() if not k.startswith('_') and s.get('live'))} live")
    if ok == 0:
        raise SystemExit("every request failed - feeds unreachable?")


if __name__ == "__main__":
    main()
