"""The build step: positions, facts and the reconciliation, and what happens to filings that cannot be used."""
import gzip

import pandas as pd
import pyarrow.parquet as pq
import pytest

from bdc_soi import denominators
from bdc_soi.build import BuildResult, build
from bdc_soi.workdir import UsageError, Workdir
from fixtures import instance

FV = "InvestmentOwnedAtFairValue"
CO = "InvestmentOwnedAtCost"
PR = "InvestmentOwnedBalancePrincipalAmount"
PERIOD = "2026-06-30"
RECON_COLUMNS = ["cik", "name", "period", "form", "acc", "filed", "fv_total", "assets", "net_assets", "denom_flags",
                 "naive_sum", "clean_sum", "lines", "denom", "denom_src", "denom_note", "status", "gap_pct"]


def loan(name, value):
    return name, {FV: str(value), CO: str(value), PR: str(value)}


LOANS = [loan("Acme, Term loan", 60_000_000), loan("Birch, Term loan", 40_000_000)]
TOTALS = {FV: "100000000", "Assets": "120000000", "AssetsNet": "70000000"}
GOOD = instance(PERIOD, LOANS, totals=TOTALS)


def workdir(root, filings, scope_end=None):
    """A workdir ready to build. A filing is a dict: cik, body (None: not on disk), and any log cell to override."""
    w = Workdir.at(root / "work")
    w.raw.mkdir(parents=True)
    w.out.mkdir()
    rows = []
    for f in filings:
        cells = {"acc": f"{f['cik']:04d}", "period": PERIOD, "form": "10-Q", "filed": "2026-08-01", "status": "ok", **f}
        body = cells.pop("body")
        name = f"raw/{cells['period']}/{cells['cik']}_{cells['acc']}_x_htm.xml"
        if body is not None:
            (w.root / name).parent.mkdir(exist_ok=True)
            (w.root / name).write_bytes(body)
        fetched = cells["status"] == "ok"
        rows.append({"name": f"Fund {cells['cik']}", "instance": name if fetched else None, **cells})
    pd.DataFrame(rows).to_csv(w.out / "fetch_log_history.csv", index=False)
    ciks = sorted({f["cik"] for f in filings})
    pd.DataFrame({"cik": ciks, "scope_end": [(scope_end or {}).get(c) for c in ciks]}).to_csv(
        w.out / "universe.csv", index=False)
    denominators.run(w, workers=1)
    return w


@pytest.fixture
def synthetic_workdir(tmp_path):
    return workdir(tmp_path, [{"cik": cik, "body": GOOD} for cik in (1, 2, 3)])


def recon(w):
    return pd.read_csv(w.out / "recon_history.csv", dtype={"acc": str}).set_index("cik")


def panel(w):
    return pd.read_csv(w.out / "recon_gap_panel.csv")


# what is written

def test_three_good_filings(synthetic_workdir):
    assert build(synthetic_workdir) == BuildResult(filings=3, ok=3, out_of_scope=0, no_positions=0, parse_errors=0,
                                                   lines=6)
    R = pd.read_csv(synthetic_workdir.out / "recon_history.csv")
    assert list(R) == RECON_COLUMNS
    assert (R.clean_sum == 1e8).all() and (R.gap_pct == 0).all() and (R.net_assets == 7e7).all()
    P = panel(synthetic_workdir)
    assert list(P) == ["cik", "name", PERIOD]
    assert list(P.cik) == [1, 2, 3] and (P[PERIOD] == 0).all()


def test_a_removed_line_stays_in_positions_with_its_verdict(tmp_path):
    body = instance(PERIOD, [*LOANS, ("Total investments", {FV: "100000000"})], totals=TOTALS)
    w = workdir(tmp_path, [{"cik": 1, "body": body}])
    result = build(w)
    assert (result.lines, result.removed) == (2, {"block": 1})
    r = recon(w).loc[1]
    assert (r.naive_sum, r.clean_sum, r.lines, r.gap_pct) == (2e8, 1e8, 2, 0)
    P = pd.read_parquet(w.out / "positions" / "positions_2026.parquet").set_index("inv_id")
    assert dict(P["drop"]) == {"Acme, Term loan": "", "Birch, Term loan": "", "Total investments": "block"}
    assert dict(P.ord) == {"Acme, Term loan": 0, "Birch, Term loan": 1, "Total investments": 2}


def test_a_line_worth_most_of_the_filing_total_is_removed(tmp_path):
    body = instance(PERIOD, [*LOANS, ("Investments before cash", {FV: "97000000"})], totals=TOTALS)
    w = workdir(tmp_path, [{"cik": 1, "body": body}])
    build(w)
    P = pd.read_parquet(w.out / "positions" / "positions_2026.parquet").set_index("inv_id")
    assert P["drop"]["Investments before cash"] == "grand"


def test_the_gap_is_the_percentage_by_which_the_lines_miss_the_total(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "body": instance(PERIOD, LOANS, totals={FV: "75000000"})}])
    build(w)
    assert recon(w).gap_pct[1] == pytest.approx(100 / 3)
    assert panel(w)[PERIOD][0] == 33.33


def test_the_lines_decide_between_two_totals_of_the_filer(tmp_path):
    totals = {FV: "80000000", "InvestmentsFairValueDisclosure": "100000000"}
    w = workdir(tmp_path, [{"cik": 1, "body": instance(PERIOD, LOANS, totals=totals)}])
    build(w)
    r = recon(w).loc[1]
    assert (r.fv_total, r.denom, r.denom_src, r.denom_note) == (8e7, 1e8, "fv_disc", "position_adjudicated")
    assert r.gap_pct == 0


def test_of_a_fact_given_twice_the_first_counts(tmp_path):
    body = instance(PERIOD, [*LOANS, loan("Acme, Term loan", 50_000_000)], totals=TOTALS)
    w = workdir(tmp_path, [{"cik": 1, "body": body}])
    build(w)
    assert (recon(w).lines[1], recon(w).clean_sum[1]) == (2, 1e8)


def test_facts_keep_every_concept_as_written(tmp_path):
    body = instance(PERIOD, [("Acme, Term loan", {FV: "60,000,000", "InvestmentMaturityDate": "2030-01-01"})])
    w = workdir(tmp_path, [{"cik": 1, "body": body}])
    build(w)
    F = pd.read_parquet(w.out / "facts_long" / "facts_long_2026.parquet")
    assert list(F) == ["cik", "period", "inv_id", "concept", "val"]
    assert dict(zip(F.concept, F.val, strict=True)) == {FV: "60,000,000", "InvestmentMaturityDate": "2030-01-01"}
    P = pd.read_parquet(w.out / "positions" / "positions_2026.parquet")
    assert "InvestmentMaturityDate" not in P
    assert P[FV][0] == 6e7


def test_one_file_per_period_year_in_zstd(tmp_path):
    old = instance("2025-12-31", LOANS, totals=TOTALS)
    w = workdir(tmp_path, [{"cik": 1, "body": GOOD}, {"cik": 1, "acc": "0002", "period": "2025-12-31", "body": old}])
    build(w)
    for name in ("positions", "facts_long"):
        files = sorted((w.out / name).iterdir())
        assert [f.name for f in files] == [f"{name}_2025.parquet", f"{name}_2026.parquet"]
        assert [set(pd.read_parquet(f).period) for f in files] == [{"2025-12-31"}, {PERIOD}]
        assert pq.ParquetFile(files[0]).metadata.row_group(0).column(0).compression == "ZSTD"


def test_reconciliation_is_sorted_by_period_then_largest_total(tmp_path):
    small = instance(PERIOD, LOANS, totals={FV: "50000000"})
    old = instance("2025-12-31", LOANS, totals=TOTALS)
    w = workdir(tmp_path, [{"cik": 1, "body": small}, {"cik": 2, "body": GOOD},
                           {"cik": 3, "period": "2025-12-31", "body": old}])
    build(w)
    assert list(recon(w).index) == [3, 2, 1]


def test_a_rebuild_removes_the_yearly_files_it_did_not_write(tmp_path):
    old = instance("2025-12-31", LOANS, totals=TOTALS)
    w = workdir(tmp_path, [{"cik": 1, "body": GOOD}, {"cik": 1, "acc": "0002", "period": "2025-12-31", "body": old}])
    build(w)
    (w.out / "positions" / "notes.txt").touch()     # not the build's own file
    for path in (w.raw / "2025-12-31").iterdir():
        path.write_bytes(b"")
    build(w)
    assert sorted(p.name for p in (w.out / "positions").iterdir()) == ["notes.txt", "positions_2026.parquet"]
    assert [p.name for p in (w.out / "facts_long").iterdir()] == ["facts_long_2026.parquet"]
    for path in (w.raw / PERIOD).iterdir():
        path.write_bytes(b"")
    build(w)                                        # nothing at all to write
    assert [p.name for p in (w.out / "positions").iterdir()] == ["notes.txt"]
    assert list((w.out / "facts_long").iterdir()) == []


# which filing is read

def test_of_two_filings_for_a_period_the_one_with_positions_is_read(tmp_path):
    amendment = instance(PERIOD, [], totals=TOTALS)
    w = workdir(tmp_path, [{"cik": 1, "body": GOOD},
                           {"cik": 1, "acc": "0002", "filed": "2026-09-01", "body": amendment}])
    assert build(w).filings == 1
    assert recon(w).acc[1] == "0001"


def test_of_two_equal_filings_the_latest_filed_is_read(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "body": GOOD}, {"cik": 1, "acc": "0002", "filed": "2026-09-01", "body": GOOD}])
    build(w)
    assert recon(w).acc[1] == "0002"


def test_an_amendment_without_a_total_does_not_replace_a_filing_with_one(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "body": instance(PERIOD, [], totals=TOTALS)},
                           {"cik": 1, "acc": "0002", "filed": "2026-09-01", "body": instance(PERIOD, [])}])
    build(w)
    assert recon(w).acc[1] == "0001"


def test_a_filing_that_does_not_parse_gives_way_to_one_that_does(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "body": GOOD},
                           {"cik": 1, "acc": "0002", "filed": "2026-09-01", "body": b"<not xml"}])
    result = build(w)
    assert (result.ok, result.parse_errors) == (1, 0)
    assert recon(w).acc[1] == "0001"


def test_filings_without_an_instance_are_left_out(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "body": GOOD}, {"cik": 2, "status": "no inline XBRL instance", "body": None}])
    build(w)
    assert list(recon(w).index) == [1]


# filings that cannot be used

@pytest.mark.parametrize("body", [b"<not xml", b"", GOOD[:len(GOOD) // 2]])
def test_a_corrupt_instance_is_a_status_not_a_stop(synthetic_workdir, body):
    (synthetic_workdir.raw / PERIOD / "1_0001_x_htm.xml").write_bytes(body)
    result = build(synthetic_workdir)
    R = pd.read_csv(synthetic_workdir.out / "recon_history.csv")
    assert result.parse_errors == 1 and R.loc[R.cik == 1, "status"].str.startswith("parse error: ").all()
    assert (R.status == "ok").sum() == 2
    assert R.loc[R.cik == 1, "status"].str.len().max() <= 120
    assert str(synthetic_workdir.root) not in (synthetic_workdir.out / "recon_history.csv").read_text()
    assert list(panel(synthetic_workdir).cik) == [2, 3]


def test_a_half_written_gzip_is_a_parse_error(synthetic_workdir):
    path = synthetic_workdir.raw / PERIOD / "1_0001_x_htm.xml"
    path.unlink()
    path.with_name(path.name + ".gz").write_bytes(gzip.compress(GOOD)[:100])
    assert build(synthetic_workdir).parse_errors == 1


def test_a_missing_instance_is_named_within_the_workdir(synthetic_workdir):
    (synthetic_workdir.raw / PERIOD / "1_0001_x_htm.xml").unlink()
    build(synthetic_workdir)
    assert recon(synthetic_workdir).status[1] == f"parse error: FileNotFoundError: raw/{PERIOD}/1_0001_x_htm.xml"


def test_a_long_error_is_cut(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "acc": "1" * 120, "body": None}])
    build(w)
    assert len(recon(w).status[1]) == 120


def test_periods_after_scope_end_are_out_of_scope(tmp_path):
    w = workdir(tmp_path, [{"cik": cik, "body": GOOD} for cik in (1, 2, 3)],
                scope_end={1: "2026-06-29", 2: PERIOD})
    result = build(w)
    assert (result.ok, result.out_of_scope, result.lines) == (2, 1, 4)
    R = recon(w)
    assert dict(R.status) == {1: "out_of_scope", 2: "ok", 3: "ok"}
    assert pd.isna(R.gap_pct[1]) and pd.isna(R.clean_sum[1])
    assert set(pd.read_parquet(w.out / "positions" / "positions_2026.parquet").cik) == {"2", "3"}


def test_positions_without_a_total_have_no_gap(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "body": instance(PERIOD, LOANS)}])
    assert build(w) == BuildResult(filings=1, ok=1, out_of_scope=0, no_positions=0, parse_errors=0, lines=2)
    r = recon(w).loc[1]
    assert (r.status, r.clean_sum) == ("ok", 1e8)
    assert pd.isna(r.denom) and pd.isna(r.gap_pct)
    assert len(panel(w)) == 0


def test_a_total_without_positions_is_a_status(tmp_path):
    w = workdir(tmp_path, [{"cik": 1, "body": GOOD}, {"cik": 2, "body": instance(PERIOD, [], totals=TOTALS)}])
    result = build(w)
    assert (result.filings, result.ok, result.no_positions) == (2, 1, 1)
    r = recon(w).loc[2]
    assert (r.status, r.denom) == ("no SoI facts on identifier axis", 1e8)
    assert pd.isna(r.gap_pct)


@pytest.mark.parametrize("values", [{CO: "5"}, {"InvestmentMaturityDate": "2030-01-01"}, {FV: "n/a"}])
def test_positions_without_a_fair_value_are_a_status(tmp_path, values):
    w = workdir(tmp_path, [{"cik": 1, "body": instance(PERIOD, [("Acme, Term loan", values)], totals=TOTALS)}])
    result = build(w)
    assert (result.no_positions, result.lines) == (1, 0)
    assert recon(w).status[1] == "no FV on identifier axis"
    assert (w.out / "facts_long" / "facts_long_2026.parquet").is_file()
    assert not (w.out / "positions").exists()


@pytest.mark.parametrize("filing,counts", [
    ({"body": instance(PERIOD, [], totals=TOTALS)}, {"filings": 1, "no_positions": 1}),
    ({"body": b""}, {"filings": 1, "parse_errors": 1}),
])
def test_a_build_without_any_position_writes_the_reconciliation_only(tmp_path, filing, counts):
    w = workdir(tmp_path, [{"cik": 1, **filing}])
    none = dict(filings=0, ok=0, out_of_scope=0, no_positions=0, parse_errors=0, lines=0)
    assert build(w) == BuildResult(**{**none, **counts})
    R = pd.read_csv(w.out / "recon_history.csv")
    assert len(R) == counts["filings"] and set(R) == set(RECON_COLUMNS)
    assert list(panel(w)) == ["cik", "name"] and len(panel(w)) == 0
    assert not (w.out / "positions").exists() and not (w.out / "facts_long").exists()


def test_a_log_without_a_fetched_filing_is_a_usage_error_and_nothing_is_deleted(synthetic_workdir):
    w = synthetic_workdir
    build(w)
    kept = ["recon_history.csv", "recon_gap_panel.csv", "positions/positions_2026.parquet",
            "facts_long/facts_long_2026.parquet"]
    before = {name: (w.out / name).read_bytes() for name in kept}
    log = pd.read_csv(w.out / "fetch_log_history.csv", dtype=str)
    log.assign(status="submissions error: down", instance=None).to_csv(w.out / "fetch_log_history.csv", index=False)
    with pytest.raises(UsageError, match="^fetch_log_history.csv has no fetched filing; run fetch again$"):
        build(w)
    assert {name: (w.out / name).read_bytes() for name in kept} == before


# what must be there first

def test_build_before_denominators_says_which_step_to_run(tmp_path):
    w = Workdir.at(tmp_path)
    needed = [("raw/", "fetch"), ("fetch_log_history.csv", "fetch"), ("denominators_history.csv", "denominators"),
              ("universe.csv", "universe")]
    for name, step in needed:
        with pytest.raises(UsageError, match=f"^{name} is not there; run {step} first$"):
            build(w)
        if name == "raw/":
            w.raw.mkdir()
            w.out.mkdir()
        else:
            (w.out / name).touch()
