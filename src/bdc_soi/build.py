"""Read the positions of every filing, clean them, and reconcile them with the filing's own total.

Writes to out/:
  positions/positions_<year>.parquet    one row per position line x (cik, period), core concepts wide,
                                        `ord` (document order), and the verdict in `drop` ("" = kept;
                                        else the rule that removed it: clean.py's cash / JV look-through /
                                        issuer subtotal / duplicate line, then a rule of subtotals.py)
  facts_long/facts_long_<year>.parquet  every fact on the identifier axis, all concepts, long format
  recon_history.csv                     per (cik, period): denom (validated), fv_total (as chosen among the
                                        undimensioned totals), assets, naive and clean sums,
                                        gap_pct = (clean_sum / denom - 1) * 100
  recon_gap_panel.csv                   gap_pct pivoted cik x period: the cleaning worklist

Periods after a BDC's scope_end (withdrawal of the BDC election) get the status "out_of_scope". One filing is
read per (cik, period): see parse.choose_filing. The denominator is the total chosen by the denominators step,
adjusted per filing by denominators.final_denominator.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

from bdc_soi.clean import dedupe
from bdc_soi.denominators import error_text, final_denominator
from bdc_soi.fetch import ok_filings
from bdc_soi.parse import CORE, FV, choose_filing, parse
from bdc_soi.subtotals import apply_rules, norm_id
from bdc_soi.workdir import Workdir, counted, read_table

RECON_COLUMNS = ["cik", "name", "period", "form", "acc", "filed", "fv_total", "assets", "net_assets", "denom_flags",
                 "naive_sum", "clean_sum", "lines", "denom", "denom_src", "denom_note", "status", "gap_pct"]
NO_POSITIONS = ("no SoI facts on identifier axis", "no FV on identifier axis")


@dataclass(frozen=True)
class BuildResult:
    """Counts of the rows of recon_history.csv, one per company and period, by status, and of the lines.

    filings is the sum of the four counts by status; lines counts the kept position lines that have a fair value,
    and removed counts the other lines of positions/ by their verdict, with or without a fair value.
    """
    filings: int
    ok: int
    out_of_scope: int
    no_positions: int
    parse_errors: int
    lines: int
    removed: dict[str, int] = field(default_factory=dict)


def _parse_all(workdir: Workdir, log: pd.DataFrame, progress: Callable[[str], None] | None) -> dict:
    """(cik, period) -> accession -> (position facts or None, the log's row), in the log's order.

    A filing that cannot be read has None, and the error as its status.
    """
    parsed = {}
    for r in counted(log.itertuples(), len(log), "instances parsed", progress):
        path = workdir.root / r.instance
        try:
            pos = parse(path, r.period)[0]
        except Exception as e:
            pos = None
            r = r._replace(status=f"parse error: {error_text(e, path, r.instance)}"[:120])
        parsed.setdefault((r.cik, r.period), {})[r.acc] = (pos, r)
    return parsed


def _facts(pos: list[tuple[str, str, str]]) -> pd.DataFrame:
    d = pd.DataFrame(pos, columns=["inv_id", "concept", "val"])
    d["v"] = pd.to_numeric(d.val.str.replace(",", ""), errors="coerce")
    return d


def _lines(d: pd.DataFrame, cik: int, period: str, denom: float | None) -> pd.DataFrame | None:
    """One row per identifier with the core concepts wide and the verdict in `drop`; None without a fair value."""
    w = d[d.concept.isin(CORE)].pivot_table(index="inv_id", columns="concept", values="v",
                                            aggfunc="first").reset_index()
    if FV not in w:
        return None
    order = {k: i for i, k in enumerate(d.inv_id.drop_duplicates())}   # document order
    w.insert(0, "bdc", str(cik))
    w = dedupe(w)
    w.insert(1, "period", period)
    w["ord"] = w.inv_id.map(order)
    w["nid"] = w.inv_id.map(norm_id)
    return apply_rules(w, denom=denom, cik=cik)


def _write_by_year(workdir: Workdir, name: str, frames: list[pd.DataFrame]) -> None:
    """One file per period year, which keeps each of them small; none at all if there are no frames.

    Files of an earlier build for a year that this one does not have are removed.
    """
    folder = workdir.out / name
    written = set()
    if frames:
        df = pd.concat(frames)
        folder.mkdir(exist_ok=True)
        for year, g in df.groupby(df.period.str[:4]):
            path = folder / f"{name}_{year}.parquet"
            g.to_parquet(path, compression="zstd", compression_level=9)
            written.add(path)
    for path in set(folder.glob(f"{name}_*.parquet")) - written:
        path.unlink()


def build(workdir: Workdir, progress: Callable[[str], None] | None = None) -> BuildResult:
    """Write the positions, the facts and both reconciliation tables, and return the counts.

    progress, if given, is called with each progress line.
    """
    workdir.require("raw", "fetch_log_history.csv", "denominators_history.csv", "universe.csv")
    log = ok_filings(workdir)  # stops here if the log has none, before anything of an earlier build is replaced
    den = read_table(workdir.out / "denominators_history.csv",
                     dtype={"acc": str, "fv_total_all": str, "aff_values": str})
    den = den.drop_duplicates("acc").set_index("acc")
    scope_end = read_table(workdir.out / "universe.csv").set_index("cik").scope_end.dropna().to_dict()

    wide, longs, rec = [], [], []
    removed = Counter()
    parsed = _parse_all(workdir, log, progress)
    for (cik, per), filings in counted(parsed.items(), len(parsed), "company-periods cleaned", progress):
        acc = choose_filing({a: (len(pos) if pos else -1, a in den.index and pd.notna(den.at[a, "denom"]), r.filed)
                             for a, (pos, r) in filings.items()})
        pos, r = filings[acc]
        dr = den.loc[acc].to_dict() if acc in den.index else {}
        base = dict(cik=cik, name=r.name, period=per, form=r.form, acc=acc, filed=r.filed,
                    fv_total=dr.get("fv_total"), assets=dr.get("assets"), net_assets=dr.get("net_assets"),
                    denom_flags=dr.get("denom_flags"))
        clean = None
        status = "ok"
        if cik in scope_end and per > scope_end[cik]:
            status = "out_of_scope"
        elif pos is None:
            status = r.status
        elif not pos:
            status = NO_POSITIONS[0]
        else:
            d = _facts(pos)
            longs.append(d.assign(cik=cik, period=per)[["cik", "period", "inv_id", "concept", "val"]])
            w = _lines(d, cik, per, dr.get("denom"))
            if w is None:
                status = NO_POSITIONS[1]
            else:
                kept = w[w["drop"] == ""]
                removed.update(w.loc[w["drop"] != "", "drop"])
                clean = kept[FV].sum()
                base.update(naive_sum=w[FV].sum(), clean_sum=clean, lines=int(kept[FV].notna().sum()))
                wide.append(w.rename(columns={"bdc": "cik"}))
        dn, src, note = final_denominator(dr, clean) if dr else (None, None, "")
        base.update(denom=dn, denom_src=src, denom_note=note, status=status,
                    gap_pct=(clean / dn - 1) * 100 if (clean is not None and dn) else None)
        rec.append(base)

    # the columns come in the order in which the rows first have them, which depends on the first filings;
    # those that no row has are added at the end, so that the table always has them all
    R = pd.DataFrame(rec)
    R = R.reindex(columns=[*R.columns, *(c for c in RECON_COLUMNS if c not in R)])
    R = R.sort_values(["period", "denom"], ascending=[True, False])
    R.to_csv(workdir.out / "recon_history.csv", index=False)
    _write_by_year(workdir, "positions", wide)
    _write_by_year(workdir, "facts_long", longs)
    ok = R[R.status == "ok"]
    panel = ok.pivot_table(index=["cik", "name"], columns="period", values="gap_pct").round(2)
    panel.to_csv(workdir.out / "recon_gap_panel.csv")
    statuses = [r["status"] for r in rec]
    return BuildResult(filings=len(rec), ok=statuses.count("ok"), out_of_scope=statuses.count("out_of_scope"),
                       no_positions=sum(s in NO_POSITIONS for s in statuses),
                       parse_errors=sum(s.startswith("parse error") for s in statuses),
                       lines=sum(r.get("lines", 0) for r in rec), removed=dict(removed.most_common()))
