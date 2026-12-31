"""Candidate portfolio totals for every filing, and a validated denominator.

For each instance in out/fetch_log_history.csv, at the filing's period-end instant:

  fv_total        undimensioned InvestmentOwnedAtFairValue; if several distinct values, the one
                  matching fv_aff_sum/fv_disc, else the most precise (see pick_fv_total)
  fv_aff_sum      unaffiliated + (controlled + non-controlled, else the affiliated aggregate) on
                  InvestmentIssuerAffiliationAxis; custom members repeating a us-gaap one count once;
                  unrecognised members are left out and counted in aff_ignored; None without an
                  unaffiliated or a whole-portfolio member
  fv_disc         undimensioned InvestmentsFairValueDisclosure
  assets_fv_disc  undimensioned AssetsFairValueDisclosure (may include cash equivalents, derivatives)
  fv_disc_net     undimensioned InvestmentsFairValueDisclosureNet
  fv_recurring    InvestmentsFairValueDisclosure on the recurring-measurement member alone
  fv_type_total   InvestmentOwnedAtFairValue on a type / asset-class / holdings axis whose member is
                  the whole portfolio ("InvestmentsMember" etc.)
  lti             undimensioned LongTermInvestments / Investments
  loans_amortised_cost  undimensioned LoansHeldForInvestmentCarryingValue (cost-basis filers)
  cost_total      undimensioned InvestmentOwnedAtCost
  assets          undimensioned Assets
  net_assets      undimensioned AssetsNet, else StockholdersEquity
  n_pos_facts     facts whose only dimension is InvestmentIdentifierAxis (for filing selection)
  fv_total_all    every distinct undimensioned FV value at the instant, "|"-joined
  aff_values      affiliation-axis members and values used in fv_aff_sum

Chosen denominator (`denom`, with `denom_src`): the first present of fv_total, fv_aff_sum,
fv_disc, fv_disc_net, fv_recurring, fv_type_total, lti. `denom_flags` lists every check that fails:

  no_candidate        nothing to use (shells and pre-launch vehicles land here legitimately)
  amortised_cost_filer  no FV total, but loans carried at amortised cost
  candidates_disagree another present candidate differs from denom by more than 1%
  multi_fv_total      more than one materially distinct undimensioned FV value at the instant
  gt_assets           denom > 1.02 x total assets
  lt_half_assets      denom < 0.5 x total assets (fine for some filers; worth a look)
  fv_cost_ratio       denom / cost outside [0.5, 1.5]

Writes out/denominators_raw.csv (the candidates, enough to derive again without parsing) and
out/denominators_history.csv (one row per filing, all filings incl. amendments).
"""
from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor
from itertools import repeat
from pathlib import Path

import pandas as pd
from lxml import etree

from bdc_soi.fetch import ok_filings
from bdc_soi.parse import D, X, open_any
from bdc_soi.workdir import Workdir, counted, read_table

UNDIM = {"InvestmentOwnedAtFairValue": "fv_total", "InvestmentsFairValueDisclosure": "fv_disc",
         "AssetsFairValueDisclosure": "assets_fv_disc", "LongTermInvestments": "lti", "Investments": "lti",
         "InvestmentOwnedAtCost": "cost_total", "Assets": "assets", "AssetsNet": "net_assets_an",
         "StockholdersEquity": "net_assets_se", "InvestmentsFairValueDisclosureNet": "fv_disc_net",
         "LoansHeldForInvestmentCarryingValue": "loans_amortised_cost"}
# single-dimension facts that carry the whole-portfolio total for some filers
TOTAL_MEMBERS = {"InvestmentsMember", "TotalInvestmentsMember", "InvestmentHoldingsMember", "InvestmentHoldingMember"}
TOTAL_AXES = ("InvestmentTypeAxis", "FairValueByAssetClassAxis", "FinancialInstrumentAxis", "InvestmentHoldingsAxis")
AFF = "InvestmentIssuerAffiliationAxis"
CANDS = ["fv_total", "fv_aff_sum", "fv_disc", "fv_disc_net", "fv_recurring", "fv_type_total", "lti"]
LOG_COLUMNS = ["cik", "name", "period", "form", "acc", "filed", "instance"]
# The order of the candidate columns is written out so that it is the same in every run: collecting the names in a
# set would let it change with Python's string hashing.
READ_COLUMNS = ["n_pos_facts", "n_fv_total", "fv_total_all", "aff_values",
                "fv_total", "fv_disc", "assets_fv_disc", "lti", "cost_total", "assets", "fv_disc_net",
                "loans_amortised_cost", "fv_recurring", "fv_type_total", "net_assets"]


def aff_class(member: str) -> str:
    """Classify an affiliation-axis member.

    unaff / ctrl / nonctrl / agg (affiliated, both kinds) / total (whole portfolio) / ignore (not an
    affiliation class: cash, unfunded commitments, central funds, instrument types misplaced on the axis).
    """
    m = "".join(ch for ch in member.lower() if ch.isalpha())
    if "cash" in m or "unfunded" in m:
        return "ignore"
    if m in ("investmentsmember", "totalinvestmentsmember", "investmentholdingsmember", "investmentholdingmember"):
        return "total"
    if "unaffiliat" in m or "nonaffiliat" in m:
        return "unaff"
    if any(k in m for k in ("controlandaffil", "affiliateandcontrol", "affiliatedandcontrol",
                            "controlledandnoncontrolled", "controlandnoncontrol", "affiliatedissuerandcontrolled")):
        return "agg"
    if "noncontrol" in m or "notmajorityowned" in m:
        return "nonctrl"
    if "control" in m:
        return "ctrl"
    if "affiliat" in m:
        return "agg"
    return "ignore"


def aff_sum(aff_values: str | None) -> tuple[float | None, int]:
    """Portfolio total implied by the affiliation axis, and the number of members ignored.

    The total is a 'total' member if tagged, else unaff + (ctrl + nonctrl, else agg). Duplicate members within a
    class (a custom member repeating the us-gaap one) count once (max within class).
    """
    if not isinstance(aff_values, str) or not aff_values:
        return (None, 0)
    cls, ign = {}, 0
    for kv in aff_values.split("|"):
        k, v = kv.rsplit("=", 1)
        c = aff_class(k)
        if c == "ignore":
            ign += 1
            continue
        cls[c] = max(cls.get(c, 0.0), float(v))
    if "total" in cls:
        return (cls["total"], ign)
    if "unaff" not in cls:
        return (None, ign)
    if "ctrl" in cls or "nonctrl" in cls:
        affd = cls.get("ctrl", 0.0) + cls.get("nonctrl", 0.0)
    else:
        affd = cls.get("agg", 0.0)
    return (cls["unaff"] + affd, ign)


def _trailing_zeros(v: float) -> int:
    return len(str(int(v))) - len(str(int(v)).rstrip("0"))


def pick_fv_total(fv_total_all: str | None, anchors: Iterable[float | None]) -> float | None:
    """Among distinct undimensioned FV values: the one matching an anchor (aff sum, hierarchy total)
    within 0.5%; else the most precise (fewest trailing zeros), ties to the larger.

    Round narrative figures ("approximately $3.1 billion") tagged with the same concept lose on precision.
    """
    if not isinstance(fv_total_all, str) or not fv_total_all:
        return None
    vals = [float(x) for x in fv_total_all.split("|")]
    for a in anchors:
        if a and pd.notna(a):
            m = [v for v in vals if abs(v / a - 1) <= 0.005]
            if m:
                return max(m)
    return sorted(vals, key=lambda v: (_trailing_zeros(v), -v))[0]


def error_text(e: Exception, path: str | Path, name: str) -> str:
    """The first 120 characters of the error, naming the file by name and never by its full path.

    For a file that is not there the text is not the reference scripts': theirs was the bare path in the
    reconciliation table, and the errno message for the .gz name in the denominators table. Every reader of the
    text looks only at whether there is one.
    """
    text = f"{type(e).__name__}: {name}" if isinstance(e, FileNotFoundError) else str(e).replace(str(path), name)
    return text[:120]


def one(path: str | Path, period: str, name: str | None = None) -> dict:
    """The candidates of one instance at the period, or only `parse_error` if it cannot be read.

    name is what an error calls the file; by default, the file's own name.
    """
    try:
        with open_any(path) as fh:
            root = etree.parse(fh, etree.XMLParser(huge_tree=True)).getroot()
    except Exception as e:
        return dict(parse_error=error_text(e, path, name or Path(path).name))
    # Balance-sheet totals are instants, so unlike parse.parse a duration that ends at the period does not count.
    ctx = {}
    for c in root.findall(X + "context"):
        if c.findtext(".//" + X + "instant") != period:
            continue
        ctx[c.get("id")] = tuple((m.get("dimension").split(":")[-1], "".join(m.itertext()).strip().split(":")[-1])
                                 for m in c.iter(D + "explicitMember", D + "typedMember"))
    vals = {k: set() for k in (*UNDIM.values(), "fv_recurring", "fv_type_total")}
    aff = {}
    npos = 0
    for e in root:
        cr = e.get("contextRef")
        if cr not in ctx:
            continue
        ln = etree.QName(e).localname
        dims = ctx[cr]
        if len(dims) == 1 and dims[0][0] == "InvestmentIdentifierAxis":
            npos += 1
            continue
        try:
            v = float(e.text)
        except (TypeError, ValueError):
            continue
        if not dims and ln in UNDIM:
            vals[UNDIM[ln]].add(v)
        elif (len(dims) == 1 and ln == "InvestmentsFairValueDisclosure"
              and dims[0] == ("FairValueByMeasurementFrequencyAxis", "FairValueMeasurementsRecurringMember")):
            vals["fv_recurring"].add(v)
        elif (len(dims) == 1 and ln == "InvestmentOwnedAtFairValue" and dims[0][1] in TOTAL_MEMBERS
              and dims[0][0] in TOTAL_AXES):
            vals["fv_type_total"].add(v)
        elif ln == "InvestmentOwnedAtFairValue" and len(dims) == 1 and dims[0][0] == AFF:
            aff[dims[0][1]] = v
    out = {k: max(s) if s else None for k, s in vals.items()}
    net_assets, equity = out.pop("net_assets_an"), out.pop("net_assets_se")
    out.update(n_pos_facts=npos, n_fv_total=len(vals["fv_total"]),
               fv_total_all="|".join(str(int(v)) for v in sorted(vals["fv_total"])),
               aff_values="|".join(f"{k}={int(v)}" for k, v in sorted(aff.items())),
               net_assets=net_assets if net_assets is not None else equity)
    return {k: out[k] for k in READ_COLUMNS}


def derive(R: pd.DataFrame) -> pd.DataFrame:
    """Add fv_aff_sum, aff_ignored and n_fv_total_material to R, and settle fv_total among several values."""
    a = R.aff_values.apply(aff_sum)
    R["fv_aff_sum"] = [x[0] for x in a]
    R["aff_ignored"] = [x[1] for x in a]
    R["fv_total"] = [pick_fv_total(a, [b, c])
                     for a, b, c in zip(R.fv_total_all, R.fv_aff_sum, R.fv_disc, strict=True)]
    vals = R.fv_total_all.fillna("").apply(lambda s: [float(x) for x in s.split("|")] if s else [])
    # distinct totals that differ materially (>0.5%) from the chosen one: rounding (millions vs thousands) is not a flag
    R["n_fv_total_material"] = [sum(abs(v / t - 1) > 0.005 for v in vs) if t else 0
                                for vs, t in zip(vals, R.fv_total, strict=True)]
    return R


def choose(r: pd.Series) -> pd.Series:
    """The first-stage denominator of one filing: denom, denom_src and denom_flags."""
    present = [(k, r[k]) for k in CANDS if pd.notna(r.get(k)) and r[k] > 0]
    flags = []
    if not present:
        cost_basis = pd.notna(r.get("loans_amortised_cost")) and r["loans_amortised_cost"] > 0
        f = "amortised_cost_filer" if cost_basis else "no_candidate"
        return pd.Series(dict(denom=None, denom_src=None, denom_flags=f))
    src, d = present[0]
    if any(abs(v / d - 1) > 0.01 for _, v in present[1:]):
        flags.append("candidates_disagree")
    if r.get("n_fv_total_material", 0) > 0:
        flags.append("multi_fv_total")
    a = r.get("assets")
    if pd.notna(a) and a > 0:
        if d > 1.02 * a:
            flags.append("gt_assets")
        if d < 0.5 * a:
            flags.append("lt_half_assets")
    c = r.get("cost_total")
    if pd.notna(c) and c > 0 and not 0.5 <= d / c <= 1.5:
        flags.append("fv_cost_ratio")
    return pd.Series(dict(denom=d, denom_src=src, denom_flags="|".join(flags)))


def final_denominator(r: Mapping, clean_sum: float | None = None) -> tuple[float | None, str | None, str]:
    """Second-stage choice, applied per filing once position sums exist.

    1. Plausibility: if the default is below half of total assets and another candidate lies in
       [0.5, 1.02] x assets, take that candidate (partial figures tagged undimensioned: SLR, SCP,
       Oxford Square, Investcorp).
    2. Position adjudication: if candidates disagree by >1% and the cleaned position sum is within 2%
       of an alternative but not of the current choice, take the alternative. This only chooses among
       totals the filer tagged; it never manufactures one.
    Returns (denom, src, note) with note in {"", "plausibility_switch", "position_adjudicated"}.
    """
    d, src = r.get("denom"), r.get("denom_src")
    if d is None or pd.isna(d):
        return (None, None, "")
    present = {k: r[k] for k in CANDS if pd.notna(r.get(k)) and r[k] > 0}
    note = ""
    a = r.get("assets")
    if pd.notna(a) and a > 0 and d < 0.5 * a:
        ok = [(k, v) for k, v in present.items() if 0.5 * a <= v <= 1.02 * a]
        if ok:
            src, d = ok[0]
            note = "plausibility_switch"
    if clean_sum is not None and pd.notna(clean_sum) and clean_sum > 0:
        if abs(clean_sum / d - 1) > 0.02:
            alts = [(k, v) for k, v in present.items() if abs(clean_sum / v - 1) <= 0.02 and abs(v / d - 1) > 0.01]
            if alts:
                src, d = min(alts, key=lambda kv: abs(clean_sum / kv[1] - 1))
                note = "position_adjudicated"
    return (d, src, note)


def _read_filing(root: Path, instance: str, period: str) -> dict:
    return {"instance": instance, **one(root / instance, period, name=instance)}


def _read_all(workdir: Workdir, workers: int, progress: Callable[[str], None] | None) -> pd.DataFrame:
    """The candidates of every filing of the fetch log that has an instance, one row each."""
    log = ok_filings(workdir).reset_index(drop=True)
    filings = (repeat(workdir.root), log.instance, log.period)
    if workers == 1:
        res = list(counted(map(_read_filing, *filings), len(log), "filings read", progress))
    else:
        with ProcessPoolExecutor(workers) as ex:
            res = list(counted(ex.map(_read_filing, *filings, chunksize=8), len(log), "filings read", progress))
    # named columns, so that the table has them all even if no file could be read
    errors = ["parse_error"] if any("parse_error" in r for r in res) else []
    R = pd.DataFrame(res, columns=["instance", *READ_COLUMNS, *errors])
    return log[LOG_COLUMNS].merge(R, on="instance", how="left")


def run(workdir: Workdir, workers: int | None = None, derive_only: bool = False,
        progress: Callable[[str], None] | None = None) -> pd.DataFrame:
    """Read the candidates of every filing, choose a denominator for each, write both tables and return the second.

    With derive_only, start from out/denominators_raw.csv instead of parsing the instances again.
    progress, if given, is called with each progress line.
    """
    raw = workdir.out / "denominators_raw.csv"
    if derive_only:
        workdir.require(raw.name)
        R = read_table(raw, dtype={"acc": str, "fv_total_all": str, "aff_values": str})
    else:
        workdir.require("raw", "fetch_log_history.csv")
        R = _read_all(workdir, workers or os.cpu_count() or 1, progress)
        R.to_csv(raw, index=False)
    R = derive(R)
    # on an empty table, apply would return the table's own columns
    chosen = R.apply(choose, axis=1) if len(R) else pd.DataFrame(columns=["denom", "denom_src", "denom_flags"])
    R = pd.concat([R, chosen], axis=1)
    R.to_csv(workdir.out / "denominators_history.csv", index=False)
    return R
