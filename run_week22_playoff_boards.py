from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from src.config import load_settings
from src.data_fetch import (
    estimate_games_remaining_by_team,
    get_league_season_year,
    get_matchup_context,
    get_player_last_30d_stats,
    get_player_season_avg_stats,
    get_player_season_stats,
    get_team_roster,
    get_team_week_player_stats,
)
from src.output_writer import write_matchup_board_only
from src.projections import build_player_projection_table
from src.yahoo_auth import YahooAuth
from src.yahoo_client import YahooClient


WEEK = 22
MY_TEAM_ID = "1"
OPPONENT_TEAM_IDS = ["4", "5", "6", "8", "10", "11", "12"]


def _prepare_baseline(
    client: YahooClient,
    league_key: str,
    my_roster: pd.DataFrame,
    opp_roster: pd.DataFrame,
) -> tuple[pd.DataFrame, str, set[str]]:
    all_player_keys = my_roster["player_key"].tolist() + opp_roster["player_key"].tolist()

    baseline_label = "last30"
    try:
        baseline_player_stats = get_player_last_30d_stats(client, all_player_keys)
    except Exception:
        baseline_player_stats = get_player_season_avg_stats(client, all_player_keys)
        return baseline_player_stats, "season", set()

    league_season = get_league_season_year(client, league_key) or 2025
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
    low_gp_keys = {
        k for k in return_status_keys if season_tot.get(k, 0.0) > 0.0 and last30_gp.get(k, 0.0) <= 3.0
    }
    cold_start_keys = return_status_keys.union(low_gp_keys).union(fallback_keys)
    return baseline_player_stats, baseline_label, cold_start_keys


def main() -> None:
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
    _, league_key = client.resolve_team_and_league_key(
        league_id=settings.league_id, team_id=settings.team_id
    )

    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: list[str] = []

    team_a_key = f"{league_key}.t.{MY_TEAM_ID}"
    try:
        base_matchup = get_matchup_context(
            client=client,
            league_key=league_key,
            my_team_key=team_a_key,
            week=WEEK,
        )
        week_start = base_matchup.week_start
        week_end = base_matchup.week_end
        week_num = base_matchup.week
    except RuntimeError:
        prior_week = get_matchup_context(
            client=client,
            league_key=league_key,
            my_team_key=team_a_key,
            week=WEEK - 1,
        )
        prior_end = date.fromisoformat(prior_week.week_end)
        inferred_start = prior_end + timedelta(days=1)
        inferred_end = inferred_start + timedelta(days=6)
        week_start = inferred_start.isoformat()
        week_end = inferred_end.isoformat()
        week_num = WEEK

    for opp_team_id in OPPONENT_TEAM_IDS:
        opp_team_key = f"{league_key}.t.{opp_team_id}"
        my_roster = get_team_roster(client, team_a_key)
        opp_roster = get_team_roster(client, opp_team_key)

        baseline_player_stats, baseline_label, cold_start_keys = _prepare_baseline(
            client=client,
            league_key=league_key,
            my_roster=my_roster,
            opp_roster=opp_roster,
        )

        week_start_dt = date.fromisoformat(week_start) if week_start else None
        week_end_dt = date.fromisoformat(week_end) if week_end else None
        today = date.today()
        is_future_week = bool(week_start_dt and week_start_dt > today)
        is_current_week = bool(week_start_dt and week_end_dt and week_start_dt <= today <= week_end_dt)

        if is_future_week:
            current_week_player_stats = pd.DataFrame(columns=["player_key", "stat_id", "value"])
        else:
            current_week_player_stats = pd.concat(
                [
                    get_team_week_player_stats(client, team_a_key, week_num),
                    get_team_week_player_stats(client, opp_team_key, week_num),
                ],
                ignore_index=True,
            ).drop_duplicates(subset=["player_key", "stat_id"], keep="first")

        games_remaining_df = estimate_games_remaining_by_team(
            week_end=week_end,
            week_start=week_start,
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

        output_path = output_dir / f"matchup_board_week{WEEK}_t{MY_TEAM_ID}_vs_t{opp_team_id}_playoff.xlsx"
        write_matchup_board_only(
            output_path=output_path,
            player_proj_me=my_player_proj,
            player_proj_opp=opp_player_proj,
        )
        generated.append(str(output_path))

    print("Generated files:")
    for path in generated:
        print(path)


if __name__ == "__main__":
    main()
