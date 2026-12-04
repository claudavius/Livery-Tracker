# SNA / Costa Mesa rare-livery alert bot

Pings your phone when a special-livery, military, rare-type or unusual-airline
aircraft passes through John Wayne Airport or low over Costa Mesa.

## Setup (5 minutes)
1. Install Python 3.11+.
2. Install the **ntfy** app (iOS/Android) and subscribe to the topic in `config.toml`
   (change it to something unique first).
3. `python3 livery_bot.py --test` → you should get a push notification.
4. `python3 livery_bot.py` → leave it running.

## Customize
- `liveries.csv`: add special-livery tail numbers (you can edit it while the bot runs).
- `config.toml`: zones, altitude limits, rare types/airlines, Discord webhook.

## Keep it running 24/7
Run it on an always-on computer, a Raspberry Pi, or a ~$5/mo VPS, e.g. with
`nohup python3 livery_bot.py > bot.log 2>&1 &` or a systemd service.

## Live tracker page (where is every special livery right now?)
    python3 tracker.py
Then open http://localhost:8080 in your browser (or http://<your-computer's-IP>:8080 from your phone on the same Wi-Fi).

- Map + table of every tail in `liveries.csv`: flying, on the ground (with airport), or last seen.
- Filters: search, airline, "Live now", "Seen 24h", "Near SNA" (within 50 nm).
- Click a row to jump to it on the map; popups link to Flightradar24.
- Checks one tail per second, so a full sweep of ~230 tails takes ~4 minutes. Planes not
  broadcasting (parked, or out of receiver range, e.g. over oceans) show their last-seen spot.
- You can run `tracker.py` and `livery_bot.py` at the same time.

## Put the tracker online (free, with GitHub)
GitHub checks every special-livery tail every ~10 minutes and hosts the page at
`https://<your-username>.github.io/<repo-name>/`, reachable from anywhere.

1. Sign in at github.com → **New repository** → name it e.g. `livery-tracker`, set it to **Public**
   (free Actions minutes + free Pages need a public repo) → **Create repository**.
2. On the new repo page click **uploading an existing file**, drag in everything from this folder
   (unzipped), and click **Commit changes**.
   - Mac/Windows hide the `.github` folder, so it may not get uploaded. If the repo doesn't show a
     `.github` folder afterwards: **Add file → Create new file**, type the name
     `.github/workflows/update.yml`, paste in the contents of that file from this folder, commit.
3. **Settings → Pages** → Source: *Deploy from a branch* → Branch: `main`, folder `/docs` → **Save**.
4. **Actions** tab → if asked, enable workflows → click **Update livery positions → Run workflow**
   to do the first sweep now (takes ~4 minutes).
5. Open `https://<your-username>.github.io/<repo-name>/` (shown in Settings → Pages). Bookmark it on your phone.

To add a tail later: open `liveries.csv` on GitHub → pencil icon → add a line → **Commit**.
The next sweep picks it up.
