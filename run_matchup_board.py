from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from src.config import load_settings
from src.data_fetch import (
    estimate_games_remaining_by_team,
    get_league_season_year,
    get_matchup_context,
    get_player_date_window_aggregate_stats,
    get_player_last_30d_stats,
    get_player_season_stats,
    get_player_season_avg_stats,
    get_team_roster,
    get_team_week_player_stats,
)
from src.output_writer import write_matchup_board_only
from src.projections import build_player_projection_table
from src.yahoo_auth import YahooAuth
from src.yahoo_client import YahooClient


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate Matchup Board for a specific week/opponent.")
    parser.add_argument("--week", type=int, required=True, help="Yahoo matchup week number (example: 18)")
    parser.add_argument("--team-id", type=str, default="", help="Single-team mode: auto-detect opponent from that week")
    parser.add_argument("--my-team-id", type=str, default="", help="Your team id for scheduled-matchup mode")
    parser.add_argument("--opponent-team-id", type=str, default="", help="Opponent team id")
    parser.add_argument("--team-a-id", type=str, default="", help="Any-team mode: first team id")
    parser.add_argument("--team-b-id", type=str, default="", help="Any-team mode: second team id")
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Optional output path. Default: output/matchup_board_week<week>_opp<id>.xlsx",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    settings = load_settings()

    auth = YahooAuth(
        client_id=settings.client_id,
        client_secret=settings.client_secret,
        redirect_uri=settings.redirect_uri,
        token_path=settings.token_path,
    )
    if not auth.load_tokens():
        raise RuntimeError("No OAuth token found. Run python run_manual.py once first.")

    client = YahooClient(auth)
    # Resolve league key from your configured team (works for the whole league).
    _, base_league_key = client.resolve_team_and_league_key(
        league_id=settings.league_id, team_id=settings.team_id
    )
    if bool(args.team_a_id) != bool(args.team_b_id):
        raise RuntimeError("Use both --team-a-id and --team-b-id together.")

    if args.team_a_id and args.team_b_id:
        # Any-team mode: not limited to user's own team.
        league_key = base_league_key
        team_a_key = f"{league_key}.t.{args.team_a_id}"
        team_b_key = f"{league_key}.t.{args.team_b_id}"
        matchup = get_matchup_context(
            client=client,
            league_key=league_key,
            my_team_key=team_a_key,
            week=args.week,
            opponent_team_id=args.team_b_id,
        )
        left_team_key = matchup.my_team_key
        right_team_key = matchup.opponent_team_key
        output_default = f"output/matchup_board_week{args.week}_t{args.team_a_id}_vs_t{args.team_b_id}.xlsx"
    else:
        # Single-team auto-opponent mode (team-id), or my-team/opponent mode.
        base_team_id = args.team_id or args.my_team_id or settings.team_id
        league_key = base_league_key
        my_team_key = f"{league_key}.t.{base_team_id}"
        matchup = get_matchup_context(
            client=client,
            league_key=league_key,
            my_team_key=my_team_key,
            week=args.week,
            opponent_team_id=(args.opponent_team_id or None),
        )
        left_team_key = matchup.my_team_key
        right_team_key = matchup.opponent_team_key
        right_team_id = right_team_key.split(".t.")[-1]
        output_default = f"output/matchup_board_week{args.week}_t{base_team_id}_vs_t{right_team_id}.xlsx"

    my_roster = get_team_roster(client, left_team_key)
    opp_roster = get_team_roster(client, right_team_key)
    all_player_keys = my_roster["player_key"].tolist() + opp_roster["player_key"].tolist()

    week_start_dt = date.fromisoformat(matchup.week_start) if matchup.week_start else None
    week_end_dt = date.fromisoformat(matchup.week_end) if matchup.week_end else None
    today = date.today()
    is_future_week = bool(week_start_dt and week_start_dt > today)
    is_current_week = bool(week_start_dt and week_end_dt and week_start_dt <= today <= week_end_dt)

    if is_future_week:
        # Future weeks should not have "Now" stats yet.
        current_week_player_stats = pd.DataFrame(columns=["player_key", "stat_id", "value"])
    elif is_current_week and matchup.week_start:
        # Use daily aggregate through yesterday to avoid Yahoo week endpoint placeholder values.
        yesterday = today - timedelta(days=1)
        start_date = date.fromisoformat(matchup.week_start)
        if yesterday >= start_date:
            current_week_player_stats = get_player_date_window_aggregate_stats(
                client,
                all_player_keys,
                start_date=start_date.isoformat(),
                end_date=yesterday.isoformat(),
            )
        else:
            current_week_player_stats = pd.DataFrame(columns=["player_key", "stat_id", "value"])
    else:
        current_week_player_stats = pd.concat(
            [
                get_team_week_player_stats(client, left_team_key, matchup.week),
                get_team_week_player_stats(client, right_team_key, matchup.week),
            ],
            ignore_index=True,
        ).drop_duplicates(subset=["player_key", "stat_id"], keep="first")

    baseline_label = "last30"
    try:
        baseline_player_stats = get_player_last_30d_stats(client, all_player_keys)
    except Exception:
        baseline_player_stats = get_player_season_avg_stats(client, all_player_keys)
        baseline_label = "season"
    cold_start_keys: set[str] = set()
    if baseline_label == "last30":
        league_season = get_league_season_year(client, matchup.league_key)
        if league_season is None:
            league_season = 2025
        season_current_stats = get_player_season_stats(client, all_player_keys, season=league_season)

        count_ids = {"10", "12", "15", "16", "17", "18", "19"}

        def totals_by_player(df: pd.DataFrame, ids: set[str]) -> pd.Series:
            if df.empty:
                return pd.Series(dtype=float)
            x = df[df["stat_id"].astype(str).isin(ids)].copy()
            x["val"] = pd.to_numeric(x["value"], errors="coerce").fillna(0.0)
            return x.groupby("player_key")["val"].sum()

        def games_by_player(df: pd.DataFrame) -> pd.Series:
            if df.empty:
                return pd.Series(dtype=float)
            x = df[df["stat_id"].astype(str) == "0"][["player_key", "value"]].copy()
            x["gp"] = pd.to_numeric(x["value"], errors="coerce").fillna(0.0)
            return x.groupby("player_key")["gp"].max()

        last30_tot = totals_by_player(baseline_player_stats, count_ids)
        season_tot = totals_by_player(season_current_stats, count_ids)
        last30_gp = games_by_player(baseline_player_stats)

        fallback_keys = {
            k
            for k in season_tot.index
            if season_tot.get(k, 0.0) > 0.0 and last30_tot.get(k, 0.0) <= 0.0
        }
        if fallback_keys:
            baseline_player_stats = pd.concat(
                [
                    baseline_player_stats[~baseline_player_stats["player_key"].isin(fallback_keys)],
                    season_current_stats[season_current_stats["player_key"].isin(fallback_keys)],
                ],
                ignore_index=True,
            )

        status_df = pd.concat(
            [
                my_roster[["player_key", "status"]],
                opp_roster[["player_key", "status"]],
            ],
            ignore_index=True,
        ).drop_duplicates(subset=["player_key"])
        status_df["status_u"] = status_df["status"].fillna("").astype(str).str.upper().str.strip()
        return_status_keys = set(
            status_df[
                status_df["status_u"].str.contains("INJ")
                | status_df["status_u"].str.startswith("GTD")
                | status_df["status_u"].str.startswith("O")
            ]["player_key"].tolist()
        )
        # Gate low-GP cold-start on active injury/availability flags (matches run_manual.py logic).
        low_gp_keys = {k for k in return_status_keys if season_tot.get(k, 0.0) > 0.0 and last30_gp.get(k, 0.0) <= 3.0}
        cold_start_keys = return_status_keys.union(low_gp_keys).union(fallback_keys)

    games_remaining_df = estimate_games_remaining_by_team(
        week_end=matchup.week_end,
        week_start=matchup.week_start,
        team_abbrs=(my_roster["editorial_team_abbr"].tolist() + opp_roster["editorial_team_abbr"].tolist()),
    )

    my_player_proj = build_player_projection_table(
        roster_df=my_roster,
        current_week_stats_df=current_week_player_stats,
        baseline_stats_df=baseline_player_stats,
        games_remaining_df=games_remaining_df,
        baseline_label=baseline_label,
        apply_single_game_out=is_current_week,
        cold_start_player_keys=cold_start_keys,
    )
    opp_player_proj = build_player_projection_table(
        roster_df=opp_roster,
        current_week_stats_df=current_week_player_stats,
        baseline_stats_df=baseline_player_stats,
        games_remaining_df=games_remaining_df,
        baseline_label=baseline_label,
        apply_single_game_out=is_current_week,
        cold_start_player_keys=cold_start_keys,
    )

    out_path = (
        Path(args.output)
        if args.output
        else Path(output_default)
    )

    write_matchup_board_only(
        output_path=out_path,
        player_proj_me=my_player_proj,
        player_proj_opp=opp_player_proj,
    )

    print(f"Generated: {out_path}")
    print(f"Week: {matchup.week}, Team A: {left_team_key}, Team B: {right_team_key}")


if __name__ == "__main__":
    main()
