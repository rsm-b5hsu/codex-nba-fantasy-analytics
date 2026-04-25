from __future__ import annotations

from datetime import date, datetime
import re
import unicodedata
from typing import Any

import pandas as pd


# Yahoo NBA standard 9-category stat IDs in most leagues.
STAT_LABELS = {
    "5": "FG%",
    "8": "FT%",
    "10": "3PTM",
    "12": "PTS",
    "15": "REB",
    "16": "AST",
    "17": "ST",
    "18": "BLK",
    "19": "TO",
}

COUNTING_STATS = {"3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"}
BASELINE_GAMES_STAT_ID = "0"
MIN_LAST30_GAMES_FOR_RATE = 2.0


def _safe_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _to_number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compute_projection_multiplier(week_start: str | None, week_end: str | None) -> float:
    start = _safe_date(week_start)
    end = _safe_date(week_end)
    if not start or not end:
        return 1.0

    today = date.today()
    total_days = max((end - start).days + 1, 1)
    elapsed_days = min(max((today - start).days + 1, 1), total_days)
    return total_days / elapsed_days


def build_team_summary(
    team_stats_df: pd.DataFrame,
    my_team_key: str,
    opp_team_key: str,
    week_start: str | None,
    week_end: str | None,
) -> pd.DataFrame:
    if team_stats_df.empty:
        return pd.DataFrame()

    df = team_stats_df.copy()
    df = df[df["stat_id"].isin(STAT_LABELS.keys())].copy()
    df["stat"] = df["stat_id"].map(STAT_LABELS)
    df["value_num"] = df["value"].map(_to_number)

    multiplier = compute_projection_multiplier(week_start, week_end)
    pct_stats = {"FG%", "FT%"}
    df["projected_value"] = df.apply(
        lambda row: row["value_num"] if row["stat"] in pct_stats or row["value_num"] is None else row["value_num"] * multiplier,
        axis=1,
    )

    my_df = df[df["team_key"] == my_team_key][["stat", "value_num", "projected_value"]].rename(
        columns={"value_num": "my_current", "projected_value": "my_projected"}
    )
    opp_df = df[df["team_key"] == opp_team_key][["stat", "value_num", "projected_value"]].rename(
        columns={"value_num": "opp_current", "projected_value": "opp_projected"}
    )

    out = my_df.merge(opp_df, on="stat", how="outer")
    out["current_delta"] = out["my_current"] - out["opp_current"]
    out["projected_delta"] = out["my_projected"] - out["opp_projected"]

    preferred_order = ["FG%", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]
    order_map = {name: i for i, name in enumerate(preferred_order)}
    out["sort_idx"] = out["stat"].map(order_map).fillna(999)
    out = out.sort_values("sort_idx").drop(columns=["sort_idx"]).reset_index(drop=True)
    return out


def _prepare_player_stat_wide(player_stats_df: pd.DataFrame, value_col: str) -> pd.DataFrame:
    if player_stats_df.empty:
        return pd.DataFrame(columns=["player_key"])

    df = player_stats_df.copy()
    df["stat"] = df["stat_id"].map(STAT_LABELS)
    df["value_num"] = df["value"].map(_to_number)
    df = df.dropna(subset=["stat"])

    wide = (
        df.pivot_table(index=["player_key"], columns="stat", values="value_num", aggfunc="first")
        .reset_index()
        .rename_axis(None, axis=1)
    )
    wide.columns = [col if col == "player_key" else f"{value_col}_{col}" for col in wide.columns]
    return wide


def _extract_shooting_components(
    player_stats_df: pd.DataFrame,
    made_stat_id: str,
    att_stat_id: str,
    combo_stat_id: str,
    prefix: str,
) -> pd.DataFrame:
    if player_stats_df.empty:
        return pd.DataFrame(columns=["player_key", f"{prefix}_made", f"{prefix}_att"])

    df = player_stats_df.copy()
    df["stat_id"] = df["stat_id"].astype(str)

    made_df = (
        df[df["stat_id"] == made_stat_id][["player_key", "value"]]
        .rename(columns={"value": f"{prefix}_made"})
        .copy()
    )
    made_df[f"{prefix}_made"] = pd.to_numeric(made_df[f"{prefix}_made"], errors="coerce")
    made_df = made_df.groupby("player_key", as_index=False)[f"{prefix}_made"].max()

    att_df = (
        df[df["stat_id"] == att_stat_id][["player_key", "value"]]
        .rename(columns={"value": f"{prefix}_att"})
        .copy()
    )
    att_df[f"{prefix}_att"] = pd.to_numeric(att_df[f"{prefix}_att"], errors="coerce")
    att_df = att_df.groupby("player_key", as_index=False)[f"{prefix}_att"].max()

    combo_df = df[df["stat_id"] == combo_stat_id][["player_key", "value"]].copy()
    if not combo_df.empty:
        split_vals = combo_df["value"].astype(str).str.split("/", n=1, expand=True)
        combo_df[f"{prefix}_made_combo"] = pd.to_numeric(split_vals[0], errors="coerce")
        combo_df[f"{prefix}_att_combo"] = pd.to_numeric(split_vals[1], errors="coerce")
        combo_df = combo_df.groupby("player_key", as_index=False)[[f"{prefix}_made_combo", f"{prefix}_att_combo"]].max()
    else:
        combo_df = pd.DataFrame(columns=["player_key", f"{prefix}_made_combo", f"{prefix}_att_combo"])

    out = made_df.merge(att_df, on="player_key", how="outer")
    out = out.merge(combo_df, on="player_key", how="outer")

    made_combo = out.get(f"{prefix}_made_combo")
    att_combo = out.get(f"{prefix}_att_combo")
    out[f"{prefix}_made"] = out[f"{prefix}_made"].where(out[f"{prefix}_made"].notna(), made_combo)
    out[f"{prefix}_att"] = out[f"{prefix}_att"].where(out[f"{prefix}_att"].notna(), att_combo)
    out = out[["player_key", f"{prefix}_made", f"{prefix}_att"]]
    return out


def _season_per_game_table(season_stats_df: pd.DataFrame, prefix: str) -> pd.DataFrame:
    if season_stats_df.empty:
        return pd.DataFrame(columns=["player_key", f"{prefix}_gp"])

    df = season_stats_df.copy()
    df["stat_id"] = df["stat_id"].astype(str)
    df["value_num"] = pd.to_numeric(df["value"], errors="coerce")

    gp = (
        df[df["stat_id"] == "0"][["player_key", "value_num"]]
        .rename(columns={"value_num": f"{prefix}_gp"})
        .groupby("player_key", as_index=False)[f"{prefix}_gp"]
        .max()
    )

    stat_map = {
        "3PTM": "10",
        "PTS": "12",
        "REB": "15",
        "AST": "16",
        "ST": "17",
        "BLK": "18",
        "TO": "19",
        "FGA": "3",
        "FGM": "4",
        "FTA": "6",
        "FTM": "7",
    }

    out = gp.copy()
    for label, sid in stat_map.items():
        vals = (
            df[df["stat_id"] == sid][["player_key", "value_num"]]
            .rename(columns={"value_num": f"{prefix}_{label}_total"})
            .groupby("player_key", as_index=False)[f"{prefix}_{label}_total"]
            .max()
        )
        out = out.merge(vals, on="player_key", how="left")

    safe_gp = out[f"{prefix}_gp"].where(out[f"{prefix}_gp"] > 0, 1.0)
    for label in ["3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO", "FGA", "FGM", "FTA", "FTM"]:
        out[f"{prefix}_{label}_avg"] = out[f"{prefix}_{label}_total"].fillna(0.0) / safe_gp

    out[f"{prefix}_FG%"] = out[f"{prefix}_FGM_total"] / out[f"{prefix}_FGA_total"].where(out[f"{prefix}_FGA_total"] > 0)
    out[f"{prefix}_FT%"] = out[f"{prefix}_FTM_total"] / out[f"{prefix}_FTA_total"].where(out[f"{prefix}_FTA_total"] > 0)
    return out


def build_average_impact_table(
    roster_df: pd.DataFrame,
    season_current_stats_df: pd.DataFrame,
    season_prev_stats_df: pd.DataFrame,
    min_games_current: int = 10,
) -> pd.DataFrame:
    out = roster_df.copy()
    cur = _season_per_game_table(season_current_stats_df, "cur")
    prev = _season_per_game_table(season_prev_stats_df, "prev")
    out = out.merge(cur, on="player_key", how="left")
    out = out.merge(prev, on="player_key", how="left")

    out["cur_gp"] = pd.to_numeric(out.get("cur_gp", 0), errors="coerce").fillna(0.0)
    use_prev = out["cur_gp"] < float(min_games_current)
    out["avg_source"] = use_prev.map({True: "last_season", False: "current_season"})

    def pick(cur_col: str, prev_col: str) -> pd.Series:
        return out[cur_col].where(~use_prev, out[prev_col])

    out["avg_FG%"] = pick("cur_FG%", "prev_FG%")
    out["avg_FT%"] = pick("cur_FT%", "prev_FT%")
    out["avg_3PTM"] = pick("cur_3PTM_avg", "prev_3PTM_avg")
    out["avg_PTS"] = pick("cur_PTS_avg", "prev_PTS_avg")
    out["avg_REB"] = pick("cur_REB_avg", "prev_REB_avg")
    out["avg_AST"] = pick("cur_AST_avg", "prev_AST_avg")
    out["avg_ST"] = pick("cur_ST_avg", "prev_ST_avg")
    out["avg_BLK"] = pick("cur_BLK_avg", "prev_BLK_avg")
    out["avg_TO"] = pick("cur_TO_avg", "prev_TO_avg")
    out["avg_gp_used"] = pick("cur_gp", "prev_gp")

    keep = [
        "name",
        "editorial_team_abbr",
        "display_position",
        "status",
        "avg_source",
        "avg_gp_used",
        "avg_FG%",
        "avg_FT%",
        "avg_3PTM",
        "avg_PTS",
        "avg_REB",
        "avg_AST",
        "avg_ST",
        "avg_BLK",
        "avg_TO",
    ]
    return out[keep].sort_values(by=["name"]).reset_index(drop=True)


def build_free_agent_recommendations(
    free_agents_avg_df: pd.DataFrame,
    games_remaining_df: pd.DataFrame,
    team_summary_df: pd.DataFrame,
    top_n: int = 30,
) -> pd.DataFrame:
    if free_agents_avg_df.empty:
        return pd.DataFrame()

    df = free_agents_avg_df.copy()
    df = df.merge(games_remaining_df, on="editorial_team_abbr", how="left")
    df["games_remaining"] = pd.to_numeric(df.get("games_remaining", 0), errors="coerce").fillna(0.0)
    inj_mask = df["status"].fillna("").astype(str).str.upper().str.contains("INJ")
    df.loc[inj_mask, "games_remaining"] = 0.0

    needs: dict[str, float] = {}
    my_pct: dict[str, float] = {}
    for _, row in team_summary_df.iterrows():
        stat = str(row.get("stat", ""))
        my_proj = pd.to_numeric(pd.Series([row.get("my_projected")]), errors="coerce").iloc[0]
        opp_proj = pd.to_numeric(pd.Series([row.get("opp_projected")]), errors="coerce").iloc[0]
        if pd.isna(my_proj) or pd.isna(opp_proj):
            continue
        if stat == "TO":
            deficit = max(my_proj - opp_proj, 0.0)
        else:
            deficit = max(opp_proj - my_proj, 0.0)
        needs[stat] = float(deficit)
        my_pct[stat] = float(my_proj)

    max_need = max(needs.values()) if needs else 1.0
    weights = {k: (v / max_need if max_need > 0 else 0.0) for k, v in needs.items()}

    for stat in ["3PTM", "PTS", "REB", "AST", "ST", "BLK"]:
        df[f"future_{stat}"] = pd.to_numeric(df.get(f"avg_{stat}", 0), errors="coerce").fillna(0.0) * df["games_remaining"]
    df["future_TO"] = pd.to_numeric(df.get("avg_TO", 0), errors="coerce").fillna(0.0) * df["games_remaining"]

    df["fit_score"] = 0.0
    for stat in ["3PTM", "PTS", "REB", "AST", "ST", "BLK"]:
        w = weights.get(stat, 0.0)
        df["fit_score"] += w * df[f"future_{stat}"]

    # Lower TO is better when TO is a deficit category.
    df["fit_score"] += weights.get("TO", 0.0) * (-df["future_TO"])

    # Percentage categories contribute as quality adjustments.
    fg_w = weights.get("FG%", 0.0)
    ft_w = weights.get("FT%", 0.0)
    df["fit_score"] += fg_w * (pd.to_numeric(df.get("avg_FG%", 0), errors="coerce").fillna(0.0) - my_pct.get("FG%", 0.0))
    df["fit_score"] += ft_w * (pd.to_numeric(df.get("avg_FT%", 0), errors="coerce").fillna(0.0) - my_pct.get("FT%", 0.0))

    keep = [
        "name",
        "editorial_team_abbr",
        "display_position",
        "status",
        "games_remaining",
        "avg_source",
        "avg_gp_used",
        "avg_FG%",
        "avg_FT%",
        "avg_3PTM",
        "avg_PTS",
        "avg_REB",
        "avg_AST",
        "avg_ST",
        "avg_BLK",
        "avg_TO",
        "future_3PTM",
        "future_PTS",
        "future_REB",
        "future_AST",
        "future_ST",
        "future_BLK",
        "future_TO",
        "fit_score",
    ]
    out = df[keep].copy()
    out = out.sort_values(by=["fit_score", "games_remaining"], ascending=[False, False]).head(top_n).reset_index(drop=True)
    return out


def build_injury_tracking_list(free_agents_df: pd.DataFrame) -> pd.DataFrame:
    if free_agents_df.empty:
        return pd.DataFrame(
            columns=[
                "name",
                "r_rate",
                "expected_return_time",
                "keyword_caught",
                "player_notes_keyword",
                "recency_bucket",
                "team",
                "3PM",
                "PTS",
                "REB",
                "AST",
                "STL",
                "BLK",
                "TO",
            ]
        )

    df = free_agents_df.copy()

    def _text_col(name: str) -> pd.Series:
        if name in df.columns:
            return df[name].fillna("").astype(str)
        return pd.Series([""] * len(df), index=df.index, dtype=str)

    df["status_u"] = df["status"].fillna("").astype(str).str.upper()
    is_inj = df["status_u"].str.contains("INJ", na=False)
    is_susp = df["status_u"].str.contains("SUSP", na=False)
    force_track = df.get("force_track", False)
    if isinstance(force_track, pd.Series):
        force_track = force_track.eq(True)
    else:
        force_track = pd.Series([bool(force_track)] * len(df), index=df.index, dtype=bool)
    df = df[is_inj | is_susp | force_track].copy()

    combined_text = (
        _text_col("status_full")
        + " "
        + _text_col("injury_note")
        + " "
        + _text_col("player_note_text")
        + " "
        + _text_col("external_note_text")
    ).str.lower()

    oos_terms = ["out for season", "season-ending", "season ending", "shut down", "shutdown"]
    oos_mask = combined_text.apply(lambda x: any(term in x for term in oos_terms))
    df = df[~oos_mask].copy()

    # ESPN placeholder return date of Oct 1 is treated as out-for-season for current fantasy season.
    ext_ret = pd.to_datetime(df.get("external_return_date"), errors="coerce")
    oct1_mask = ext_ret.dt.month.eq(10) & ext_ret.dt.day.eq(1)
    df = df[~oct1_mask.fillna(False)].copy()

    # User-confirmed out-for-season exclusions for this season.
    def _norm_name(x: str) -> str:
        x = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode("ascii")
        x = re.sub(r"[^a-z0-9 ]+", "", x.lower()).strip()
        return re.sub(r"\s+", " ", x)

    manual_oos = {
        _norm_name("Jaren Jackson Jr."),
        _norm_name("Domantas Sabonis"),
        _norm_name("Zach Lavine"),
        _norm_name("Jimmy Butler"),
        _norm_name("Walker Kessler"),
        _norm_name("Jusuf Nurkic"),
        _norm_name("Zach Edey"),
    }
    # Exclude suffix variants too (e.g. "Jimmy Butler III").
    def _is_manual_oos(name: str) -> bool:
        nn = _norm_name(name)
        if nn in manual_oos:
            return True
        return any(nn.startswith(f"{base} ") for base in manual_oos)

    df = df[~df["name"].map(_is_manual_oos)].copy()

    keyword_groups = {
        "positive": ["available", "full practice", "cleared", "expected to return", "probable"],
        "mild": ["questionable", "game-time decision", "gtd", "day-to-day", "day to day"],
        "negative": ["out", "setback", "no timetable", "re-evaluat", "surgery"],
    }

    def detect_keyword(text: str) -> tuple[str, str]:
        t = (text or "").lower()
        for cat in ["positive", "mild", "negative"]:
            for kw in keyword_groups[cat]:
                if kw in t:
                    return cat, kw
        return "negative", "none"

    cats = []
    kws = []
    for txt in combined_text.loc[df.index]:
        c, k = detect_keyword(txt)
        cats.append(c)
        kws.append(k)
    df["player_notes_keyword"] = cats
    df["keyword_caught"] = kws

    now_ts = int(datetime.utcnow().timestamp())
    ts = pd.to_numeric(df.get("player_notes_last_timestamp"), errors="coerce")
    age_hours = (now_ts - ts) / 3600.0

    def recency_bucket(hours: float) -> str:
        if pd.isna(hours):
            return ">48h"
        if hours <= 24:
            return "24h"
        if hours <= 48:
            return "48h"
        return ">48h"

    df["recency_bucket"] = age_hours.map(recency_bucket)

    # For suspended players we intentionally do not show keyword/notes/recency labels.
    susp_mask = df["status_u"].str.contains("SUSP", na=False)
    df.loc[susp_mask, "player_notes_keyword"] = ""
    df.loc[susp_mask, "keyword_caught"] = ""
    df.loc[susp_mask, "recency_bucket"] = ""
    non_inj_manual_mask = force_track & ~is_inj & ~is_susp
    df.loc[non_inj_manual_mask, "player_notes_keyword"] = ""
    df.loc[non_inj_manual_mask, "keyword_caught"] = ""
    df.loc[non_inj_manual_mask, "recency_bucket"] = ""

    def expected_return(
        status: str,
        status_full: str,
        note: str,
        note_text: str,
        external_expected: str,
        external_note: str,
    ) -> str:
        txt = f"{status or ''} {status_full or ''} {note or ''} {note_text or ''} {external_note or ''}".strip()
        lower = txt.lower()
        ext = str(external_expected or "").strip()
        if ext:
            return ext

        # Date-like patterns
        patterns = [
            r"\b(?:back|return)\s+by\s+[a-z]+\s+\d{1,2}(?:,\s*\d{4})?\b",
            r"\b(?:back|return)\s+by\s+\d{1,2}/\d{1,2}(?:/\d{2,4})?\b",
            r"\b(?:reevaluate|re-evaluate)\s+in\s+\d+\s+(?:day|days|week|weeks|month|months)\b",
            r"\b(?:out|expected out)\s+\d+\s+(?:day|days|week|weeks|month|months)\b",
            r"\b\d{4}-\d{2}-\d{2}\b",
            r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b",
            r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2}(?:,\s*\d{4})?\b",
            r"\b\d{1,2}\s+(?:day|days|week|weeks|month|months)\b",
            r"\b(?:day-to-day|day to day|game-time decision|gtd|questionable|probable)\b",
            r"\b(?:reevaluate|re-evaluate)\s+in\s+[^.;|]{1,40}",
            r"\b(?:no timetable)\b",
        ]
        for pat in patterns:
            m = re.search(pat, lower, flags=re.IGNORECASE)
            if m:
                return m.group(0)

        # Conservative estimate fallback when no explicit timeline appears in notes.
        s = (status or "").upper()
        if "DTD" in s or "DAY-TO-DAY" in lower or "day to day" in lower:
            return "est. 1-3 days"
        if "QUESTIONABLE" in lower or "GTD" in lower or "game-time decision" in lower:
            return "est. next 1-2 games"
        if "PROBABLE" in lower:
            return "est. next game"

        return "not specified"

    df["expected_return_time"] = [
        expected_return(st, sf, note, nt, ee, en)
        for st, sf, note, nt, ee, en in zip(
            df.get("status", ""),
            df.get("status_full", ""),
            df.get("injury_note", ""),
            df.get("player_note_text", ""),
            df.get("external_expected_return_time", ""),
            df.get("external_note_text", ""),
        )
    ]
    df["current_roster_rate"] = pd.to_numeric(df.get("percent_owned"), errors="coerce")
    for col in [
        "season_avg_3PM",
        "season_avg_PTS",
        "season_avg_REB",
        "season_avg_AST",
        "season_avg_STL",
        "season_avg_BLK",
        "season_avg_TO",
    ]:
        df[col] = pd.to_numeric(df.get(col), errors="coerce").round(2)

    out = df[
        [
            "name",
            "current_roster_rate",
            "expected_return_time",
            "keyword_caught",
            "player_notes_keyword",
            "recency_bucket",
            "editorial_team_abbr",
            "season_avg_3PM",
            "season_avg_PTS",
            "season_avg_REB",
            "season_avg_AST",
            "season_avg_STL",
            "season_avg_BLK",
            "season_avg_TO",
        ]
    ].copy()
    out = out.rename(
        columns={
            "current_roster_rate": "r_rate",
            "editorial_team_abbr": "team",
            "season_avg_3PM": "3PM",
            "season_avg_PTS": "PTS",
            "season_avg_REB": "REB",
            "season_avg_AST": "AST",
            "season_avg_STL": "STL",
            "season_avg_BLK": "BLK",
            "season_avg_TO": "TO",
        }
    )
    return out.sort_values(by=["r_rate", "name"], ascending=[False, True]).reset_index(drop=True)


def build_trend_reminder_list(free_agents_df: pd.DataFrame) -> pd.DataFrame:
    if free_agents_df.empty:
        return pd.DataFrame(
            columns=["name", "team", "r_rate", "rate_increase_week", "3PM", "PTS", "REB", "AST", "STL", "BLK", "TO"]
        )

    df = free_agents_df.copy()
    df["r_rate"] = pd.to_numeric(df.get("percent_owned"), errors="coerce")
    df["rate_increase_week"] = pd.to_numeric(df.get("percent_owned_delta"), errors="coerce")

    # Keep true FA trend signals; manual force-tracked rows are for injury watch, not FA trend.
    if "force_track" in df.columns:
        force_track = df["force_track"].eq(True)
        df = df[~force_track].copy()

    df = df[df["rate_increase_week"] > 3].copy()
    if df.empty:
        return pd.DataFrame(
            columns=["name", "team", "r_rate", "rate_increase_week", "3PM", "PTS", "REB", "AST", "STL", "BLK", "TO"]
        )

    for col in [
        "trend14_avg_3PM",
        "trend14_avg_PTS",
        "trend14_avg_REB",
        "trend14_avg_AST",
        "trend14_avg_STL",
        "trend14_avg_BLK",
        "trend14_avg_TO",
    ]:
        df[col] = pd.to_numeric(df.get(col), errors="coerce").round(2)

    out = df[
        [
            "name",
            "editorial_team_abbr",
            "r_rate",
            "rate_increase_week",
            "trend14_avg_3PM",
            "trend14_avg_PTS",
            "trend14_avg_REB",
            "trend14_avg_AST",
            "trend14_avg_STL",
            "trend14_avg_BLK",
            "trend14_avg_TO",
        ]
    ].copy()
    out = out.rename(
        columns={
            "editorial_team_abbr": "team",
            "trend14_avg_3PM": "3PM",
            "trend14_avg_PTS": "PTS",
            "trend14_avg_REB": "REB",
            "trend14_avg_AST": "AST",
            "trend14_avg_STL": "STL",
            "trend14_avg_BLK": "BLK",
            "trend14_avg_TO": "TO",
        }
    )
    out["r_rate"] = pd.to_numeric(out["r_rate"], errors="coerce").round(2)
    out["rate_increase_week"] = pd.to_numeric(out["rate_increase_week"], errors="coerce").round(2)
    return out.sort_values(by=["rate_increase_week", "r_rate"], ascending=[False, False]).reset_index(drop=True)


def build_weekly_inventory_planning(
    free_agents_df: pd.DataFrame,
    last30_stats_df: pd.DataFrame,
    last14_stats_df: pd.DataFrame,
    play_days_df: pd.DataFrame,
    top_n: int = 10,
) -> pd.DataFrame:
    categories = [("3PM", "10"), ("REB", "15"), ("AST", "16"), ("STL", "17"), ("BLK", "18")]
    day_cols = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    if free_agents_df.empty:
        return pd.DataFrame(
            columns=[
                "specialist_category",
                "name",
                "team",
                "r_rate",
                "avg14_3PM",
                "avg14_REB",
                "avg14_AST",
                "avg14_STL",
                "avg14_BLK",
                *day_cols,
            ]
        )

    base = free_agents_df[["player_key", "name", "editorial_team_abbr", "percent_owned"]].copy()
    status_u = free_agents_df.get("status", "").fillna("").astype(str).str.upper()
    not_inj = ~status_u.str.contains("INJ", na=False)
    base = base[not_inj].copy()
    base["r_rate"] = pd.to_numeric(base["percent_owned"], errors="coerce")

    # Last-30 cumulative stats for specialist ranking.
    l30 = last30_stats_df.copy() if not last30_stats_df.empty else pd.DataFrame(columns=["player_key", "stat_id", "value"])
    l30["value_num"] = pd.to_numeric(l30.get("value"), errors="coerce")
    l30 = l30[l30["stat_id"].isin([sid for _, sid in categories])].copy()
    l30_wide = (
        l30.pivot_table(index="player_key", columns="stat_id", values="value_num", aggfunc="first")
        .rename_axis(None, axis=1)
        .reset_index()
        if not l30.empty
        else pd.DataFrame(columns=["player_key"])
    )
    for lbl, sid in categories:
        if sid not in l30_wide.columns:
            l30_wide[sid] = pd.NA
        l30_wide = l30_wide.rename(columns={sid: f"last30_{lbl}"})

    # Last-14 per-game averages for display.
    l14 = last14_stats_df.copy() if not last14_stats_df.empty else pd.DataFrame(columns=["player_key", "stat_id", "value"])
    l14["value_num"] = pd.to_numeric(l14.get("value"), errors="coerce")
    need_ids = ["0"] + [sid for _, sid in categories]
    l14 = l14[l14["stat_id"].isin(need_ids)].copy()
    l14_wide = (
        l14.pivot_table(index="player_key", columns="stat_id", values="value_num", aggfunc="first")
        .rename_axis(None, axis=1)
        .reset_index()
        if not l14.empty
        else pd.DataFrame(columns=["player_key"])
    )
    gp = pd.to_numeric(l14_wide.get("0"), errors="coerce")
    l14_wide["trend14_gp"] = gp
    for lbl, sid in categories:
        col = pd.to_numeric(l14_wide.get(sid), errors="coerce")
        l14_wide[f"avg14_{lbl}"] = (col / gp.where(gp > 0)).round(2)

    merged = base.merge(l30_wide, on="player_key", how="left").merge(
        l14_wide[["player_key", "trend14_gp", "avg14_3PM", "avg14_REB", "avg14_AST", "avg14_STL", "avg14_BLK"]],
        on="player_key",
        how="left",
    )
    if not play_days_df.empty:
        merged = merged.merge(play_days_df, on="editorial_team_abbr", how="left")
    else:
        for d in day_cols:
            merged[d] = 0
    for d in day_cols:
        merged[d] = pd.to_numeric(merged.get(d), errors="coerce").fillna(0).astype(int)

    blocks: list[pd.DataFrame] = []
    cat_order = ["3PM", "REB", "AST", "STL", "BLK"]
    cat_rank = {c: i for i, c in enumerate(cat_order)}
    for cat, _sid in categories:
        src_col = f"last30_{cat}"
        tmp = merged.copy()
        tmp["last30_total"] = pd.to_numeric(tmp.get(src_col), errors="coerce")
        tmp = tmp[pd.to_numeric(tmp.get("trend14_gp"), errors="coerce") > 0].copy()
        tmp = tmp.sort_values(by=["last30_total", "r_rate"], ascending=[False, False]).head(top_n).copy()
        if tmp.empty:
            continue
        tmp["specialist_category"] = cat
        tmp["cat_rank"] = cat_rank.get(cat, 999)
        out_cols = [
            "player_key",
            "specialist_category",
            "cat_rank",
            "name",
            "editorial_team_abbr",
            "r_rate",
            "avg14_3PM",
            "avg14_REB",
            "avg14_AST",
            "avg14_STL",
            "avg14_BLK",
            *day_cols,
        ]
        tmp = tmp[out_cols].rename(columns={"editorial_team_abbr": "team"})
        blocks.append(tmp)

    if not blocks:
        return pd.DataFrame(
            columns=[
                "specialist_category",
                "name",
                "team",
                "r_rate",
                "avg14_3PM",
                "avg14_REB",
                "avg14_AST",
                "avg14_STL",
                "avg14_BLK",
                *day_cols,
            ]
        )

    out = pd.concat(blocks, ignore_index=True)
    out = out.sort_values(by=["player_key", "cat_rank"], ascending=[True, True]).copy()
    agg_cols = ["name", "team", "r_rate", "avg14_3PM", "avg14_REB", "avg14_AST", "avg14_STL", "avg14_BLK", *day_cols]
    out = (
        out.groupby("player_key", as_index=False)
        .agg(
            {
                "specialist_category": lambda s: ", ".join(dict.fromkeys([str(x) for x in s if str(x).strip()])),
                **{c: "first" for c in agg_cols},
            }
        )
        .drop(columns=["player_key"])
    )
    out["r_rate"] = pd.to_numeric(out["r_rate"], errors="coerce").round(2)
    # Keep best opportunities first: more specialist tags, then higher roster rate.
    out["cat_count"] = out["specialist_category"].fillna("").astype(str).str.count(",") + 1
    out = out.sort_values(by=["cat_count", "r_rate"], ascending=[False, False]).drop(columns=["cat_count"])
    return out.reset_index(drop=True)


def build_player_projection_table(
    roster_df: pd.DataFrame,
    current_week_stats_df: pd.DataFrame,
    baseline_stats_df: pd.DataFrame,
    games_remaining_df: pd.DataFrame,
    baseline_label: str = "last30",
    apply_single_game_out: bool = True,
    cold_start_player_keys: set[str] | None = None,
) -> pd.DataFrame:
    out = roster_df.copy()
    current_wide = _prepare_player_stat_wide(current_week_stats_df, "current")
    baseline_wide = _prepare_player_stat_wide(baseline_stats_df, baseline_label)
    baseline_games = (
        baseline_stats_df[baseline_stats_df["stat_id"] == BASELINE_GAMES_STAT_ID][["player_key", "value"]]
        .rename(columns={"value": "baseline_games"})
        .copy()
    )
    baseline_games["baseline_games"] = pd.to_numeric(baseline_games["baseline_games"], errors="coerce")
    baseline_games = baseline_games.groupby("player_key", as_index=False)["baseline_games"].max()

    out = out.merge(current_wide, on="player_key", how="left")
    out = out.merge(baseline_wide, on="player_key", how="left")
    out = out.merge(baseline_games, on="player_key", how="left")
    out = out.merge(games_remaining_df, on="editorial_team_abbr", how="left")
    out["games_remaining"] = pd.to_numeric(out["games_remaining"], errors="coerce").fillna(0.0)
    out["baseline_games"] = pd.to_numeric(out["baseline_games"], errors="coerce").fillna(0.0)

    status_upper = out["status"].fillna("").astype(str).str.upper().str.strip()
    inj_mask = status_upper.str.contains("INJ")
    out.loc[inj_mask, "games_remaining"] = 0.0
    # If Yahoo marks a player as Out for a single game, reduce remaining games by one.
    if apply_single_game_out:
        out_mask = (~inj_mask) & (status_upper.str.startswith("O"))
        out.loc[out_mask, "games_remaining"] = (out.loc[out_mask, "games_remaining"] - 1.0).clip(lower=0.0)

    def _ramp_games(g: float) -> float:
        if pd.isna(g) or g <= 0:
            return 0.0
        whole = int(g)
        frac = float(g - whole)
        ramp_prefix = [0.60, 0.75, 0.85]
        base = sum(ramp_prefix[: min(whole, 3)])
        if whole > 3:
            base += float(whole - 3)
        return base + frac

    out["effective_games"] = out["games_remaining"].astype(float)
    cold_mask = pd.Series(False, index=out.index)
    if cold_start_player_keys:
        cold_mask = out["player_key"].isin(cold_start_player_keys)
        out.loc[cold_mask, "effective_games"] = out.loc[cold_mask, "games_remaining"].map(_ramp_games)

    for stat in STAT_LABELS.values():
        cur_col = f"current_{stat}"
        base_col = f"{baseline_label}_{stat}"
        proj_col = f"proj_total_{stat}"

        if cur_col not in out.columns:
            out[cur_col] = None
        if base_col not in out.columns:
            out[base_col] = None

        out[cur_col] = pd.to_numeric(out[cur_col], errors="coerce")
        out[base_col] = pd.to_numeric(out[base_col], errors="coerce")

        if stat in COUNTING_STATS:
            # Convert baseline totals to per-game rates using last-30-days games played.
            safe_games = out["baseline_games"].where(out["baseline_games"] > 0, 1.0)
            if baseline_label == "last30":
                # Apply minimum denominator only to cold-start players; healthy low-sample players
                # should keep their true last-30 per-game pace.
                cold_safe = safe_games.where(safe_games >= MIN_LAST30_GAMES_FOR_RATE, MIN_LAST30_GAMES_FOR_RATE)
                safe_games = safe_games.where(~cold_mask, cold_safe)
            out[base_col] = out[base_col].fillna(0.0) / safe_games
            out[proj_col] = out[cur_col].fillna(0.0) + out[base_col] * out["effective_games"]
        else:
            out[proj_col] = out[cur_col]

    # FG% and FT% projection based on makes/attempts instead of percent extrapolation.
    current_fg = _extract_shooting_components(current_week_stats_df, made_stat_id="4", att_stat_id="3", combo_stat_id="9004003", prefix="current_fg")
    baseline_fg = _extract_shooting_components(baseline_stats_df, made_stat_id="4", att_stat_id="3", combo_stat_id="9004003", prefix=f"{baseline_label}_fg")
    current_ft = _extract_shooting_components(current_week_stats_df, made_stat_id="7", att_stat_id="6", combo_stat_id="9007006", prefix="current_ft")
    baseline_ft = _extract_shooting_components(baseline_stats_df, made_stat_id="7", att_stat_id="6", combo_stat_id="9007006", prefix=f"{baseline_label}_ft")

    out = out.merge(current_fg, on="player_key", how="left")
    out = out.merge(baseline_fg, on="player_key", how="left")
    out = out.merge(current_ft, on="player_key", how="left")
    out = out.merge(baseline_ft, on="player_key", how="left")

    for prefix in [
        "current_fg_made",
        "current_fg_att",
        f"{baseline_label}_fg_made",
        f"{baseline_label}_fg_att",
        "current_ft_made",
        "current_ft_att",
        f"{baseline_label}_ft_made",
        f"{baseline_label}_ft_att",
    ]:
        out[prefix] = pd.to_numeric(out[prefix], errors="coerce").fillna(0.0)

    safe_games = out["baseline_games"].where(out["baseline_games"] > 0, 1.0)
    if baseline_label == "last30":
        cold_safe = safe_games.where(safe_games >= MIN_LAST30_GAMES_FOR_RATE, MIN_LAST30_GAMES_FOR_RATE)
        safe_games = safe_games.where(~cold_mask, cold_safe)
    out[f"{baseline_label}_fg_made_pg"] = out[f"{baseline_label}_fg_made"] / safe_games
    out[f"{baseline_label}_fg_att_pg"] = out[f"{baseline_label}_fg_att"] / safe_games
    out[f"{baseline_label}_ft_made_pg"] = out[f"{baseline_label}_ft_made"] / safe_games
    out[f"{baseline_label}_ft_att_pg"] = out[f"{baseline_label}_ft_att"] / safe_games

    out["future_FGM"] = out[f"{baseline_label}_fg_made_pg"] * out["effective_games"]
    out["future_FGA"] = out[f"{baseline_label}_fg_att_pg"] * out["effective_games"]
    out["future_FTM"] = out[f"{baseline_label}_ft_made_pg"] * out["effective_games"]
    out["future_FTA"] = out[f"{baseline_label}_ft_att_pg"] * out["effective_games"]

    out["total_FGM"] = out["current_fg_made"] + out["future_FGM"]
    out["total_FGA"] = out["current_fg_att"] + out["future_FGA"]
    out["total_FTM"] = out["current_ft_made"] + out["future_FTM"]
    out["total_FTA"] = out["current_ft_att"] + out["future_FTA"]

    out["current_FG%"] = out["current_fg_made"] / out["current_fg_att"].where(out["current_fg_att"] > 0)
    out["future_FG%"] = out["future_FGM"] / out["future_FGA"].where(out["future_FGA"] > 0)
    out["proj_total_FG%"] = out["total_FGM"] / out["total_FGA"].where(out["total_FGA"] > 0)

    out["current_FT%"] = out["current_ft_made"] / out["current_ft_att"].where(out["current_ft_att"] > 0)
    out["future_FT%"] = out["future_FTM"] / out["future_FTA"].where(out["future_FTA"] > 0)
    out["proj_total_FT%"] = out["total_FTM"] / out["total_FTA"].where(out["total_FTA"] > 0)

    preferred_cols = [
        "name",
        "editorial_team_abbr",
        "display_position",
        "selected_position",
        "status",
        "games_remaining",
    ]
    stat_cols = [
        col
        for col in out.columns
        if col.startswith("current_")
        or col.startswith("future_")
        or col.startswith(f"{baseline_label}_")
        or col.startswith("proj_total_")
        or col in {"baseline_games", "total_FGM", "total_FGA", "total_FTM", "total_FTA"}
    ]
    keep_cols = [col for col in preferred_cols if col in out.columns] + sorted(stat_cols)
    return out[keep_cols].sort_values(by=["name"]).reset_index(drop=True)
