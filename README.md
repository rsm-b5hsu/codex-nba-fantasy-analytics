# Codex NBA Fantasy — Agentic Matchup Analytics

An agentic Python pipeline that pulls live Yahoo NBA Fantasy data, projects end-of-week category outcomes against the scheduled opponent, surfaces high-leverage free agents, and ships everything as a polished Excel matchup board — runnable on demand or on a daily cron.

Built end-to-end to make weekly fantasy decisions (start/sit, streaming, waiver pickups) data-driven instead of vibes-driven.

---

## What it does

Each run produces an Excel workbook with four sheets:

- **Matchup Board** — head-to-head category projections (`Now`, `Future`, `Total`) for you vs. your scheduled opponent across the 9 standard Yahoo categories (FG%, FT%, 3PTM, PTS, REB, AST, ST, BLK, TO).
- **Average Impact** — season-average impact per player, with a graceful fallback to prior-season averages when the current sample is too small (GP < 10).
- **Free Agents** — ranked waiver-wire candidates filtered by which categories you are *actually* losing in this matchup, scored by remaining games × per-game impact on those categories.
- **Injury Tracking Lists** — a watchlist of injured / suspended / low-availability players merged from Yahoo statuses, ESPN's injury feed, and free-text player notes. Each row carries a return-rate score, expected return date, the keyword that triggered the pickup (e.g. "questionable", "doubtful", "G-League"), a recency bucket, and per-game category impact — plus any names you set in `MANUAL_TRACK_PLAYERS`. The sheet is also persisted across runs so you can see who fell off or got upgraded since yesterday.

Under the hood it:

- Authenticates with Yahoo via OAuth 2.0 (one-time, then auto-refreshes tokens)
- Auto-detects the current week and your scheduled opponent
- Estimates *games remaining this week* per NBA team using the public NBA schedule feed
- Blends current-window stats with last-30-day rates and season averages to project totals
- Pulls the live ESPN injury feed, joins it with Yahoo statuses and player notes, and builds the persistent injury watchlist (with normalized name matching across data sources)
- Writes a formatted, human-readable Excel report (conditional formatting, frozen headers, etc.)

---

## Architecture

```
┌─────────────────┐    OAuth 2.0     ┌──────────────────────┐
│  yahoo_auth.py  │ ───────────────▶ │  Yahoo Fantasy API   │
└────────┬────────┘                  └──────────┬───────────┘
         │ tokens                                │ XML/JSON
         ▼                                       ▼
┌─────────────────┐                  ┌──────────────────────┐
│ yahoo_client.py │ ◀──────────────  │   data_fetch.py      │
└─────────────────┘                  │  (rosters, matchups, │
                                     │   stats, schedules)  │
                                     └──────────┬───────────┘
                                                │
                       ┌────────────────────────┼────────────────────────┐
                       ▼                        ▼                        ▼
            ┌─────────────────────┐  ┌─────────────────────┐  ┌─────────────────────┐
            │  projections.py     │  │ external_injuries.py│  │   NBA schedule API  │
            │ (totals / future /  │  │   (ESPN feed)       │  │ (games remaining)   │
            │  free-agent score)  │  └─────────────────────┘  └─────────────────────┘
            └──────────┬──────────┘
                       ▼
            ┌──────────────────────┐
            │   output_writer.py   │  ──▶  output/matchup_report.xlsx
            └──────────────────────┘
```

### Module map

| File | Responsibility |
| --- | --- |
| `src/config.py` | Loads and validates `.env` settings |
| `src/yahoo_auth.py` | OAuth 2.0 flow, token persistence, automatic refresh |
| `src/yahoo_client.py` | Thin Yahoo Fantasy API wrapper with retry + tree walking helpers |
| `src/data_fetch.py` | All league/team/roster/stat fetchers and the schedule heuristic |
| `src/projections.py` | Per-player projections, matchup category math, free-agent scoring |
| `src/external_injuries.py` | ESPN injury feed + normalized name matching |
| `src/output_writer.py` | openpyxl Excel writer with formatting |
| `run_manual.py` | Main entrypoint — full report |
| `run_matchup_board.py` | Matchup-board-only entrypoint (custom week / opponent) |
| `run_week22_playoff_boards.py` | Playoff-week variant for two arbitrary teams |
| `install_daily_cron.sh` / `remove_daily_cron.sh` | Schedule the daily run |

---

## Quickstart

### 1. Clone and install

```bash
git clone https://github.com/<your-username>/<this-repo>.git
cd <this-repo>
pip install -r requirements.txt
```

### 2. Register a Yahoo Developer App

Create an app at https://developer.yahoo.com/apps/ with **Fantasy Sports → Read** permission. You will get a Client ID and Client Secret.

For the redirect URI, the easiest path is to host a tiny static `callback.html` on GitHub Pages — it just needs to display the redirected URL so you can copy/paste it back to the script. The redirect URI you register with Yahoo and the one in `.env` must match exactly.

### 3. Configure `.env`

```bash
cp .env.example .env
# then edit .env with your credentials, league id, and team id
```

### 4. Run

```bash
python run_manual.py
```

On first run you will be prompted to visit a Yahoo login URL, approve the app, and paste the redirected URL back into the terminal. Tokens are saved to `data/yahoo_tokens.json` and refreshed automatically on subsequent runs.

The Excel report is written to `output/matchup_report.xlsx`.

### 5. (Optional) Schedule a daily run

```bash
./install_daily_cron.sh         # default: 08:00
./install_daily_cron.sh 7 30    # custom: 07:30
./remove_daily_cron.sh
```

---

## Custom-week matchup board

Project a specific future week without running the full report:

```bash
python run_matchup_board.py --week 23                      # auto-detect opponent
python run_matchup_board.py --week 24 \
    --my-team-id 1 --opponent-team-id 12                   # fixed opponent
python run_matchup_board.py --week 25 \
    --team-a-id 3 --team-b-id 8                            # any two teams (playoff scouting)
```

---

## Configuration reference (`.env`)

| Variable | Description |
| --- | --- |
| `YAHOO_CLIENT_ID` / `YAHOO_CLIENT_SECRET` | Yahoo Developer app credentials |
| `YAHOO_REDIRECT_URI` | Must exactly match the URI registered with Yahoo |
| `YAHOO_LEAGUE_ID` | Numeric Yahoo league id |
| `YAHOO_TEAM_ID` | Your team id (1, 2, 3, …) |
| `YAHOO_OPPONENT_MODE` | `auto` (default) or override |
| `EXTERNAL_INJURY_SOURCE` | `espn` |
| `MANUAL_TRACK_PLAYERS` | Comma-separated names always pulled into the Injury Tracking sheet, even if rostered or not flagged by ESPN |
| `YAHOO_OUTPUT_PATH` | Excel output location |

---

## Design notes

- **Stats are computed, not scraped.** All projections come from the Yahoo API; ESPN is used only for injury context.
- **Time-aware projections.** "Now" = stats already locked in, "Future" = remaining games × projected per-game, "Total" = sum. The matchup board makes this explicit so you can see whether a lead is real or fragile.
- **Sample-size guardrails.** Per-game rates fall back to season averages or prior-season averages when fewer than two games exist in the rolling window — avoids the classic "one good game makes a stretch waiver pickup look elite" trap.
- **Injury intelligence as a first-class feature.** The Injury Tracking Lists sheet isn't just an INJ tag — it scores each watched player on (1) keyword urgency parsed from Yahoo player notes ("out", "doubtful", "questionable", "G-League", "minutes restriction"…), (2) ESPN's published expected return date, (3) recency of the news, and (4) per-category fantasy impact. The sheet is reloaded from the previous run on every refresh, so dropoffs and upgrades day-over-day are visible. `MANUAL_TRACK_PLAYERS` lets you pin specific names you want to watch regardless of status.
- **Name normalization.** Yahoo, ESPN, and the NBA schedule feed disagree on accents, suffixes, and punctuation. `external_injuries.normalize_name` makes joins reliable.
- **Token hygiene.** Secrets live in `.env`; OAuth tokens live in `data/yahoo_tokens.json`. Both are gitignored.

---

## Roadmap

- Streamer-of-the-day suggestions based on schedule density
- Punt-build detector (auto-identify which categories your roster is implicitly punting)
- Slack / email summary in addition to the Excel report
- Backtest harness for projection accuracy

---

## License

MIT — do whatever you want, no warranty.
