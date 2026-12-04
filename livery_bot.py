#!/usr/bin/env python3
"""Rare-livery alert bot for John Wayne Airport (SNA) / Costa Mesa.

Polls free public ADS-B feeds (adsb.lol / airplanes.live), checks every
aircraft in the watch zones against your special-livery list and "rare"
rules, and pushes an alert to your phone (ntfy) and/or Discord.

No third-party packages needed: Python 3.11+ only.
    python3 livery_bot.py            # run forever
    python3 livery_bot.py --once     # one check, then exit
    python3 livery_bot.py --test     # send a test notification
"""
import argparse
import csv
import json
import math
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "seen.json"
UA = {"User-Agent": "sna-livery-bot/1.0"}


def load_config():
    with open(HERE / "config.toml", "rb") as f:
        return tomllib.load(f)


def load_liveries():
    out = {}
    with open(HERE / "liveries.csv", newline="") as f:
        rows = (line for line in f if line.strip() and not line.startswith("#"))
        for row in csv.DictReader(rows):
            reg = (row.get("registration") or "").strip().upper()
            if reg:
                out[reg] = row
    return out


def haversine_nm(lat1, lon1, lat2, lon2):
    r = 3440.065  # Earth radius in nautical miles
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def fetch_area(cfg):
    """Fetch every aircraft in a circle covering all zones."""
    zones = cfg["zones"]
    clat = sum(z["lat"] for z in zones) / len(zones)
    clon = sum(z["lon"] for z in zones) / len(zones)
    radius = max(haversine_nm(clat, clon, z["lat"], z["lon"]) + z["radius_nm"] for z in zones)
    radius = min(250, math.ceil(radius) + 1)
    last_err = None
    for tmpl in cfg["feeds"]:
        url = tmpl.format(lat=round(clat, 4), lon=round(clon, 4), radius=radius)
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
            return data.get("ac") or data.get("aircraft") or []
        except Exception as e:  # try the next feed
            last_err = e
    raise RuntimeError(f"all feeds failed: {last_err}")


def zone_for(ac, cfg):
    lat, lon = ac.get("lat"), ac.get("lon")
    if lat is None or lon is None:
        return None
    alt = ac.get("alt_baro")
    alt = 0 if alt == "ground" else alt
    for z in cfg["zones"]:
        if haversine_nm(lat, lon, z["lat"], z["lon"]) <= z["radius_nm"]:
            if alt is None or alt <= z["max_altitude_ft"]:
                return z["name"]
    return None


def why_rare(ac, cfg, liveries):
    """Return a list of reasons this aircraft is interesting (empty = boring)."""
    reasons = []
    reg = (ac.get("r") or "").strip().upper()
    typ = (ac.get("t") or "").strip().upper()
    call = (ac.get("flight") or "").strip().upper()
    if reg in liveries:
        l = liveries[reg]
        reasons.append(f"🎨 Special livery: {l.get('airline','')} – {l.get('livery','')}".strip())
    if cfg.get("alert_military") and (ac.get("dbFlags", 0) & 1):
        reasons.append("🪖 Military aircraft")
    if typ and typ in {t.upper() for t in cfg.get("rare_types", [])}:
        reasons.append(f"✈️ Rare type at SNA: {typ}")
    if call[:3] in {a.upper() for a in cfg.get("rare_airlines", [])}:
        reasons.append(f"🌍 Unusual airline at SNA: {call[:3]}")
    return reasons


def format_alert(ac, zone, reasons):
    reg = (ac.get("r") or "?").strip()
    call = (ac.get("flight") or "").strip()
    typ = ac.get("t") or "?"
    alt = ac.get("alt_baro")
    alt_s = "on ground" if alt == "ground" else (f"{alt:,} ft" if isinstance(alt, int) else "alt ?")
    fr24 = f"https://www.flightradar24.com/{call}" if call else \
        f"https://www.flightradar24.com/data/aircraft/{reg.lower()}"
    title = f"{reg} {('/ ' + call) if call else ''} near {zone}".replace("  ", " ")
    body = "\n".join(reasons) + f"\nType {typ} · {alt_s}\n{fr24}"
    return title, body, fr24


def notify(cfg, title, body, link):
    print(f"\n=== ALERT: {title}\n{body}\n", flush=True)
    n = cfg.get("ntfy", {})
    if n.get("enabled") and n.get("topic"):
        req = urllib.request.Request(
            f"{n.get('server', 'https://ntfy.sh').rstrip('/')}/{n['topic']}",
            data=body.encode(),
            headers={**UA, "Title": title.encode("ascii", "ignore").decode(),
                     "Click": link, "Tags": "airplane", "Priority": "high"},
        )
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:
            print(f"ntfy failed: {e}", file=sys.stderr)
    d = cfg.get("discord", {})
    if d.get("enabled") and d.get("webhook_url"):
        req = urllib.request.Request(
            d["webhook_url"], data=json.dumps({"content": f"**{title}**\n{body}"}).encode(),
            headers={**UA, "Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:
            print(f"discord failed: {e}", file=sys.stderr)


def load_seen():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def check_once(cfg, liveries, seen, aircraft=None):
    aircraft = fetch_area(cfg) if aircraft is None else aircraft
    now = time.time()
    cooldown = cfg.get("cooldown_hours", 6) * 3600
    alerts = 0
    for ac in aircraft:
        zone = zone_for(ac, cfg)
        if not zone:
            continue
        reasons = why_rare(ac, cfg, liveries)
        if not reasons:
            continue
        key = ac.get("hex") or ac.get("r")
        if now - seen.get(key, 0) < cooldown:
            continue
        seen[key] = now
        notify(cfg, *format_alert(ac, zone, reasons))
        alerts += 1
    # forget old entries
    for k in [k for k, t in seen.items() if now - t > cooldown]:
        del seen[k]
    STATE_FILE.write_text(json.dumps(seen))
    return len(aircraft), alerts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    if args.test:
        notify(cfg, "Test: SNA livery bot", "If you see this, alerts work! ✈️",
               "https://www.flightradar24.com/33.68,-117.87/12")
        return
    seen = load_seen()
    print(f"Watching {', '.join(z['name'] for z in cfg['zones'])} "
          f"for {len(load_liveries())} special liveries + rare rules…", flush=True)
    while True:
        try:
            liveries = load_liveries()  # reloaded each loop so edits apply live
            n, a = check_once(cfg, liveries, seen)
            print(f"{time.strftime('%H:%M:%S')} checked {n} aircraft, {a} alert(s)", flush=True)
        except Exception as e:
            print(f"{time.strftime('%H:%M:%S')} error: {e}", file=sys.stderr, flush=True)
        if args.once:
            break
        time.sleep(cfg.get("poll_seconds", 30))


if __name__ == "__main__":
    main()
