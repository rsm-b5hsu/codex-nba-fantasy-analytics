from __future__ import annotations

import warnings
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pandas as pd

from src.yahoo_client import YahooClient, node_to_pairs, walk_nodes


@dataclass
class MatchupContext:
    league_key: str
    my_team_key: str
    opponent_team_key: str
    week: int | None
    week_start: str | None
    week_end: str | None


TRACKED_STAT_IDS = {
    "0",      # GP in baseline windows
    "3",      # FGA
    "4",      # FGM
    "5",      # FG%
    "6",      # FTA
    "7",      # FTM
    "8",      # FT%
    "10",     # 3PTM
    "12",     # PTS
    "15",     # REB
    "16",     # AST
    "17",     # ST
    "18",     # BLK
    "19",     # TO
    "9004003",  # FGM/FGA combined
    "9007006",  # FTM/FTA combined
}


def _flatten_entity(entity: Any) -> dict[str, Any]:
    pairs: dict[str, Any] = {}
    if isinstance(entity, dict):
        for k, v in entity.items():
            pairs[k] = v
    elif isinstance(entity, list):
        for item in entity:
            if isinstance(item, dict):
                pairs.update(item)
            elif isinstance(item, list):
                pairs.update(_flatten_entity(item))
    return pairs


def _team_id_from_key(team_key: str) -> str:
    # team key format: <game>.l.<league>.t.<team_id>
    return team_key.split(".t.")[-1] if ".t." in team_key else ""


def _extract_team_name_map(payload: dict[str, Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    for node in walk_nodes(payload):
        if not isinstance(node, dict) or "team" not in node:
            continue
        team_data = _flatten_entity(node["team"])
        team_key = str(team_data.get("team_key", ""))
        name = str(team_data.get("name", ""))
        if team_key:
            names[team_key] = name
    return names


def _extract_matchups(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for node in walk_nodes(payload):
        if "matchup" not in node:
            continue
        raw_matchup = node["matchup"]
        matchup = node_to_pairs(raw_matchup)
        team_keys: list[str] = []
        for tnode in walk_nodes(raw_matchup):
            if isinstance(tnode, dict) and "team_key" in tnode:
                key = str(tnode.get("team_key", ""))
                if key:
                    team_keys.append(key)
        team_keys = list(dict.fromkeys(team_keys))
        if team_keys:
            out.append(
                {
                    "week": matchup.get("week"),
                    "week_start": matchup.get("week_start"),
                    "week_end": matchup.get("week_end"),
                    "team_keys": team_keys,
                }
            )
    return out


def get_current_matchup_context(client: YahooClient, league_key: str, my_team_key: str) -> MatchupContext:
    payload = client.get(f"league/{league_key}/scoreboard")
    matchups = _extract_matchups(payload)

    for matchup in matchups:
        keys = matchup["team_keys"]
        if my_team_key in keys and len(keys) >= 2:
            opponent = keys[0] if keys[1] == my_team_key else keys[1]
            week = matchup.get("week")
            week_int = int(week) if str(week).isdigit() else None
            return MatchupContext(
                league_key=league_key,
                my_team_key=my_team_key,
                opponent_team_key=opponent,
                week=week_int,
                week_start=matchup.get("week_start"),
                week_end=matchup.get("week_end"),
            )

    raise RuntimeError("Could not find current matchup for your team in Yahoo scoreboard.")


def get_matchup_context(
    client: YahooClient,
    league_key: str,
    my_team_key: str,
    week: int | None = None,
    opponent_team_id: str | None = None,
) -> MatchupContext:
    path = f"league/{league_key}/scoreboard"
    if week is not None:
        path = f"league/{league_key}/scoreboard;week={week}"
    payload = client.get(path)
    matchups = _extract_matchups(payload)

    preferred_opp_key = f"{league_key}.t.{opponent_team_id}" if opponent_team_id else None

    for matchup in matchups:
        keys = matchup["team_keys"]
        if my_team_key not in keys or len(keys) < 2:
            continue
        opponent = keys[0] if keys[1] == my_team_key else keys[1]

        if preferred_opp_key and opponent != preferred_opp_key:
            continue

        week_val = matchup.get("week")
        week_int = int(week_val) if str(week_val).isdigit() else week
        return MatchupContext(
            league_key=league_key,
            my_team_key=my_team_key,
            opponent_team_key=opponent,
            week=week_int,
            week_start=matchup.get("week_start"),
            week_end=matchup.get("week_end"),
        )

    if preferred_opp_key:
        raise RuntimeError(
            f"Could not find matchup for your team vs opponent team_id={opponent_team_id} "
            f"in week={week if week is not None else 'current'}."
        )
    raise RuntimeError(f"Could not find your matchup in week={week if week is not None else 'current'}.")


def get_team_roster(client: YahooClient, team_key: str) -> pd.DataFrame:
    payload = client.get(f"team/{team_key}/roster/players")
    rows: list[dict[str, Any]] = []

    for node in walk_nodes(payload):
        if not isinstance(node, dict) or "player" not in node:
            continue
        p = _flatten_entity(node["player"])
        if "player_key" not in p:
            continue
        name_block = p.get("name")
        first = ""
        last = ""
        if isinstance(name_block, list):
            name_pairs = node_to_pairs(name_block)
            first = str(name_pairs.get("first", ""))
            last = str(name_pairs.get("last", ""))
        elif isinstance(name_block, dict):
            first = str(name_block.get("first", ""))
            last = str(name_block.get("last", ""))
        elif isinstance(name_block, str):
            # Some payload shapes provide full display name directly.
            first = name_block

        selected_pos = ""
        selected_block = p.get("selected_position")
        if isinstance(selected_block, list):
            selected_pos = str(node_to_pairs(selected_block).get("position", ""))
        elif isinstance(selected_block, dict):
            selected_pos = str(selected_block.get("position", ""))

        rows.append(
            {
                "player_key": str(p.get("player_key", "")),
                "player_id": str(p.get("player_id", "")),
                "name": f"{first} {last}".strip() or str(p.get("name", "")),
                "editorial_team_abbr": str(p.get("editorial_team_abbr", "")),
                "display_position": str(p.get("display_position", "")),
                "selected_position": selected_pos,
                "status": str(p.get("status", "")),
            }
        )

    df = pd.DataFrame(rows).drop_duplicates(subset=["player_key"])
    return df.sort_values(by=["name"]).reset_index(drop=True)


def get_available_players(
    client: YahooClient,
    league_key: str,
    limit: int = 120,
    page_size: int = 25,
    sort_key: str = "AR",
    status_filter: str = "FA",
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    fetched = 0
    start = 0

    while fetched < limit:
        count = min(page_size, max(limit - fetched, 1))
        payload = client.get(
            f"league/{league_key}/players;status={status_filter};sort={sort_key};start={start};count={count}/percent_owned"
        )
        page_rows = 0

        for node in walk_nodes(payload):
            if not isinstance(node, dict) or "player" not in node:
                continue
            p = _flatten_entity(node["player"])
            player_key = str(p.get("player_key", ""))
            if not player_key:
                continue

            name_block = p.get("name")
            first = ""
            last = ""
            if isinstance(name_block, dict):
                first = str(name_block.get("first", ""))
                last = str(name_block.get("last", ""))
            elif isinstance(name_block, list):
                name_pairs = node_to_pairs(name_block)
                first = str(name_pairs.get("first", ""))
                last = str(name_pairs.get("last", ""))

            percent_owned = None
            percent_owned_delta = None
            po = p.get("percent_owned")
            if isinstance(po, dict):
                percent_owned = po.get("value")
                percent_owned_delta = po.get("delta")
            elif isinstance(po, list):
                po_pairs = node_to_pairs(po)
                percent_owned = po_pairs.get("value")
                percent_owned_delta = po_pairs.get("delta")

            rows.append(
                {
                    "player_key": player_key,
                    "player_id": str(p.get("player_id", "")),
                    "name": f"{first} {last}".strip() or str(p.get("name", "")),
                    "editorial_team_abbr": str(p.get("editorial_team_abbr", "")),
                    "display_position": str(p.get("display_position", "")),
                    "status": str(p.get("status", "")),
                    "status_full": str(p.get("status_full", "")),
                    "injury_note": str(p.get("injury_note", "")),
                    "has_player_notes": str(p.get("has_player_notes", "")),
                    "has_recent_player_notes": str(p.get("has_recent_player_notes", "")),
                    "player_notes_last_timestamp": p.get("player_notes_last_timestamp"),
                    "percent_owned": percent_owned,
                    "percent_owned_delta": percent_owned_delta,
                }
            )
            page_rows += 1

        fetched += page_rows
        if page_rows == 0:
            break
        start += page_rows

    df = pd.DataFrame(rows).drop_duplicates(subset=["player_key"])
    return df.reset_index(drop=True)


def search_players_by_name(
    client: YahooClient,
    league_key: str,
    names: list[str],
    count: int = 15,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for raw_name in names:
        name = str(raw_name).strip()
        if not name:
            continue
        payload = client.get(
            f"league/{league_key}/players;search={name};start=0;count={count}/percent_owned"
        )
        for node in walk_nodes(payload):
            if not isinstance(node, dict) or "player" not in node:
                continue
            p = _flatten_entity(node["player"])
            player_key = str(p.get("player_key", ""))
            if not player_key:
                continue

            name_block = p.get("name")
            first = ""
            last = ""
            if isinstance(name_block, dict):
                first = str(name_block.get("first", ""))
                last = str(name_block.get("last", ""))
            elif isinstance(name_block, list):
                name_pairs = node_to_pairs(name_block)
                first = str(name_pairs.get("first", ""))
                last = str(name_pairs.get("last", ""))
            display_name = f"{first} {last}".strip() or str(p.get("name", ""))
            if name.lower() not in display_name.lower():
                continue

            percent_owned = None
            percent_owned_delta = None
            po = p.get("percent_owned")
            if isinstance(po, dict):
                percent_owned = po.get("value")
                percent_owned_delta = po.get("delta")
            elif isinstance(po, list):
                po_pairs = node_to_pairs(po)
                percent_owned = po_pairs.get("value")
                percent_owned_delta = po_pairs.get("delta")

            rows.append(
                {
                    "player_key": player_key,
                    "player_id": str(p.get("player_id", "")),
                    "name": display_name,
                    "editorial_team_abbr": str(p.get("editorial_team_abbr", "")),
                    "display_position": str(p.get("display_position", "")),
                    "status": str(p.get("status", "")),
                    "status_full": str(p.get("status_full", "")),
                    "injury_note": str(p.get("injury_note", "")),
                    "has_player_notes": str(p.get("has_player_notes", "")),
                    "has_recent_player_notes": str(p.get("has_recent_player_notes", "")),
                    "player_notes_last_timestamp": p.get("player_notes_last_timestamp"),
                    "percent_owned": percent_owned,
                    "percent_owned_delta": percent_owned_delta,
                    "force_track": True,
                }
            )

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).drop_duplicates(subset=["player_key"]).reset_index(drop=True)


def get_player_notes_text(
    client: YahooClient,
    league_key: str,
    player_keys: list[str],
    chunk_size: int = 20,
) -> pd.DataFrame:
    if not player_keys:
        return pd.DataFrame(columns=["player_key", "player_note_text", "note_source_available"])

    rows: list[dict[str, Any]] = []
    dedup_keys = list(dict.fromkeys([str(k) for k in player_keys if str(k)]))

    for chunk in _chunked(dedup_keys, chunk_size):
        keys_csv = ",".join(chunk)
        payload = client.get(f"league/{league_key}/players;player_keys={keys_csv}/player_notes")

        for node in walk_nodes(payload):
            if not isinstance(node, dict) or "player" not in node:
                continue
            p = _flatten_entity(node["player"])
            player_key = str(p.get("player_key", ""))
            if not player_key:
                continue

            # Yahoo Fantasy often does not expose full note bodies in this resource.
            # Keep a best-effort extraction for future-proofing.
            note_candidates: list[str] = []
            for k, v in p.items():
                lk = str(k).lower()
                if "note" not in lk:
                    continue
                if not isinstance(v, str):
                    continue
                sv = v.strip()
                if not sv:
                    continue
                if lk in {"injury_note"}:
                    continue
                if sv.isdigit():
                    continue
                note_candidates.append(sv)

            has_notes = str(p.get("has_player_notes", "")).strip().lower() in {"1", "true", "yes"}
            rows.append(
                {
                    "player_key": player_key,
                    "player_note_text": " | ".join(dict.fromkeys(note_candidates)),
                    "note_source_available": bool(has_notes),
                }
            )

    if not rows:
        return pd.DataFrame(columns=["player_key", "player_note_text", "note_source_available"])

    return pd.DataFrame(rows).drop_duplicates(subset=["player_key"]).reset_index(drop=True)


def get_matchup_team_stats(client: YahooClient, league_key: str, week: int | None) -> pd.DataFrame:
    path = f"league/{league_key}/scoreboard"
    if week is not None:
        path = f"league/{league_key}/scoreboard;week={week}"
    payload = client.get(path)
    team_name_map = _extract_team_name_map(payload)

    rows: list[dict[str, Any]] = []
    for node in walk_nodes(payload):
        if not isinstance(node, dict) or "team" not in node:
            continue
        team_data = _flatten_entity(node["team"])
        if "team_key" not in team_data or "team_stats" not in team_data:
            continue
        team_key = str(team_data.get("team_key", ""))
        team_stats = team_data.get("team_stats")
        if not team_key or not team_stats:
            continue

        for stat_node in walk_nodes(team_stats):
            if "stat" not in stat_node:
                continue
            stat = node_to_pairs(stat_node["stat"])
            stat_id = str(stat.get("stat_id", ""))
            value = stat.get("value")
            if stat_id == "":
                continue
            rows.append(
                {
                    "team_key": team_key,
                    "team_id": _team_id_from_key(team_key),
                    "team_name": team_name_map.get(team_key, ""),
                    "stat_id": stat_id,
                    "value": value,
                }
            )

    return pd.DataFrame(rows)


def _chunked(values: list[str], size: int) -> list[list[str]]:
    return [values[i : i + size] for i in range(0, len(values), size)]


def _extract_player_stats_rows(payload: dict[str, Any], source: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for node in walk_nodes(payload):
        if not isinstance(node, dict) or "player" not in node:
            continue
        player_data = _flatten_entity(node["player"])
        if "player_key" not in player_data:
            continue
        player_key = str(player_data.get("player_key", ""))
        if not player_key:
            continue

        name_block = player_data.get("name")
        first = ""
        last = ""
        if isinstance(name_block, list):
            name_pairs = node_to_pairs(name_block)
            first = str(name_pairs.get("first", ""))
            last = str(name_pairs.get("last", ""))
        elif isinstance(name_block, dict):
            first = str(name_block.get("first", ""))
            last = str(name_block.get("last", ""))
        name = f"{first} {last}".strip()

        player_stats = player_data.get("player_stats")
        for stat_node in walk_nodes(player_stats):
            if "stat" not in stat_node:
                continue
            stat = node_to_pairs(stat_node["stat"])
            stat_id = str(stat.get("stat_id", ""))
            if stat_id not in TRACKED_STAT_IDS:
                continue
            rows.append(
                {
                    "player_key": player_key,
                    "player_id": str(player_data.get("player_id", "")),
                    "name": name,
                    "stat_id": stat_id,
                    "value": stat.get("value"),
                    "source": source,
                }
            )
    return rows


def _fetch_player_stats(
    client: YahooClient,
    player_keys: list[str],
    stat_path_suffix: str,
    source: str,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    unique_keys = [k for k in dict.fromkeys(player_keys) if k]
    if not unique_keys:
        return pd.DataFrame()

    for chunk in _chunked(unique_keys, 20):
        keys_arg = ",".join(chunk)
        payload = client.get(f"players;player_keys={keys_arg}/stats;{stat_path_suffix}")
        rows.extend(_extract_player_stats_rows(payload, source=source))

    return pd.DataFrame(rows)


def get_player_week_stats(client: YahooClient, player_keys: list[str], week: int | None) -> pd.DataFrame:
    # Kept for backward compatibility; player-key endpoint can return empty in some leagues.
    suffix = "type=week"
    if week is not None:
        suffix = f"type=week;week={week}"
    return _fetch_player_stats(client, player_keys, stat_path_suffix=suffix, source="current_week")


def get_team_week_player_stats(client: YahooClient, team_key: str, week: int | None) -> pd.DataFrame:
    path = f"team/{team_key}/roster/players/stats;type=week"
    if week is not None:
        path = f"team/{team_key}/roster/players/stats;type=week;week={week}"
    payload = client.get(path)
    rows = _extract_player_stats_rows(payload, source="current_week")
    return pd.DataFrame(rows)


def get_player_last_30d_stats(client: YahooClient, player_keys: list[str]) -> pd.DataFrame:
    # Yahoo supports "lastmonth" in many fantasy sport contexts. If unavailable for a league,
    # caller should catch and fallback to season averages.
    return _fetch_player_stats(client, player_keys, stat_path_suffix="type=lastmonth", source="last_30d")


def get_player_season_avg_stats(client: YahooClient, player_keys: list[str]) -> pd.DataFrame:
    return _fetch_player_stats(client, player_keys, stat_path_suffix="type=season", source="season")


def get_player_date_range_stats(
    client: YahooClient,
    player_keys: list[str],
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    suffix = f"type=date;date={start_date};date_to={end_date}"
    return _fetch_player_stats(client, player_keys, stat_path_suffix=suffix, source=f"date_{start_date}_{end_date}")


def get_player_last_n_days_stats(
    client: YahooClient,
    player_keys: list[str],
    days: int = 14,
    end_date: date | None = None,
) -> pd.DataFrame:
    if not player_keys:
        return pd.DataFrame(columns=["player_key", "stat_id", "value"])
    if days <= 0:
        return pd.DataFrame(columns=["player_key", "stat_id", "value"])

    end = end_date or date.today()
    dates = [end - timedelta(days=i) for i in range(days)]
    parts: list[pd.DataFrame] = []
    for d in dates:
        daily = _fetch_player_stats(
            client,
            player_keys,
            stat_path_suffix=f"type=date;date={d.isoformat()}",
            source=f"date_{d.isoformat()}",
        )
        if not daily.empty:
            parts.append(daily)

    if not parts:
        return pd.DataFrame(columns=["player_key", "stat_id", "value"])

    all_daily = pd.concat(parts, ignore_index=True)
    all_daily["value_num"] = pd.to_numeric(all_daily["value"], errors="coerce")
    agg = all_daily.groupby(["player_key", "stat_id"], as_index=False)["value_num"].sum(min_count=1)
    agg = agg.rename(columns={"value_num": "value"})
    return agg


def get_player_date_window_aggregate_stats(
    client: YahooClient,
    player_keys: list[str],
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    if not player_keys:
        return pd.DataFrame(columns=["player_key", "stat_id", "value"])

    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except ValueError:
        return pd.DataFrame(columns=["player_key", "stat_id", "value"])
    if end < start:
        return pd.DataFrame(columns=["player_key", "stat_id", "value"])

    parts: list[pd.DataFrame] = []
    d = start
    while d <= end:
        daily = _fetch_player_stats(
            client,
            player_keys,
            stat_path_suffix=f"type=date;date={d.isoformat()}",
            source=f"date_{d.isoformat()}",
        )
        if not daily.empty:
            parts.append(daily)
        d += timedelta(days=1)

    if not parts:
        return pd.DataFrame(columns=["player_key", "stat_id", "value"])

    all_daily = pd.concat(parts, ignore_index=True)
    all_daily["value_num"] = pd.to_numeric(all_daily["value"], errors="coerce")
    agg = all_daily.groupby(["player_key", "stat_id"], as_index=False)["value_num"].sum(min_count=1)
    agg = agg.rename(columns={"value_num": "value"})
    return agg


def get_player_season_stats(client: YahooClient, player_keys: list[str], season: int | None = None) -> pd.DataFrame:
    suffix = "type=season"
    source = "season_current"
    if season is not None:
        suffix = f"type=season;season={season}"
        source = f"season_{season}"
    return _fetch_player_stats(client, player_keys, stat_path_suffix=suffix, source=source)


def get_league_season_year(client: YahooClient, league_key: str) -> int | None:
    payload = client.get(f"league/{league_key}")
    for node in walk_nodes(payload):
        if not isinstance(node, dict):
            continue
        if "league_key" in node and str(node.get("league_key")) == league_key:
            season = str(node.get("season", "")).strip()
            if season.isdigit():
                return int(season)
    return None


def estimate_games_remaining_by_team(
    week_end: str | None,
    team_abbrs: list[str],
    week_start: str | None = None,
) -> pd.DataFrame:
    # Lightweight schedule estimate from NBA public schedule feed.
    import requests

    rows: list[dict[str, Any]] = []
    unique_teams = sorted({abbr for abbr in team_abbrs if abbr})
    if not unique_teams:
        return pd.DataFrame(columns=["editorial_team_abbr", "games_remaining"])

    games_remaining = {abbr: 0 for abbr in unique_teams}
    try:
        schedule_url = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"
        payload = requests.get(schedule_url, timeout=30).json()
        today = date.today()
        end_date = date.fromisoformat(week_end) if week_end else today + timedelta(days=6)
        start_date = date.fromisoformat(week_start) if week_start else today
        # For current/past weeks, remaining window starts today.
        # For future weeks, count from that future week start.
        window_start = max(today, start_date)

        game_dates = payload.get("leagueSchedule", {}).get("gameDates", [])
        now_utc = datetime.now(timezone.utc)
        for game_day in game_dates:
            game_date_raw = str(game_day.get("gameDate", ""))
            game_date: date | None = None
            try:
                if "/" in game_date_raw:
                    game_date = datetime.strptime(game_date_raw.split(" ")[0], "%m/%d/%Y").date()
                else:
                    game_date = date.fromisoformat(game_date_raw.split("T")[0])
            except ValueError:
                continue
            if game_date is None:
                continue
            if game_date < window_start or game_date > end_date:
                continue
            for game in game_day.get("games", []):
                # Do not count a game that has already started today.
                if game_date == today:
                    game_utc_raw = str(game.get("gameDateTimeUTC", ""))
                    if game_utc_raw:
                        try:
                            game_utc = datetime.fromisoformat(game_utc_raw.replace("Z", "+00:00"))
                            if game_utc <= now_utc:
                                continue
                        except ValueError:
                            status_text = str(game.get("gameStatusText", "")).strip().lower()
                            if status_text and "scheduled" not in status_text:
                                continue
                    else:
                        status_text = str(game.get("gameStatusText", "")).strip().lower()
                        if status_text and "scheduled" not in status_text:
                            continue

                home = game.get("homeTeam", {}).get("teamTricode", "")
                away = game.get("awayTeam", {}).get("teamTricode", "")
                if home in games_remaining:
                    games_remaining[home] += 1
                if away in games_remaining:
                    games_remaining[away] += 1
    except Exception as exc:
        # Non-fatal: keep zeros if schedule feed is unavailable.
        warnings.warn(f"NBA schedule fetch failed; games_remaining will default to 0: {exc}")

    for abbr, count in games_remaining.items():
        rows.append({"editorial_team_abbr": abbr, "games_remaining": count})
    return pd.DataFrame(rows)


def get_team_play_days_for_week(
    week_start: str | None,
    week_end: str | None,
    team_abbrs: list[str],
) -> pd.DataFrame:
    import requests

    teams = sorted({abbr for abbr in team_abbrs if abbr})
    cols = ["editorial_team_abbr", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    if not teams:
        return pd.DataFrame(columns=cols)

    try:
        schedule_url = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"
        payload = requests.get(schedule_url, timeout=30).json()
        start_date = date.fromisoformat(week_start) if week_start else date.today()
        end_date = date.fromisoformat(week_end) if week_end else start_date + timedelta(days=6)

        day_map = {abbr: set() for abbr in teams}
        game_dates = payload.get("leagueSchedule", {}).get("gameDates", [])
        for game_date in game_dates:
            d_str = game_date.get("gameDate")
            if not d_str:
                continue
            try:
                g_date = date.fromisoformat(d_str)
            except ValueError:
                try:
                    g_date = datetime.strptime(d_str, "%m/%d/%Y %H:%M:%S").date()
                except ValueError:
                    try:
                        g_date = datetime.strptime(d_str, "%m/%d/%Y").date()
                    except ValueError:
                        continue
            if g_date < start_date or g_date > end_date:
                continue

            dow = g_date.strftime("%a")
            if dow not in {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}:
                continue

            for game in game_date.get("games", []):
                away = str(game.get("awayTeam", {}).get("teamTricode", ""))
                home = str(game.get("homeTeam", {}).get("teamTricode", ""))
                if away in day_map:
                    day_map[away].add(dow)
                if home in day_map:
                    day_map[home].add(dow)

        rows: list[dict[str, Any]] = []
        day_cols = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        for abbr in teams:
            row = {"editorial_team_abbr": abbr}
            for d in day_cols:
                row[d] = 1 if d in day_map.get(abbr, set()) else 0
            rows.append(row)
        return pd.DataFrame(rows)
    except Exception as exc:
        warnings.warn(f"NBA play-days fetch failed; day flags will default to 0: {exc}")
        rows = []
        for abbr in teams:
            rows.append(
                {
                    "editorial_team_abbr": abbr,
                    "Mon": 0,
                    "Tue": 0,
                    "Wed": 0,
                    "Thu": 0,
                    "Fri": 0,
                    "Sat": 0,
                    "Sun": 0,
                }
            )
        return pd.DataFrame(rows)
