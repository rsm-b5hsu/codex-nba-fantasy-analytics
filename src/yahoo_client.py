from __future__ import annotations

import time
from typing import Any

import requests

from src.yahoo_auth import YahooAuth


BASE_URL = "https://fantasysports.yahooapis.com/fantasy/v2"


def walk_nodes(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk_nodes(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk_nodes(item)


def node_to_pairs(node: Any) -> dict[str, Any]:
    pairs: dict[str, Any] = {}
    if isinstance(node, list):
        for item in node:
            if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str):
                pairs[item[0]] = item[1]
            elif isinstance(item, dict):
                pairs.update(item)
    elif isinstance(node, dict):
        pairs.update(node)
    return pairs


class YahooClient:
    def __init__(self, auth: YahooAuth):
        self.auth = auth
        self.session = requests.Session()
        self.tokens = self._ensure_tokens()

    def _ensure_tokens(self) -> dict[str, Any]:
        tokens = self.auth.load_tokens()
        if not tokens:
            raise RuntimeError("No OAuth tokens found. Run initial auth flow first.")
        if self.auth.is_expired(tokens):
            refresh_token = tokens.get("refresh_token")
            if not refresh_token:
                raise RuntimeError("Refresh token missing. Re-run OAuth auth flow.")
            tokens = self.auth.refresh_tokens(refresh_token)
        return tokens

    def _headers(self) -> dict[str, str]:
        access_token = self.tokens.get("access_token")
        return {"Authorization": f"Bearer {access_token}"}

    def get(self, path: str, retries: int = 2) -> dict[str, Any]:
        url = f"{BASE_URL}/{path.lstrip('/')}"
        params = {"format": "json"}

        for attempt in range(retries + 1):
            response = self.session.get(url, headers=self._headers(), params=params, timeout=30)

            if response.status_code == 401 and attempt < retries:
                refresh_token = self.tokens.get("refresh_token")
                if not refresh_token:
                    break
                self.tokens = self.auth.refresh_tokens(refresh_token)
                continue

            if response.status_code >= 500 and attempt < retries:
                time.sleep(1.25 * (attempt + 1))
                continue

            if response.status_code != 200:
                raise RuntimeError(f"Yahoo API error ({response.status_code}) on {path}: {response.text}")

            return response.json()

        raise RuntimeError(f"Failed Yahoo API call after retries: {path}")

    def get_user_nba_teams(self) -> list[dict[str, str]]:
        payload = self.get("users;use_login=1/games;game_codes=nba/teams")
        teams: list[dict[str, str]] = []
        for node in walk_nodes(payload):
            if not isinstance(node, dict):
                continue
            team_key = str(node.get("team_key", ""))
            team_id = str(node.get("team_id", ""))
            name = str(node.get("name", ""))
            if not team_key:
                continue

            league_key = ""
            if ".t." in team_key:
                league_key = team_key.split(".t.")[0]
            if not team_id and ".t." in team_key:
                team_id = team_key.split(".t.")[-1]

            if league_key:
                teams.append(
                    {
                        "team_key": team_key,
                        "league_key": league_key,
                        "team_id": team_id,
                        "name": name,
                    }
                )
        # Deduplicate because walk_nodes may encounter the same team node multiple times.
        deduped: dict[str, dict[str, str]] = {t["team_key"]: t for t in teams}
        teams = list(deduped.values())
        return teams

    def resolve_team_and_league_key(self, league_id: str, team_id: str) -> tuple[str, str]:
        teams = self.get_user_nba_teams()
        for team in teams:
            league_key = team["league_key"]
            if league_key.endswith(f".l.{league_id}") and team["team_id"] == str(team_id):
                return team["team_key"], league_key
        raise RuntimeError(f"Could not find league/team for league_id={league_id}, team_id={team_id}.")
