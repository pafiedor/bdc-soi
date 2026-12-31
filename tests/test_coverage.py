import numpy as np
import pandas as pd

from bdc_soi.coverage import coverage, to_markdown

COLUMNS = ["quarter", "companies", "with_total", "investments_bn", "assets_bn", "total_unflagged_pct",
           "positions_pct", "within_2_pct", "within_5_pct", "within_2_n"]


def recon(*rows):
    return pd.DataFrame(rows, columns=["cik", "period", "denom", "assets", "denom_flags", "status", "gap_pct"])


def test_every_cell_of_a_two_quarter_table():
    table = coverage(recon(
        (1, "2026-06-30", 40e9, 44e9, np.nan, "ok", -2.0),
        (2, "2026-06-30", np.nan, 5e9, "", "ok", np.nan),             # positions and no total
        (3, "2026-06-30", 500e9, 600e9, "", "out_of_scope", 0.0),
        (1, "2026-03-31", 10e9, 12e9, "", "ok", 1.0),
        (1, "2026-02-28", 999e9, 999e9, "", "ok", 0.0),               # the same company, an earlier period
        (2, "2026-03-31", 30e9, 33e9, "a flag", "ok", -4.0),
    ))
    expected = pd.DataFrame([("2026Q1", 2, 2, 40.0, 45.0, 25.0, 100.0, 25.0, 100.0, 1),
                             ("2026Q2", 2, 1, 40.0, 49.0, 100.0, 100.0, 100.0, 100.0, 1)], columns=COLUMNS)
    pd.testing.assert_frame_equal(table, expected)


def test_shares_are_of_the_sum_of_totals_and_unrounded():
    table = coverage(recon(
        (1, "2025-12-31", 1e9, 1e9, "", "ok", 5.0),
        (2, "2025-12-31", 1e9, 1e9, "", "ok", -5.01),
        (3, "2025-12-31", 1e9, 1e9, "", "no FV on identifier axis", np.nan),   # a total and no positions
    ))
    row = table.iloc[0]
    assert row.total_unflagged_pct == 100.0
    assert row.positions_pct == 2e9 / 3e9 * 100
    assert row.within_2_pct == 0.0
    assert row.within_5_pct == 1e9 / 3e9 * 100
    assert row.within_2_n == 0
    assert (row.companies, row.with_total) == (3, 3)


def test_quarter_without_a_total_has_empty_shares():
    table = coverage(recon((1, "2025-09-30", np.nan, 2e9, np.nan, "ok", np.nan)))
    row = table.iloc[0]
    assert (row.companies, row.with_total, row.investments_bn, row.within_2_n) == (1, 0, 0.0, 0)
    assert table[["total_unflagged_pct", "positions_pct", "within_2_pct", "within_5_pct"]].isna().all().all()


def test_nothing_in_scope_gives_an_empty_table_with_the_columns():
    table = coverage(recon((1, "2025-09-30", 1e9, 1e9, "", "out_of_scope", np.nan)))
    assert table.empty
    assert list(table.columns) == COLUMNS


def test_markdown_table():
    table = pd.DataFrame([("2025Q3", 1, 0, 0.0, 2.04, np.nan, np.nan, np.nan, np.nan, 0),
                          ("2026Q2", 1180, 1175, 1550.26, 1600.0, 99.96, 99.8, 76.04, 90.0, 900)], columns=COLUMNS)
    assert to_markdown(table) == "\n".join([
        "| " + " | ".join(COLUMNS) + " |",
        "|" + " --- |" * len(COLUMNS),
        "| 2025Q3 | 1 | 0 | 0.0 | 2.0 |  |  |  |  | 0 |",
        "| 2026Q2 | 1180 | 1175 | 1550.3 | 1600.0 | 100.0 | 99.8 | 76.0 | 90.0 | 900 |",
    ])
