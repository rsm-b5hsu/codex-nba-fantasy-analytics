from __future__ import annotations

import re
import unicodedata
from typing import Any

import pandas as pd
import requests


ESPN_NBA_INJURIES_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"


def normalize_name(name: str) -> str:
    x = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii")
    x = re.sub(r"[^a-z0-9 ]+", " ", x.lower())
    x = re.sub(r"\s+", " ", x).strip()
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    parts = [p for p in x.split(" ") if p and p not in suffixes]
    return " ".join(parts)


def fetch_espn_injury_updates(timeout: int = 20) -> pd.DataFrame:
    response = requests.get(ESPN_NBA_INJURIES_URL, timeout=timeout)
    response.raise_for_status()
    payload = response.json()

    rows: list[dict[str, Any]] = []
    teams = payload.get("injuries", [])
    for team in teams:
        team_abbr = str(team.get("abbreviation") or "")
        for item in team.get("injuries", []):
            athlete = item.get("athlete", {}) or {}
            details = item.get("details", {}) or {}
            notes = (athlete.get("notes", {}) or {}).get("items", []) or []

            name = str(athlete.get("displayName") or "").strip()
            if not name:
                continue

            short_comment = str(item.get("shortComment") or "").strip()
            long_comment = str(item.get("longComment") or "").strip()
            note_texts: list[str] = []
            for n in notes:
                if not isinstance(n, dict):
                    continue
                headline = str(n.get("headline") or "").strip()
                text = str(n.get("text") or "").strip()
                joined = " ".join([x for x in [headline, text] if x]).strip()
                if joined:
                    note_texts.append(joined)

            return_date = str(details.get("returnDate") or "").strip()
            status = str(item.get("status") or "").strip()
            update_ts = str(item.get("date") or "").strip()
            update_source = str((item.get("source") or {}).get("description") or "").strip()

            joined_note_text = " | ".join(dict.fromkeys([x for x in [short_comment, long_comment, *note_texts] if x]))
            external_return = return_date if return_date else ""

            rows.append(
                {
                    "name_norm": normalize_name(name),
                    "external_player_name": name,
                    "external_team_abbr": team_abbr,
                    "external_status": status,
                    "external_return_date": return_date,
                    "external_expected_return_time": external_return,
                    "external_note_text": joined_note_text,
                    "external_update_ts": update_ts,
                    "external_source": update_source or "ESPN",
                }
            )

    if not rows:
        return pd.DataFrame(
            columns=[
                "name_norm",
                "external_player_name",
                "external_team_abbr",
                "external_status",
                "external_return_date",
                "external_expected_return_time",
                "external_note_text",
                "external_update_ts",
                "external_source",
            ]
        )

    df = pd.DataFrame(rows)
    df = df.sort_values(by=["external_update_ts", "external_return_date"], ascending=[False, False], na_position="last")
    df = df.drop_duplicates(subset=["name_norm"], keep="first").reset_index(drop=True)
    return df
