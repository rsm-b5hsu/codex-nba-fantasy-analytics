from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from src.config import load_settings
from src.data_fetch import (
    estimate_games_remaining_by_team,
    get_available_players,
    get_current_matchup_context,
    get_team_play_days_for_week,
    get_league_season_year,
    get_matchup_team_stats,
    get_player_notes_text,
    get_player_last_30d_stats,
    get_player_last_n_days_stats,
    get_player_date_window_aggregate_stats,
    get_player_season_stats,
    get_player_season_avg_stats,
    search_players_by_name,
    get_team_week_player_stats,
    get_team_roster,
)
from src.output_writer import write_excel_report
from src.external_injuries import fetch_espn_injury_updates, normalize_name
from src.projections import (
    build_injury_tracking_list,
    build_player_projection_table,
)
from src.yahoo_auth import YahooAuth
from src.yahoo_client import YahooClient


def run_oauth_if_needed(auth: YahooAuth) -> None:
    tokens = auth.load_tokens()
    if tokens:
        return

    print("\nNo Yahoo tokens found. One-time setup:")
    auth_url = auth.build_authorization_url()
    print("\n1) Open this URL in your browser and log in:")
    print(auth_url)
    print("\n2) After Yahoo redirects, copy the FULL browser URL and paste it below.")
    callback_url = input("\nPaste callback URL here:\n").strip()
    code = auth.parse_code_from_callback_url(callback_url)
    auth.exchange_code_for_tokens(code)
    print("\nOAuth complete. Token saved to data/yahoo_tokens.json")


def load_previous_sheet(output_path, sheet_name: str) -> pd.DataFrame:
    try:
        return pd.read_excel(output_path, sheet_name=sheet_name)
    except Exception:
        return pd.DataFrame()


def get_pickup_pool(client: YahooClient, league_key: str, limit_per_status: int = 1000, page_size: int = 25) -> pd.DataFrame:
    pools: list[pd.DataFrame] = []
    for status_filter in ["FA", "W"]:
        try:
            df = get_available_players(
                client,
                league_key=league_key,
                limit=limit_per_status,
                page_size=page_size,
                sort_key="AR",
                status_filter=status_filter,
            )
            if not df.empty:
                pools.append(df)
        except Exception:
            continue
    if not pools:
        return pd.DataFrame()
    return pd.concat(pools, ignore_index=True).drop_duplicates(subset=["player_key"], keep="first").reset_index(drop=True)


def main() -> None:
    settings = load_settings()
    auth = YahooAuth(
        client_id=settings.client_id,
        client_secret=settings.client_secret,
        redirect_uri=settings.redirect_uri,
        token_path=settings.token_path,
    )

    run_oauth_if_needed(auth)
    client = YahooClient(auth)

    my_team_key, league_key = client.resolve_team_and_league_key(
        league_id=settings.league_id, team_id=settings.team_id
    )
    matchup = get_current_matchup_context(client, league_key=league_key, my_team_key=my_team_key)

    my_roster = get_team_roster(client, matchup.my_team_key)
    opp_roster = get_team_roster(client, matchup.opponent_team_key)

    all_player_keys = my_roster["player_key"].tolist() + opp_roster["player_key"].tolist()
    week_start_dt = date.fromisoformat(matchup.week_start) if matchup.week_start else None
    week_end_dt = date.fromisoformat(matchup.week_end) if matchup.week_end else None
    today = date.today()
    is_future_week = bool(week_start_dt and week_start_dt > today)
    is_current_week = bool(week_start_dt and week_end_dt and week_start_dt <= today <= week_end_dt)

    if is_future_week:
        current_week_player_stats = pd.DataFrame(columns=["player_key", "stat_id", "value"])
    else:
        # Use actual daily totals (week start through yesterday) to avoid Yahoo week endpoint
        # returning non-actual placeholder values at week start.
        if is_current_week and matchup.week_start:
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
                    get_team_week_player_stats(client, matchup.my_team_key, matchup.week),
                    get_team_week_player_stats(client, matchup.opponent_team_key, matchup.week),
                ],
                ignore_index=True,
            ).drop_duplicates(subset=["player_key", "stat_id"], keep="first")

    baseline_label = "last30"
    baseline_note = "Baseline stats source: Yahoo last 30 days (type=lastmonth)."
    try:
        baseline_player_stats = get_player_last_30d_stats(client, all_player_keys)
    except Exception:
        baseline_player_stats = get_player_season_avg_stats(client, all_player_keys)
        baseline_label = "season"
        baseline_note = "Fallback used: Yahoo season stats (last 30 days endpoint unavailable)."

    league_season = get_league_season_year(client, matchup.league_key)
    if league_season is None:
        league_season = 2025
    prev_season = league_season - 1
    season_current_stats = get_player_season_stats(client, all_player_keys, season=league_season)
    season_prev_stats = get_player_season_stats(client, all_player_keys, season=prev_season)
    cold_start_keys: set[str] = set()

    if baseline_label == "last30":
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
            baseline_note += " Per-player fallback to season stats used for zero last-30 players."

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
        # Low-GP cold-start should apply only to players with active injury/availability flags.
        low_gp_keys = {
            k
            for k in return_status_keys
            if season_tot.get(k, 0.0) > 0.0 and last30_gp.get(k, 0.0) <= 3.0
        }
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
    notes: list[str] = []
    injury_tracking_df = load_previous_sheet(settings.output_path, "Injury Tracking Lists")
    free_agents = pd.DataFrame()
    try:
        free_agents = get_pickup_pool(client, league_key=matchup.league_key, limit_per_status=300, page_size=25)
        manual_players = [x.strip() for x in settings.manual_track_players.split(",") if x.strip()]
        if manual_players:
            manual_df = search_players_by_name(client, league_key=matchup.league_key, names=manual_players, count=20)
            if not manual_df.empty:
                merged_rows = [*free_agents.to_dict("records"), *manual_df.to_dict("records")]
                free_agents = pd.DataFrame(merged_rows)
                free_agents = free_agents.drop_duplicates(subset=["player_key"], keep="last").reset_index(drop=True)
        if settings.external_injury_source == "espn":
            try:
                ext = fetch_espn_injury_updates()
                if not ext.empty:
                    fa = free_agents.copy()
                    fa["name_norm"] = fa["name"].map(normalize_name)
                    fa = fa.merge(
                        ext[
                            [
                                "name_norm",
                                "external_return_date",
                                "external_expected_return_time",
                                "external_note_text",
                            ]
                        ],
                        on="name_norm",
                        how="left",
                    )
                    free_agents = fa.drop(columns=["name_norm"])
            except Exception as ext_exc:
                notes.append(f"External injury source skipped: {ext_exc}")
    except Exception as exc:
        notes.append(f"Base free agent pull failed: {exc}")

    if not free_agents.empty:
        try:
            tracked_mask = free_agents["status"].astype(str).str.upper().str.contains("INJ|SUSP", na=False)
            if "force_track" in free_agents.columns:
                tracked_mask = tracked_mask | free_agents["force_track"].eq(True)
            tracked_keys = (
                free_agents[tracked_mask]["player_key"]
                .dropna()
                .astype(str)
                .tolist()
            )

            if tracked_keys:
                season_avg_stats = get_player_season_avg_stats(client, tracked_keys)
                if not season_avg_stats.empty:
                    season_avg_stats = season_avg_stats.copy()
                    season_avg_stats["value_num"] = pd.to_numeric(season_avg_stats["value"], errors="coerce")
                    keep_ids = {
                        "0": "season_gp",
                        "10": "season_avg_3PM",
                        "12": "season_avg_PTS",
                        "15": "season_avg_REB",
                        "16": "season_avg_AST",
                        "17": "season_avg_STL",
                        "18": "season_avg_BLK",
                        "19": "season_avg_TO",
                    }
                    season_avg_stats = season_avg_stats[season_avg_stats["stat_id"].isin(keep_ids.keys())].copy()
                    if not season_avg_stats.empty:
                        wide = (
                            season_avg_stats.pivot_table(
                                index="player_key", columns="stat_id", values="value_num", aggfunc="first"
                            )
                            .rename_axis(None, axis=1)
                            .reset_index()
                        )
                        wide = wide.rename(columns={sid: col for sid, col in keep_ids.items() if sid in wide.columns})
                        gp = pd.to_numeric(wide.get("season_gp"), errors="coerce")
                        for col in [
                            "season_avg_3PM",
                            "season_avg_PTS",
                            "season_avg_REB",
                            "season_avg_AST",
                            "season_avg_STL",
                            "season_avg_BLK",
                            "season_avg_TO",
                        ]:
                            if col in wide.columns:
                                wide[col] = pd.to_numeric(wide[col], errors="coerce")
                                wide[col] = wide[col] / gp.where(gp > 0)
                        if "season_gp" in wide.columns:
                            wide = wide.drop(columns=["season_gp"])
                        free_agents = free_agents.merge(wide, on="player_key", how="left")

            inj_keys = (
                free_agents[free_agents["status"].astype(str).str.upper().str.contains("INJ", na=False)]["player_key"]
                .dropna()
                .astype(str)
                .tolist()
            )
            if inj_keys:
                note_df = get_player_notes_text(client, league_key=matchup.league_key, player_keys=inj_keys, chunk_size=20)
                if not note_df.empty:
                    free_agents = free_agents.merge(note_df, on="player_key", how="left")
            injury_tracking_df = build_injury_tracking_list(free_agents)
        except Exception as exc:
            notes.append(f"Injury Tracking Lists kept from previous workbook: {exc}")

    free_agent_note = " | ".join(notes) if notes else "Free agent sheets refreshed normally."

    notes_df = pd.DataFrame(
        [
            {"note": f"League key: {matchup.league_key}"},
            {"note": f"My team key: {matchup.my_team_key}"},
            {"note": f"Opponent team key: {matchup.opponent_team_key}"},
            {"note": f"Matchup week: {matchup.week}"},
            {"note": f"Week start: {matchup.week_start}"},
            {"note": f"Week end: {matchup.week_end}"},
            {"note": baseline_note},
            {"note": free_agent_note},
            {"note": "Games remaining from NBA public schedule feed (today through week end)."},
        ]
    )

    day_flags_df = get_team_play_days_for_week(
        week_start=matchup.week_start,
        week_end=matchup.week_end,
        team_abbrs=(my_roster["editorial_team_abbr"].tolist() + opp_roster["editorial_team_abbr"].tolist()),
    )

    write_excel_report(
        output_path=settings.output_path,
        roster_me=my_roster,
        roster_opp=opp_roster,
        player_proj_me=my_player_proj,
        player_proj_opp=opp_player_proj,
        free_agents_df=injury_tracking_df,
        notes_df=notes_df,
        day_flags_df=day_flags_df,
        week_start=matchup.week_start,
        week_end=matchup.week_end,
        baseline_label=baseline_label,
    )

    print("\nDone.")
    print(f"League key: {matchup.league_key}")
    print(f"My team key: {matchup.my_team_key}")
    print(f"Opponent team key: {matchup.opponent_team_key}")
    print(f"Report written to: {settings.output_path}")


if __name__ == "__main__":
    main()
