"""Summarise the reconciliation table by calendar quarter.

Rows with status "out_of_scope" are left out. A row belongs to the calendar quarter in which its period ends, and
a company counts once per quarter, with its latest period. "Total" is the validated total (column denom); the
shares are per cent of the sum of totals in the quarter, and are empty where that sum is zero. A row is within
2 (or 5) per cent if its gap_pct is at most that in absolute value; a row without a gap is not.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from bdc_soi.workdir import UsageError

COUNTS = ("companies", "with_total", "within_2_n")
COLUMNS = ["quarter", "companies", "with_total", "investments_bn", "assets_bn", "total_unflagged_pct",
           "positions_pct", "within_2_pct", "within_5_pct", "within_2_n"]
START, END = "<!-- coverage:start -->", "<!-- coverage:end -->"


def _share(totals: pd.Series, mask: pd.Series) -> float:
    """Per cent of the sum of totals in the rows of the mask; empty where the sum of all of them is zero."""
    whole = totals.sum()
    return totals[mask].sum() / whole * 100 if whole else np.nan


def coverage(recon: pd.DataFrame) -> pd.DataFrame:
    """One row per quarter, in ascending order, from the rows of recon_history.csv. The numbers are not rounded."""
    r = recon[recon.status != "out_of_scope"]
    r = r.assign(quarter=pd.to_datetime(r.period).dt.to_period("Q").astype(str))
    r = r.sort_values("period").drop_duplicates(["cik", "quarter"], keep="last")

    rows = []
    for quarter, g in r.groupby("quarter"):
        within_2 = g.gap_pct.abs() <= 2
        rows.append(dict(quarter=quarter, companies=g.cik.nunique(), with_total=int(g.denom.notna().sum()),
                         investments_bn=g.denom.sum() / 1e9, assets_bn=g.assets.sum() / 1e9,
                         total_unflagged_pct=_share(g.denom, g.denom_flags.fillna("") == ""),
                         positions_pct=_share(g.denom, g.status == "ok"), within_2_pct=_share(g.denom, within_2),
                         within_5_pct=_share(g.denom, g.gap_pct.abs() <= 5), within_2_n=int(within_2.sum())))
    return pd.DataFrame(rows, columns=COLUMNS)


def _cell(column: str, value: object) -> str:
    if column == "quarter":
        return str(value)
    if pd.isna(value):
        return ""
    return f"{value:.0f}" if column in COUNTS else f"{value:.1f}"


def to_markdown(table: pd.DataFrame) -> str:
    """The table of coverage() as a GitHub table: one decimal for $bn and per cent, counts as integers."""
    lines = ["| " + " | ".join(table.columns) + " |", "|" + " --- |" * len(table.columns)]
    for row in table.itertuples(index=False):
        lines.append("| " + " | ".join(_cell(c, v) for c, v in zip(table.columns, row, strict=True)) + " |")
    return "\n".join(lines)


def read_block(path: Path) -> tuple[str, str]:
    """What a Markdown file has before and after its two markers; UsageError if it does not have one pair."""
    if not path.is_file():
        raise UsageError(f"{path} is not there")
    text = path.read_text(encoding="utf-8")
    if text.count(START) != 1 or text.count(END) != 1 or text.index(END) < text.index(START):
        raise UsageError(f"{path} needs one {START} and, after it, one {END}")
    before, rest = text.split(START)
    return before, rest.split(END)[1]


def replace_block(path: Path, markdown: str) -> None:
    """Put the table between the two markers of a Markdown file, in place of what is there."""
    before, after = read_block(path)
    path.write_text(f"{before}{START}\n{markdown}\n{END}{after}", encoding="utf-8")
