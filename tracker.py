#!/usr/bin/env python3
"""Special-livery tracker: a live web page showing where every aircraft in
liveries.csv is right now (or where it was last seen).

    python3 tracker.py            # then open http://localhost:8080
    python3 tracker.py --port 9000

It asks the free adsb.lol feed about every tail in liveries.csv, 40 tails per
request, so a full sweep takes a few seconds. Last-seen positions are saved in
tracker_state.json, so planes that are parked still show where they landed.
No third-party packages needed: Python 3.11+ only.
"""
import argparse
import csv
import io
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "tracker_state.json"
AIRPORTS_FILE = HERE / "airports.csv"
AIRPORTS_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
UA = {"User-Agent": "livery-tracker/1.0"}
FEEDS = [
    "https://api.adsb.lol/v2/reg/{reg}",  # airplanes.live's API is now paid-only
]
BATCH_SIZE = 40  # tails per request (adsb.lol accepts a comma-separated list)
SWEEP_GAP = 60   # seconds between sweeps when running locally
LIVE_MAX_AGE = 20 * 60  # seconds; older 'live' records are shown as last-seen
REQUEST_GAP = 1.0  # seconds between requests (be polite to the free feeds)
HOME = (33.6757, -117.8682)  # John Wayne Airport, for "distance from SNA"

lock = threading.Lock()
state = {}      # reg -> last known info
airports = []   # (lat, lon, code, name)


# ---------- data ----------
def load_liveries():
    out = []
    with open(HERE / "liveries.csv", newline="") as f:
        rows = (l for l in f if l.strip() and not l.startswith("#"))
        for row in csv.DictReader(rows):
            reg = (row.get("registration") or "").strip().upper()
            if reg:
                out.append({k: (v or "").strip() for k, v in row.items() if k})
    return out


def load_airports():
    """Large/medium airports with IATA codes, for 'near LAX' labels."""
    if not AIRPORTS_FILE.exists():
        try:
            print("Downloading airport list (one time)…", flush=True)
            req = urllib.request.Request(AIRPORTS_URL, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r:
                AIRPORTS_FILE.write_bytes(r.read())
        except Exception as e:
            print(f"Airport list unavailable ({e}); locations will show coordinates only.")
            return []
    out = []
    with open(AIRPORTS_FILE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["type"] in ("large_airport", "medium_airport") and row.get("iata_code"):
                try:
                    out.append((float(row["latitude_deg"]), float(row["longitude_deg"]),
                                row["iata_code"], row["name"]))
                except ValueError:
                    pass
    return out


def dist_nm(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2 +
         math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 3440.065 * math.asin(math.sqrt(a))


def nearest_airport(lat, lon):
    best = None
    for alat, alon, code, name in airports:
        if abs(alat - lat) > 3 or abs(alon - lon) > 4:
            continue
        d = dist_nm(lat, lon, alat, alon)
        if best is None or d < best[0]:
            best = (d, code, name)
    return best


def query(reg, feed_idx):
    for i in range(len(FEEDS)):
        url = FEEDS[(feed_idx + i) % len(FEEDS)].format(reg=reg)
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
            return data.get("ac") or []
        except Exception:
            continue
    return None  # all feeds failed


def query_many(regs):
    """Ask adsb.lol about many tails at once. Returns {reg: [aircraft, ...]} for
    every tail whose batch answered (empty list = not broadcasting right now).
    Tails in a batch that failed even after retries are left out."""
    out = {}
    for i in range(0, len(regs), BATCH_SIZE):
        batch = regs[i:i + BATCH_SIZE]
        url = FEEDS[0].format(reg=",".join(urllib.parse.quote(r, safe="") for r in batch))
        data = err = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.load(r)
                break
            except Exception as e:
                err = e
                time.sleep(5 * (attempt + 1))
        if data is None:
            print(f"batch {i // BATCH_SIZE + 1} ({batch[0]}…) failed: {err}")
            continue
        found = {}
        for ac in data.get("ac") or []:
            found.setdefault((ac.get("r") or "").strip().upper(), []).append(ac)
        for reg in batch:
            out[reg] = found.get(reg, [])
        time.sleep(REQUEST_GAP)
    return out


def update_from(reg, ac_list):
    now = time.time()
    with lock:
        s = state.setdefault(reg, {})
        s["checked"] = now
        # Ignore positions the feed itself says are stale (seen_pos = seconds since last position).
        ac = next((a for a in ac_list
                   if a.get("lat") is not None and (a.get("seen_pos") or 0) <= 120), None)
        if not ac:
            s["live"] = False
            return
        alt = ac.get("alt_baro")
        on_ground = alt == "ground"
        lat, lon = ac["lat"], ac["lon"]
        near = nearest_airport(lat, lon)
        s.update({
            "live": True, "seen": now, "lat": lat, "lon": lon,
            "alt": 0 if on_ground else alt, "ground": on_ground,
            "gs": ac.get("gs"), "track": ac.get("track"),
            "flight": (ac.get("flight") or "").strip(), "hex": ac.get("hex"),
            "near_code": near[1] if near else "", "near_name": near[2] if near else "",
            "near_nm": round(near[0], 1) if near else None,
            "from_sna_nm": round(dist_nm(lat, lon, *HOME)),
        })
        log_sna_visit(reg, s, now)


VISIT_RADIUS_NM = 12      # "at SNA": within this distance of the airport...
VISIT_MAX_ALT = 8000      # ...and on the ground or below this altitude (arriving/departing)
VISIT_MERGE_SEC = 3 * 3600


def log_sna_visit(reg, s, now):
    """Remember special liveries seen at/low over SNA (kept in state['_visits'])."""
    d = dist_nm(s["lat"], s["lon"], *HOME)
    if d > VISIT_RADIUS_NM or (not s["ground"] and (s["alt"] or 0) > VISIT_MAX_ALT):
        return
    visits = state.setdefault("_visits", [])
    entry = {"reg": reg, "t": now, "flight": s.get("flight", ""),
             "alt": s["alt"], "ground": s["ground"], "nm": round(d, 1)}
    # Same plane again within 3 h = same visit: keep the first time, update the details.
    for v in reversed(visits[-50:]):
        if v["reg"] == reg and now - v.get("last", v["t"]) < VISIT_MERGE_SEC:
            v.update({"last": now, "flight": v["flight"] or entry["flight"]})
            return
    visits.append(entry)
    del visits[:-1000]


ROUTE_URL = "https://vrs-standing-data.adsb.lol/routes/{prefix}/{callsign}.json"


def _ap(a):
    """Normalise one airport record from the route data."""
    if not isinstance(a, dict):
        return {"code": str(a or ""), "name": ""}
    code = a.get("iata") or a.get("icao") or ""
    name = a.get("name") or ""
    loc = a.get("location") or ""
    if loc and loc not in name:
        name = f"{name}, {loc}" if name else loc
    return {"code": code, "name": name, "lat": a.get("lat"), "lon": a.get("lon")}


def pick_leg(aps, lat, lon):
    """A flight number can cover several legs (BWI-MYR-BNA). Pick the leg the
    plane is actually on: the one it is closest to lying along. Returns
    (from, to, plausible)."""
    best = None
    for a, b in zip(aps, aps[1:]):
        if None in (a.get("lat"), a.get("lon"), b.get("lat"), b.get("lon")):
            continue
        leg = dist_nm(a["lat"], a["lon"], b["lat"], b["lon"])
        detour = (dist_nm(a["lat"], a["lon"], lat, lon) +
                  dist_nm(lat, lon, b["lat"], b["lon"]) - leg)
        if best is None or detour < best[0]:
            best = (detour, leg, a, b)
    if best is None:  # no coordinates: fall back to first and last airport
        return aps[0], aps[-1], False
    detour, leg, a, b = best
    return a, b, detour <= max(60, 0.3 * leg)


def lookup_route(callsign):
    cs = callsign.strip().upper()
    if len(cs) < 3:
        return None
    url = ROUTE_URL.format(prefix=cs[:2], callsign=cs)
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {}  # route database doesn't know this flight
        raise


def fetch_routes():
    """Look up origin/destination for every plane currently flying.
    Uses adsb.lol's free route database (crowd-sourced; usually right, not always)."""
    with lock:
        live = [(reg, s) for reg, s in state.items()
                if not reg.startswith("_") and s.get("live") and s.get("flight")]
    found = failed = 0
    for reg, s in live:
        try:
            x = lookup_route(s["flight"])
        except Exception as e:
            failed += 1
            if failed == 1:
                print(f"route lookup failed for {s['flight']}: {e}")
            continue
        aps = [_ap(a) for a in ((x or {}).get("_airports") or [])]
        with lock:
            if len(aps) < 2:
                s.pop("route", None)
                continue
            a, b, ok = pick_leg(aps, s["lat"], s["lon"])
            strip = lambda ap: {"code": ap["code"], "name": ap["name"]}
            s["route"] = {"from": strip(a), "to": strip(b), "via": [],
                          "plausible": ok, "flight": s["flight"]}
            found += 1
        time.sleep(0.2)
    print(f"routes: {found} found for {len(live)} flying planes, {failed} lookups failed")


def save_state():
    with lock:
        STATE_FILE.write_text(json.dumps(state))


def poller():
    while True:
        regs = [l["registration"].upper() for l in load_liveries()]  # re-read so edits apply
        for reg, res in query_many(regs).items():
            update_from(reg, res)
        fetch_routes()
        save_state()
        time.sleep(SWEEP_GAP)


# ---------- web ----------
def status_json():
    rows = []
    with lock:
        for l in load_liveries():
            reg = l["registration"].upper()
            row = {**l, "registration": reg, **state.get(reg, {})}
            # A "live" record is only trusted if it was actually seen recently.
            # (If lookups fail, the old record must not keep claiming "Flying".)
            if row.get("live") and time.time() - row.get("seen", 0) > LIVE_MAX_AGE:
                row["live"] = False
            if not row.get("live") or (row.get("route") or {}).get("flight") != row.get("flight"):
                row.pop("route", None)
            rows.append(row)
    return json.dumps({"now": time.time(), "home": HOME, "aircraft": rows,
                       "visits": state.get("_visits", [])[-500:]})


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/status"):
            body, ctype = status_json().encode(), "application/json"
        elif self.path in ("/", "/index.html"):
            body, ctype = (HERE / "tracker.html").read_bytes(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    global airports, state
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()
    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        state = {}
    airports = load_airports()
    threading.Thread(target=poller, daemon=True).start()
    print(f"Tracking {len(load_liveries())} special liveries → open http://localhost:{args.port}",
          flush=True)
    ThreadingHTTPServer(("0.0.0.0", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
