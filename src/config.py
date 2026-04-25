from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass
class Settings:
    client_id: str
    client_secret: str
    redirect_uri: str
    league_id: str
    team_id: str
    opponent_mode: str
    external_injury_source: str
    manual_track_players: str
    output_path: Path
    token_path: Path


def load_settings() -> Settings:
    load_dotenv()

    output_path = Path(os.getenv("YAHOO_OUTPUT_PATH", "output/matchup_report.xlsx"))
    token_path = Path("data/yahoo_tokens.json")

    required_vars = {
        "YAHOO_CLIENT_ID": os.getenv("YAHOO_CLIENT_ID"),
        "YAHOO_CLIENT_SECRET": os.getenv("YAHOO_CLIENT_SECRET"),
        "YAHOO_REDIRECT_URI": os.getenv("YAHOO_REDIRECT_URI"),
        "YAHOO_LEAGUE_ID": os.getenv("YAHOO_LEAGUE_ID"),
        "YAHOO_TEAM_ID": os.getenv("YAHOO_TEAM_ID"),
    }
    missing = [key for key, value in required_vars.items() if not value]
    if missing:
        names = ", ".join(missing)
        raise ValueError(f"Missing required .env values: {names}")

    return Settings(
        client_id=required_vars["YAHOO_CLIENT_ID"] or "",
        client_secret=required_vars["YAHOO_CLIENT_SECRET"] or "",
        redirect_uri=required_vars["YAHOO_REDIRECT_URI"] or "",
        league_id=required_vars["YAHOO_LEAGUE_ID"] or "",
        team_id=required_vars["YAHOO_TEAM_ID"] or "",
        opponent_mode=os.getenv("YAHOO_OPPONENT_MODE", "auto").strip().lower(),
        external_injury_source=os.getenv("EXTERNAL_INJURY_SOURCE", "espn").strip().lower(),
        manual_track_players=os.getenv("MANUAL_TRACK_PLAYERS", "Paul George"),
        output_path=output_path,
        token_path=token_path,
    )
