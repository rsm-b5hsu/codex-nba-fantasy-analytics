from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.worksheet import Worksheet


DISPLAY_STATS = ["FG%", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]
COUNTING_STATS = {"3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"}
STAT_IMPORTANCE_ORDER = ["FG%", "FT%", "3PTM", "PTS", "REB", "AST", "ST", "BLK", "TO"]


def _safe_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _build_comparison_block(df: pd.DataFrame, label: str) -> pd.DataFrame:
    out = pd.DataFrame()
    out["Team"] = df.get("editorial_team_abbr", "")
    player_names = df["name"].astype(str) if "name" in df.columns else pd.Series([""] * len(df))
    status = df["status"].fillna("").astype(str).str.upper() if "status" in df.columns else pd.Series([""] * len(df))
    inj_mask = status.str.contains("INJ")
    out["Players"] = player_names.where(~inj_mask, player_names + " [INJ]")
    out["Pos"] = df.get("display_position", "")
    out["Games"] = df.get("games_remaining", 0)

    for stat in DISPLAY_STATS:
        out[f"Now {stat}"] = pd.to_numeric(df.get(f"current_{stat}", None), errors="coerce")
    for stat in DISPLAY_STATS:
        total_col = pd.to_numeric(df.get(f"proj_total_{stat}", None), errors="coerce")
        out[f"Total {stat}"] = total_col
        if stat in COUNTING_STATS:
            out[f"Future {stat}"] = total_col - out[f"Now {stat}"].fillna(0.0)
        else:
            out[f"Future {stat}"] = pd.to_numeric(df.get(f"future_{stat}", None), errors="coerce")

    # Keep first four columns, then Total -> Future -> Now in importance order.
    ordered_cols = ["Players", "Team", "Pos", "Games"]
    for stat in STAT_IMPORTANCE_ORDER:
        ordered_cols.append(f"Total {stat}")
    for stat in STAT_IMPORTANCE_ORDER:
        ordered_cols.append(f"Future {stat}")
    for stat in STAT_IMPORTANCE_ORDER:
        ordered_cols.append(f"Now {stat}")
    out = out[ordered_cols]

    totals: dict[str, object] = {"Players": f"{label} Totals", "Team": "", "Pos": "", "Games": out["Games"].sum()}
    for stat in DISPLAY_STATS:
        now_num = pd.to_numeric(out[f"Now {stat}"], errors="coerce")
        future_num = pd.to_numeric(out[f"Future {stat}"], errors="coerce")
        total_num = pd.to_numeric(out[f"Total {stat}"], errors="coerce")
        if stat in COUNTING_STATS:
            totals[f"Now {stat}"] = now_num.fillna(0.0).sum()
            totals[f"Future {stat}"] = future_num.fillna(0.0).sum()
            totals[f"Total {stat}"] = total_num.fillna(0.0).sum()
        else:
            totals[f"Now {stat}"] = now_num.mean()
            totals[f"Future {stat}"] = future_num.mean()
            totals[f"Total {stat}"] = total_num.mean()

    # Override FG%/FT% totals with attempt-weighted means using makes/attempts from source df.
    def _weighted_pct(made_col: str, att_col: str) -> float | None:
        if made_col not in df.columns or att_col not in df.columns:
            return None
        total_att = pd.to_numeric(df[att_col], errors="coerce").fillna(0.0).sum()
        if total_att <= 0:
            return None
        return pd.to_numeric(df[made_col], errors="coerce").fillna(0.0).sum() / total_att

    totals["Now FG%"] = _weighted_pct("current_fg_made", "current_fg_att")
    totals["Future FG%"] = _weighted_pct("future_FGM", "future_FGA")
    totals["Total FG%"] = _weighted_pct("total_FGM", "total_FGA")
    totals["Now FT%"] = _weighted_pct("current_ft_made", "current_ft_att")
    totals["Future FT%"] = _weighted_pct("future_FTM", "future_FTA")
    totals["Total FT%"] = _weighted_pct("total_FTM", "total_FTA")

    out = pd.concat([out, pd.DataFrame([totals])], ignore_index=True)
    return out



def _build_single_day_projection_block(
    df: pd.DataFrame,
    label: str,
    day: str,
    active_days: list[str],
    day_flags_df: pd.DataFrame,
    baseline_label: str = "last30",
) -> pd.DataFrame:
    cols = ["Players", "Team", "Pos", "Games", *STAT_IMPORTANCE_ORDER]
    if df.empty or day not in {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}:
        return pd.DataFrame(columns=cols)

    out = df.copy()
    day_cols = [d for d in active_days if d in {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}]
    if not day_flags_df.empty and day in day_flags_df.columns:
        keep_cols = ["editorial_team_abbr", *[d for d in day_cols if d in day_flags_df.columns]]
        out = out.merge(
            day_flags_df[keep_cols].drop_duplicates(subset=["editorial_team_abbr"]),
            on="editorial_team_abbr",
            how="left",
        )

    player_names = out["name"].astype(str) if "name" in out.columns else pd.Series([""] * len(out))
    status = out["status"].fillna("").astype(str).str.upper() if "status" in out.columns else pd.Series([""] * len(out))
    inj_mask = status.str.contains("INJ")
    out_mask = (~inj_mask) & status.str.startswith("O")
    plays = pd.to_numeric(out.get(day, 0), errors="coerce").fillna(0.0).clip(lower=0.0, upper=1.0)
    if day_cols:
        first_sched = pd.Series("", index=out.index, dtype=object)
        for d in day_cols:
            day_play = pd.to_numeric(out.get(d, 0), errors="coerce").fillna(0.0) > 0
            first_sched = first_sched.mask((first_sched == "") & day_play, d)
        plays = plays.where(~(out_mask & first_sched.eq(day)), 0.0)
    plays = plays.where(~inj_mask, 0.0)

    out = out.loc[plays > 0].copy()
    plays = plays.loc[out.index]
    player_names = player_names.loc[out.index]
    status = status.loc[out.index]
    inj_mask = status.str.contains("INJ")

    board = pd.DataFrame()
    board["Players"] = player_names.where(~inj_mask, player_names + " [INJ]")
    board["Team"] = out.get("editorial_team_abbr", "")
    board["Pos"] = out.get("display_position", "")
    board["Games"] = plays

    for stat in COUNTING_STATS:
        rate_col = f"{baseline_label}_{stat}"
        board[stat] = pd.to_numeric(out.get(rate_col, 0), errors="coerce").fillna(0.0) * plays

    fgm = pd.to_numeric(out.get(f"{baseline_label}_fg_made_pg", 0), errors="coerce").fillna(0.0) * plays
    fga = pd.to_numeric(out.get(f"{baseline_label}_fg_att_pg", 0), errors="coerce").fillna(0.0) * plays
    ftm = pd.to_numeric(out.get(f"{baseline_label}_ft_made_pg", 0), errors="coerce").fillna(0.0) * plays
    fta = pd.to_numeric(out.get(f"{baseline_label}_ft_att_pg", 0), errors="coerce").fillna(0.0) * plays
    board["FG%"] = fgm / fga.where(fga > 0)
    board["FT%"] = ftm / fta.where(fta > 0)
    board = board[cols]

    totals = {"Players": f"{label} Totals", "Team": "", "Pos": "", "Games": pd.to_numeric(board["Games"], errors="coerce").fillna(0.0).sum()}
    for stat in DISPLAY_STATS:
        values = pd.to_numeric(board[stat], errors="coerce")
        totals[stat] = values.fillna(0.0).sum() if stat in COUNTING_STATS else values.mean()

    return pd.concat([board, pd.DataFrame([totals])], ignore_index=True)

def _build_average_impact_block(df: pd.DataFrame, label: str) -> pd.DataFrame:
    if df.empty:
        empty_cols = [
            "Players",
            "Team",
            "Pos",
            "GP Used",
            "Source",
            "Avg FG%",
            "Avg FT%",
            "Avg 3PTM",
            "Avg PTS",
            "Avg REB",
            "Avg AST",
            "Avg ST",
            "Avg BLK",
            "Avg TO",
        ]
        out = pd.DataFrame(columns=empty_cols)
        totals = {
            "Players": f"{label} Avg",
            "Team": "",
            "Pos": "",
            "GP Used": 0.0,
            "Source": "",
            "Avg FG%": None,
            "Avg FT%": None,
            "Avg 3PTM": None,
            "Avg PTS": None,
            "Avg REB": None,
            "Avg AST": None,
            "Avg ST": None,
            "Avg BLK": None,
            "Avg TO": None,
        }
        return pd.concat([out, pd.DataFrame([totals])], ignore_index=True)

    out = pd.DataFrame()
    out["Team"] = df.get("editorial_team_abbr", "")
    player_names = df["name"].astype(str) if "name" in df.columns else pd.Series([""] * len(df))
    status = df["status"].fillna("").astype(str).str.upper() if "status" in df.columns else pd.Series([""] * len(df))
    inj_mask = status.str.contains("INJ")
    out["Players"] = player_names.where(~inj_mask, player_names + " [INJ]")
    out["Pos"] = df.get("display_position", "")
    out["GP Used"] = pd.to_numeric(df.get("avg_gp_used", 0), errors="coerce").fillna(0.0)
    out["Source"] = df.get("avg_source", "")

    out["Avg FG%"] = pd.to_numeric(df.get("avg_FG%", None), errors="coerce")
    out["Avg FT%"] = pd.to_numeric(df.get("avg_FT%", None), errors="coerce")
    out["Avg 3PTM"] = pd.to_numeric(df.get("avg_3PTM", 0), errors="coerce")
    out["Avg PTS"] = pd.to_numeric(df.get("avg_PTS", 0), errors="coerce")
    out["Avg REB"] = pd.to_numeric(df.get("avg_REB", 0), errors="coerce")
    out["Avg AST"] = pd.to_numeric(df.get("avg_AST", 0), errors="coerce")
    out["Avg ST"] = pd.to_numeric(df.get("avg_ST", 0), errors="coerce")
    out["Avg BLK"] = pd.to_numeric(df.get("avg_BLK", 0), errors="coerce")
    out["Avg TO"] = pd.to_numeric(df.get("avg_TO", 0), errors="coerce")

    ordered = [
        "Players",
        "Team",
        "Pos",
        "GP Used",
        "Source",
        "Avg FG%",
        "Avg FT%",
        "Avg 3PTM",
        "Avg PTS",
        "Avg REB",
        "Avg AST",
        "Avg ST",
        "Avg BLK",
        "Avg TO",
    ]
    out = out[ordered]

    totals: dict[str, object] = {"Players": f"{label} Avg", "Team": "", "Pos": "", "GP Used": out["GP Used"].mean(), "Source": ""}
    for col in ["Avg FG%", "Avg FT%"]:
        totals[col] = pd.to_numeric(out[col], errors="coerce").mean()
    for col in ["Avg 3PTM", "Avg PTS", "Avg REB", "Avg AST", "Avg ST", "Avg BLK", "Avg TO"]:
        totals[col] = pd.to_numeric(out[col], errors="coerce").mean()

    out = pd.concat([out, pd.DataFrame([totals])], ignore_index=True)
    return out


def _style_matchup_board(ws: Worksheet) -> None:
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill(fill_type="solid", fgColor="D9D9D9")
    section_fill = PatternFill(fill_type="solid", fgColor="BFBFBF")
    totals_fill = PatternFill(fill_type="solid", fgColor="EDEDED")

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    widths = {
        "A": 26,  # Players
        "B": 8,   # Team
        "C": 11,  # Pos
        "D": 8,   # Games
    }
    for col_idx in range(5, ws.max_column + 1):
        col = ws.cell(row=1, column=col_idx).column_letter
        widths[col] = 10
    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    max_row = ws.max_row
    max_col = ws.max_column

    for c in range(1, max_col + 1):
        cell = ws.cell(row=1, column=c)
        header = str(cell.value or "")
        if header.startswith("Future "):
            cell.font = Font(bold=True, color="1F4E78")
        elif header.startswith("Now "):
            cell.font = Font(bold=True, color="385723")
        elif header.startswith("Total "):
            cell.font = Font(bold=True, color="7F6000")
        else:
            cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    for r in range(2, max_row + 1):
        player_val = ws.cell(row=r, column=1).value
        for c in range(1, max_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = border
            if c == 1:
                cell.alignment = Alignment(horizontal="left", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="center", vertical="center")

        if isinstance(player_val, str) and player_val in {"MY TEAM", "OPPONENT"}:
            for c in range(1, max_col + 1):
                cell = ws.cell(row=r, column=c)
                cell.fill = section_fill
                cell.font = Font(bold=True)
        elif isinstance(player_val, str) and player_val.endswith("Totals"):
            for c in range(1, max_col + 1):
                cell = ws.cell(row=r, column=c)
                cell.fill = totals_fill
                cell.font = Font(bold=True)
        elif isinstance(player_val, str) and "[INJ]" in player_val:
            ws.cell(row=r, column=1).font = Font(color="C00000", bold=True)

    header_map = {ws.cell(row=1, column=c).value: c for c in range(1, max_col + 1)}
    percent_headers = {"Now FG%", "Future FG%", "Total FG%", "Now FT%", "Future FT%", "Total FT%"}
    integer_headers = {"Games"}

    for name, col in header_map.items():
        if name in percent_headers:
            for r in range(2, max_row + 1):
                ws.cell(row=r, column=col).number_format = "0.000"
        elif name in integer_headers:
            for r in range(2, max_row + 1):
                ws.cell(row=r, column=col).number_format = "0"
        else:
            if col >= 4:
                for r in range(2, max_row + 1):
                    ws.cell(row=r, column=col).number_format = "0.0"



def _style_daily_board(ws: Worksheet) -> None:
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill(fill_type="solid", fgColor="D9D9D9")
    section_fill = PatternFill(fill_type="solid", fgColor="BFBFBF")
    totals_fill = PatternFill(fill_type="solid", fgColor="EDEDED")

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    widths = {"A": 26, "B": 8, "C": 11, "D": 8}
    for col_idx in range(5, ws.max_column + 1):
        widths[ws.cell(row=1, column=col_idx).column_letter] = 10
    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    max_row = ws.max_row
    max_col = ws.max_column

    for c in range(1, max_col + 1):
        cell = ws.cell(row=1, column=c)
        header = str(cell.value or "")
        if header == "Games":
            cell.font = Font(bold=True, color="7F6000")
        elif header in DISPLAY_STATS:
            cell.font = Font(bold=True, color="1F4E78")
        else:
            cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    for r in range(2, max_row + 1):
        player_val = ws.cell(row=r, column=1).value
        for c in range(1, max_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = border
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=r, column=1).alignment = Alignment(horizontal="left", vertical="center")

        if isinstance(player_val, str) and player_val in {"MY TEAM", "OPPONENT"}:
            for c in range(1, max_col + 1):
                cell = ws.cell(row=r, column=c)
                cell.fill = section_fill
                cell.font = Font(bold=True)
        elif isinstance(player_val, str) and player_val.endswith("Totals"):
            for c in range(1, max_col + 1):
                cell = ws.cell(row=r, column=c)
                cell.fill = totals_fill
                cell.font = Font(bold=True)
        elif isinstance(player_val, str) and "[INJ]" in player_val:
            ws.cell(row=r, column=1).font = Font(color="C00000", bold=True)

    for c in range(1, max_col + 1):
        header = str(ws.cell(row=1, column=c).value or "")
        for r in range(2, max_row + 1):
            cell = ws.cell(row=r, column=c)
            if header == "Games":
                cell.number_format = "0"
            elif header in {"FG%", "FT%"}:
                cell.number_format = "0.000"
            elif c >= 4:
                cell.number_format = "0.0"

def _style_average_board(ws: Worksheet) -> None:
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill(fill_type="solid", fgColor="D9D9D9")
    section_fill = PatternFill(fill_type="solid", fgColor="BFBFBF")
    totals_fill = PatternFill(fill_type="solid", fgColor="EDEDED")

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 8
    ws.column_dimensions["C"].width = 11
    ws.column_dimensions["D"].width = 8
    for col_idx in range(5, ws.max_column + 1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = 10

    max_row = ws.max_row
    max_col = ws.max_column
    for c in range(1, max_col + 1):
        cell = ws.cell(row=1, column=c)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    for r in range(2, max_row + 1):
        player_val = ws.cell(row=r, column=1).value
        for c in range(1, max_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = border
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=r, column=1).alignment = Alignment(horizontal="left", vertical="center")

        if isinstance(player_val, str) and player_val in {"MY TEAM AVG", "OPPONENT AVG"}:
            for c in range(1, max_col + 1):
                cell = ws.cell(row=r, column=c)
                cell.fill = section_fill
                cell.font = Font(bold=True)
        elif isinstance(player_val, str) and player_val.endswith("Avg"):
            for c in range(1, max_col + 1):
                cell = ws.cell(row=r, column=c)
                cell.fill = totals_fill
                cell.font = Font(bold=True)
        elif isinstance(player_val, str) and "[INJ]" in player_val:
            ws.cell(row=r, column=1).font = Font(color="C00000", bold=True)

    for c in range(1, max_col + 1):
        header = ws.cell(row=1, column=c).value
        if header in {"Avg FG%", "Avg FT%"}:
            for r in range(2, max_row + 1):
                ws.cell(row=r, column=c).number_format = "0.000"
        elif header in {"GP Used"}:
            for r in range(2, max_row + 1):
                ws.cell(row=r, column=c).number_format = "0"
        elif isinstance(header, str) and header.startswith("Avg "):
            for r in range(2, max_row + 1):
                ws.cell(row=r, column=c).number_format = "0.0"


def _style_injury_tracking(ws: Worksheet) -> None:
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill(fill_type="solid", fgColor="D9D9D9")

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    for c in range(1, ws.max_column + 1):
        cell = ws.cell(row=1, column=c)
        header = str(cell.value or "")
        if header == "fit_score":
            cell.font = Font(bold=True, color="1F4E78")
        else:
            cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    for col_idx in range(1, ws.max_column + 1):
        col = ws.cell(row=1, column=col_idx).column_letter
        ws.column_dimensions[col].width = 12
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 8
    ws.column_dimensions["C"].width = 12

    for r in range(2, ws.max_row + 1):
        player = ws.cell(row=r, column=1).value
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = border
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=r, column=1).alignment = Alignment(horizontal="left", vertical="center")
        if isinstance(player, str) and "INJ" in player:
            ws.cell(row=r, column=1).font = Font(color="C00000", bold=True)


def write_excel_report(
    output_path: Path,
    roster_me: pd.DataFrame,
    roster_opp: pd.DataFrame,
    player_proj_me: pd.DataFrame,
    player_proj_opp: pd.DataFrame,
    free_agents_df: pd.DataFrame,
    notes_df: pd.DataFrame,
    day_flags_df: pd.DataFrame,
    week_start: str | None,
    week_end: str | None,
    baseline_label: str = "last30",
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        my_block = _build_comparison_block(player_proj_me, "My Team")
        opp_block = _build_comparison_block(player_proj_opp, "Opponent")
        spacer = pd.DataFrame([{}])
        board = pd.concat(
            [
                pd.DataFrame([{"Players": "MY TEAM"}]),
                my_block,
                spacer,
                pd.DataFrame([{"Players": "OPPONENT"}]),
                opp_block,
            ],
            ignore_index=True,
        )

        start = _safe_date(week_start)
        end = _safe_date(week_end)
        today = date.today()
        active_days: list[str] = []
        if start and end:
            current = max(start, today)
            while current <= end:
                active_days.append(current.strftime("%a"))
                current += timedelta(days=1)
        if not active_days:
            active_days = [d for d in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] if d in day_flags_df.columns]

        board.to_excel(writer, sheet_name="Matchup Board", index=False)
        _style_matchup_board(writer.book["Matchup Board"])

        for day in active_days:
            my_daily = _build_single_day_projection_block(player_proj_me, "My Team", day, active_days, day_flags_df, baseline_label=baseline_label)
            opp_daily = _build_single_day_projection_block(player_proj_opp, "Opponent", day, active_days, day_flags_df, baseline_label=baseline_label)
            daily_board = pd.concat(
                [
                    pd.DataFrame([{"Players": "MY TEAM"}]),
                    my_daily,
                    spacer,
                    pd.DataFrame([{"Players": "OPPONENT"}]),
                    opp_daily,
                ],
                ignore_index=True,
            )
            sheet_name = f"Daily {day}"
            daily_board.to_excel(writer, sheet_name=sheet_name, index=False)
            _style_daily_board(writer.book[sheet_name])

        free_agents_df.to_excel(writer, sheet_name="Injury Tracking Lists", index=False)
        _style_injury_tracking(writer.book["Injury Tracking Lists"])


def write_matchup_board_only(
    output_path: Path,
    player_proj_me: pd.DataFrame,
    player_proj_opp: pd.DataFrame,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    my_block = _build_comparison_block(player_proj_me, "My Team")
    opp_block = _build_comparison_block(player_proj_opp, "Opponent")
    spacer = pd.DataFrame([{}])
    board = pd.concat(
        [
            pd.DataFrame([{"Players": "MY TEAM"}]),
            my_block,
            spacer,
            pd.DataFrame([{"Players": "OPPONENT"}]),
            opp_block,
        ],
        ignore_index=True,
    )

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        board.to_excel(writer, sheet_name="Matchup Board", index=False)
        _style_matchup_board(writer.book["Matchup Board"])
