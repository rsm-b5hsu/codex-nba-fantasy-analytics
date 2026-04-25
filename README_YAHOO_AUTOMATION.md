# Yahoo NBA Fantasy Automation (Manual Run)

This project fetches your Yahoo NBA fantasy matchup data and writes an Excel report.

## What it currently does
- OAuth login (one-time) using copy/paste callback URL
- Gets your team + current opponent automatically
- Pulls current matchup and roster/player stats
- Estimates games remaining using NBA public schedule feed
- Builds end-of-week matchup projections (`Total`, `Future`, `Now`)
- Builds season-based average impact view with fallback:
  - current season averages when GP >= 10
  - previous season averages when GP < 10
- Builds a free-agent recommendation list based on your matchup deficits
- Writes Excel output

## Files
- `run_manual.py` - main script to run
- `src/yahoo_auth.py` - OAuth and token refresh logic
- `src/yahoo_client.py` - Yahoo API wrapper
- `src/data_fetch.py` - roster and matchup data retrieval
- `src/projections.py` - summary/projection calculations
- `src/output_writer.py` - Excel writer
- `.env` - your configuration (already created)

## First run (one-time setup)
1. Open terminal in this folder.
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Run:
   ```bash
   python run_manual.py
   ```
4. The script will print a Yahoo login URL.
5. Login in browser and approve access.
6. You will be redirected to your HTTPS callback URL.
7. Copy the full redirected URL from browser and paste it into terminal.

Token will be saved to `data/yahoo_tokens.json`.

## Daily/manual usage
Run:
```bash
python run_manual.py
```

Daily one-click run:
```bash
./run_daily_once.sh
```

Install automatic daily schedule (default 08:00):
```bash
./install_daily_cron.sh
```

Install automatic daily schedule at custom time (example 07:30):
```bash
./install_daily_cron.sh 7 30
```

Remove scheduled job:
```bash
./remove_daily_cron.sh
```

Output file:
- `output/matchup_report.xlsx`

Excel tabs:
- `Matchup Board`
- `Average Impact`
- `Free Agents`

## Notes
- `.env` and token files are in `.gitignore`.
- Keep your client secret private.
