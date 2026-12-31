"""Listed or non-traded, over time, for every BDC of the universe.

Steps, in order, and what each writes
  cover_tags          out/cover_tags_raw.csv, out/cover_tags_wide.csv: the dei tags of each instance's cover page
  cover               out/listing_cover.csv: listing evidence per filing, from those tags
  fetch_submissions   subm/<cik>.json: EDGAR submissions, with the paged older filings under "_older"
  forms               out/listing_forms.csv: the listing-relevant forms (8-A12B, 25/25-NSE, SC TO-I, 424B*, D, ...)
                      out/listing_meta.csv: current name, tickers, exchanges and former names
  status              out/listing_entities.csv: one row per BDC: listing dates, NAV-tender programme, offering type,
                      evidence, confidence
                      out/listing_status.csv: one row per filing: status at period end + cover-tag cross-check
                      out/listing_flag.csv: the status, one row per (cik, period)

Status at period end (mutually exclusive)
  listed           common stock on NYSE/Nasdaq (8-A12B date <= period end < common delisting date)
  nontraded_nav    not listed; subscribes/redeems at NAV: recurring issuer tender offers (SC TO-I) at NAV
  nontraded_other  not listed; no recurring tender programme (drawdown / private / wind-down vehicles)
  otc              delisted from exchange, trades OTC (Firsthand after Oct 2023)
"""
from __future__ import annotations

import csv
import gzip
import html
import json
import os
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path

import numpy as np
import pandas as pd
from lxml import etree

from bdc_soi.fetch import ok_filings, read_log
from bdc_soi.workdir import UsageError, Workdir, counted, read_table

TAGS = ["EntityPublicFloat", "NoTradingSymbolFlag", "Security12bTitle", "Security12gTitle", "SecurityExchangeName",
        "TradingSymbol"]
RAW_COLUMNS = ["instance", "tag", "ctx", "value"]
KEEP = ("8-A12B", "8-A12G", "25-NSE", "25", "25/A", "SC TO-I", "SC TO-I/A", "SC TO-C", "424B3", "424B2", "424B5",
        "424B1", "424B4", "424B7", "D", "D/A", "N-2", "N-2/A", "POS 8C", "N-54C", "N-54A", "15-12B", "15-12G",
        "15F-12B", "S-4", "N-14", "N-14 8C", "8-K", "497", "SC TO-T")
FORM_COLUMNS = ["cik", "form", "filed", "acc", "items", "doc"]
META_COLUMNS = ["cik", "name_now", "tickers", "exchanges", "former"]
# Terra Income Fund 6: its NYSE line is its notes (TFSA), not common stock. The title filter in cover() already
# leaves it out.
NOTES_ONLY = 1577134


def load_dates(kind: str) -> dict[int, tuple[str, str]]:
    """cik -> (date, source) from data/listing_dates.csv, for one kind.

    list: only BDCs that listed inside the panel, dated by the 8-A12B that registered the common stock and
    cross-checked against the cover tags (column check of listing_status.csv). Exchange first-trading dates are not
    independently verified.
    delist: common-stock exchange delistings inside the panel (not merger exits, which end filing).
    """
    with (files("bdc_soi") / "data" / "listing_dates.csv").open(encoding="utf-8") as fh:
        return {int(r["cik"]): (r["date"], r["source"]) for r in csv.DictReader(fh) if r["kind"] == kind}


def load_nav_overrides() -> dict[int, tuple[bool, str]]:
    """cik -> (whether it has a NAV-tender programme, reason), each hand-reviewed (EDGAR filing index and fund
    name/structure): young evergreen vehicles whose tenders have started but are few so far, and funds with tenders
    but no standing programme. status() reads the words LOW and moderate in the reasons as the confidence."""
    with (files("bdc_soi") / "data" / "nav_overrides.csv").open(encoding="utf-8") as fh:
        return {int(r["cik"]): (r["nav_programme"] == "True", r["reason"]) for r in csv.DictReader(fh)}


# ---- cover pages

def _parse_cover(root: Path, instance: str) -> list[tuple]:
    """(instance, tag, context, text) for each cover-page tag, in any context."""
    op = gzip.open if instance.endswith(".gz") else open
    rows = []
    with op(root / instance, "rb") as fh:
        for _, e in etree.iterparse(fh, events=("end",), huge_tree=True):
            q = etree.QName(e)
            if q.localname in TAGS and "dei" in (q.namespace or ""):
                rows.append((instance, q.localname, e.get("contextRef"), (e.text or "").strip()))
            e.clear()
    return rows


def cover_tags(workdir: Workdir, all_instances: bool = False,
               progress: Callable[[str], None] | None = None) -> pd.DataFrame:
    """Read the cover-page tags of the fetched instances; returns the wide table, one row per instance and context.

    Incremental: instances already in cover_tags_raw.csv are skipped, unless all_instances. An instance may have
    been gzipped since the fetch log was written, so <name>.xml and <name>.xml.gz are the same instance.
    An instance that is not well-formed is skipped, where the reference script stopped: none of its tags is kept,
    so its filing reads as one without cover tags, and a later run tries it again.
    progress, if given, is called with each progress line and with one line per instance skipped.
    """
    workdir.require("raw", "fetch_log_history.csv")
    log = ok_filings(workdir)
    raw_csv = workdir.out / "cover_tags_raw.csv"
    if raw_csv.exists() and not all_instances:
        old = read_table(raw_csv)
    else:
        old = pd.DataFrame(columns=RAW_COLUMNS)
    done = set(old.instance)
    rows = []
    todo = [i for i in sorted(set(log.instance))
            if not (i in done or i + ".gz" in done or i.replace(".gz", "") in done)]
    for i in counted(todo, len(todo), "cover pages read", progress):
        for name in (i, i + ".gz"):
            if (workdir.root / name).exists():
                try:
                    rows += _parse_cover(workdir.root, name)
                except Exception as e:
                    if progress:
                        progress(f"{name} is skipped, it is not well-formed: {type(e).__name__}")
                break
    raw = pd.concat([old, pd.DataFrame(rows, columns=RAW_COLUMNS)], ignore_index=True)
    raw.to_csv(raw_csv, index=False)

    wide = raw.pivot_table(index=["instance", "ctx"], columns="tag", values="value", aggfunc="first").reset_index()
    meta = log.drop_duplicates("instance").set_index("instance")[["cik", "period"]]
    for c in ("cik", "period"):
        wide[c] = wide.instance.map(lambda i, m=meta[c]: m.get(i, m.get(i.replace(".gz", ""), None)))
    for t in TAGS:
        if t not in wide:
            wide[t] = None
    wide = wide[["instance", "cik", "period", "ctx"] + TAGS]
    wide.to_csv(workdir.out / "cover_tags_wide.csv", index=False)
    return wide


def cover(workdir: Workdir) -> pd.DataFrame:
    """Listing evidence per filing of the fetch log: whether its cover page has common stock on an exchange."""
    workdir.require("cover_tags_wide.csv", "fetch_log_history.csv")
    w = read_table(workdir.out / "cover_tags_wide.csv")
    w["title"] = w.Security12bTitle.fillna("").map(html.unescape).str.replace("\xa0", " ")
    w["ex"] = w.SecurityExchangeName.fillna("")
    isnote = w.title.str.contains(r"note|%|debenture|bond|preferred|due 20", case=False)
    listed = w.ex.isin(["NASDAQ", "NYSE", "CHX"])
    w["common_listed"] = listed & ~isnote
    w["note_listed"] = listed & isnote
    w["instance"] = w.instance.str.replace(r"\.gz$", "", regex=True)

    def of_common(s: pd.Series) -> pd.Series:
        return s[w.loc[s.index, "common_listed"]]

    g = w.groupby("instance").agg(
        common_listed=("common_listed", "any"), note_listed=("note_listed", "any"),
        ticker=("TradingSymbol", lambda s: ";".join(sorted(set(of_common(s).dropna())))),
        exch=("ex", lambda s: ";".join(sorted(set(of_common(s))))),
        g12=("Security12gTitle", lambda s: s.notna().any()),
        notick=("NoTradingSymbolFlag", lambda s: s.notna().any())).reset_index()
    # acc is read as a number here, so listing_cover.csv and listing_status.csv hold it without its leading zeros
    # (and with ".0" if any row of the log has no filing): kept as is
    f = read_log(workdir, acc_as_text=False)
    f = f[f.instance.notna()].copy()
    f["instance"] = f.instance.str.replace(r"\.gz$", "", regex=True)
    m = f.merge(g, on="instance", how="left")
    # NoTradingSymbolFlag overrides a stale exchange tag (Firsthand 10-Ks); missing where there are no tags
    m.loc[m.notick.eq(True), "common_listed"] = False
    m["cover"] = m.common_listed.map({True: "listed", False: "not_listed"}).fillna("no_dei_tags")
    m = m[["cik", "name", "form", "filed", "period", "acc", "cover", "ticker", "exch", "note_listed", "g12", "notick"]]
    m.to_csv(workdir.out / "listing_cover.csv", index=False)
    return m


# ---- submissions

def missing_submissions(workdir: Workdir) -> list[int]:
    """The included companies of the universe that have no file in subm/."""
    workdir.require("universe.csv")
    u = read_table(workdir.out / "universe.csv")
    return [int(cik) for cik in u[u.include].cik if not (workdir.subm / f"{cik}.json").exists()]


def fetch_submissions(client, workdir: Workdir) -> None:
    """Fetch the submissions of the included BDCs, with their older pages.

    Files on disk are never fetched again, however old: delete subm/, or a company's file, before updating a panel,
    or the forms and tender offers counted are those of the first run.
    """
    todo = missing_submissions(workdir)
    workdir.subm.mkdir(parents=True, exist_ok=True)
    for cik in todo:
        path = workdir.subm / f"{cik}.json"
        d = client.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()
        d["_older"] = [client.get("https://data.sec.gov/submissions/" + f["name"]).json()
                       for f in d.get("filings", {}).get("files", [])]
        part = workdir.subm / (path.name + ".part")
        with part.open("w", encoding="utf-8") as fh:
            json.dump(d, fh)
        os.replace(part, path)  # the final name appears only once the file is whole


def forms(workdir: Workdir) -> None:
    """Flatten the submissions: the listing-relevant forms, and what EDGAR says of each registrant now."""
    workdir.require("subm")
    rows, meta = [], []
    for path in sorted(workdir.subm.glob("*.json"), key=lambda p: int(p.stem)):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            raise UsageError(f"subm/{path.name} cannot be read; delete it and run listing again") from None
        cik = int(path.stem)
        meta.append(dict(cik=cik, name_now=d.get("name"), tickers=";".join(d.get("tickers", [])),
                         exchanges=";".join(x or "" for x in d.get("exchanges", [])),
                         former=";".join(f["name"] for f in d.get("formerNames", []))))
        for b in [d["filings"]["recent"]] + d["_older"]:
            blank = [""] * len(b["form"])
            items, docs = b.get("items", blank), b.get("primaryDocDescription", blank)
            for i, form in enumerate(b["form"]):
                if form in KEEP or form.startswith("424B") or form.startswith("SC TO"):
                    rows.append(dict(cik=cik, form=form, filed=b["filingDate"][i], acc=b["accessionNumber"][i],
                                     items=items[i], doc=docs[i]))
    pd.DataFrame(rows, columns=FORM_COLUMNS).to_csv(workdir.out / "listing_forms.csv", index=False)
    pd.DataFrame(meta, columns=META_COLUMNS).to_csv(workdir.out / "listing_meta.csv", index=False)


# ---- status

def _entities(u: pd.DataFrame, cov: pd.DataFrame, fo: pd.DataFrame, panel_end: pd.Timestamp) -> pd.DataFrame:
    """One row per BDC, indexed by cik: listing dates, NAV-tender programme and offering type."""
    # Every BDC whose common stock is tagged as exchange-listed on any cover page.
    listed_any = set(cov.loc[cov.cover == "listed", "cik"]) - {NOTES_ONLY}
    list_date = load_dates("list")
    ent = u.set_index("cik").copy()
    ent["ever_listed"] = ent.index.isin(listed_any)
    ent["list_date"] = pd.NaT
    ent["list_src"] = ""
    for c in listed_any:
        date, source = list_date.get(c, ("1900-01-01", "listed before panel start"))
        ent.loc[c, "list_date"] = pd.Timestamp(date)
        ent.loc[c, "list_src"] = source
    ent["delist_date"] = pd.NaT
    ent["delist_src"] = ""
    # A delisted BDC that is not in the universe gets a row of its own here, without a name: kept as is. The full
    # universe has them all.
    for c, (date, source) in load_dates("delist").items():
        ent.loc[c, "delist_date"] = pd.Timestamp(date)
        ent.loc[c, "delist_src"] = source

    # NAV tender programme
    to = fo[(fo.form == "SC TO-I") & (fo.filed >= "2021-01-01")].copy()
    to["filed"] = pd.to_datetime(to.filed)
    ent = ent.join(to.groupby("cik").filed.agg(n_tender="size", first_tender="min", last_tender="max"))
    ent["n_tender"] = ent.n_tender.fillna(0).astype(int)
    n424 = fo[fo.form.str.startswith("424B") & (fo.filed >= "2021")].groupby("cik").size()
    n_d = fo[fo.form.isin(["D", "D/A"]) & (fo.filed >= "2021")].groupby("cik").size()
    ent["n_424b"] = n424.reindex(ent.index).fillna(0).astype(int)
    ent["n_formD"] = n_d.reindex(ent.index).fillna(0).astype(int)
    ent = ent.join(cov.groupby("cik").agg(p_first=("period", "min"), p_last=("period", "max"),
                                          n_filings=("period", "size")))
    # Rule: a NAV-tender programme = >=3 SC TO-I since 2021 (quarterly programmes reach this within a year).
    ent["nav_programme"] = ent.n_tender >= 3
    ent["nav_basis"] = np.where(ent.nav_programme, "rule: >=3 SC TO-I", "")
    for c, (programme, why) in load_nav_overrides().items():
        if c in ent.index:
            ent.loc[c, "nav_programme"] = programme
            ent.loc[c, "nav_basis"] = "override: " + why
    # Programme end: funds that stopped tendering >9 months before panel end (wind-down / pre-merger)
    ent["nav_end"] = pd.NaT
    stopped = ent.nav_programme & ent.last_tender.notna() & (ent.last_tender < panel_end - pd.DateOffset(months=9))
    ent.loc[stopped, "nav_end"] = ent.loc[stopped, "last_tender"] + pd.DateOffset(months=6)
    ent["offering"] = np.select([ent.n_424b >= 3, ent.n_formD >= 1], ["public", "private_regD"], "unclear")
    return ent


def _filing_status(cov: pd.DataFrame, ent: pd.DataFrame) -> pd.DataFrame:
    """The status of each filing at its period end, and whether its cover page agrees."""
    st = cov.copy()
    st["pe"] = pd.to_datetime(st.period)
    e = ent.reindex(st.cik)
    e.index = st.index
    is_listed = e.list_date.notna() & (st.pe >= e.list_date) & (e.delist_date.isna() | (st.pe < e.delist_date))
    is_otc = e.delist_date.notna() & (st.pe >= e.delist_date)
    is_nav = e.nav_programme.eq(True) & (e.nav_end.isna() | (st.pe < e.nav_end))  # missing: not in the universe
    st["status"] = np.select([is_listed, is_otc, is_nav], ["listed", "otc", "nontraded_nav"], "nontraded_other")

    # Cross-check against the cover tag. The cover reflects status at the FILING date, so a listing between period
    # end and filing date is expected to disagree -> 'expected_lag'.
    filed = pd.to_datetime(st.filed)
    chg = e.list_date.where(e.list_date > "1900-01-02")
    lag = chg.notna() & (st.pe < chg) & (filed >= chg)
    dchg = e.delist_date
    lag |= dchg.notna() & (st.pe < dchg) & (filed >= dchg)
    st["check"] = np.select(
        [st.cover == "no_dei_tags",
         (st.cover == "listed") & (st.status == "listed"),
         (st.cover == "not_listed") & (st.status != "listed"),
         lag],
        ["no_cover_tags", "agree", "agree", "expected_lag"], "CONFLICT")
    return st[["cik", "name", "period", "form", "filed", "acc", "status", "cover", "ticker", "exch", "check"]]


def _confidence(ent: pd.DataFrame) -> pd.Series:
    conf = pd.Series("high", index=ent.index)
    conf[ent.nav_basis.str.contains("LOW")] = "low"
    conf[ent.nav_basis.str.contains("moderate")] = "moderate"
    conf[ent.index.isin(load_dates("delist"))] = "moderate"
    conf[ent.n_filings.isna()] = "n/a (no XBRL filings in panel)"
    return conf


def status(workdir: Workdir, panel_end: str | None = None) -> pd.DataFrame:
    """Status per filing (returned), per BDC and per (cik, period), from the cover table and the forms.

    panel_end decides which NAV-tender programmes have stopped; None is the latest period end in the cover table.
    """
    workdir.require("universe.csv", "listing_cover.csv", "listing_forms.csv")
    cov = read_table(workdir.out / "listing_cover.csv", dtype={"acc": str})
    fo = read_table(workdir.out / "listing_forms.csv")
    u = read_table(workdir.out / "universe.csv")
    u = u[u.include][["cik", "name", "source"]]

    ent = _entities(u, cov, fo, pd.Timestamp(cov.period.max() if panel_end is None else panel_end))
    st = _filing_status(cov, ent)
    st.to_csv(workdir.out / "listing_status.csv", index=False)

    ent["confidence"] = _confidence(ent)
    conflicts = st[st.check == "CONFLICT"].groupby("cik").size()
    ent["n_cover_conflicts"] = conflicts.reindex(ent.index).fillna(0).astype(int)
    ent.reset_index().to_csv(workdir.out / "listing_entities.csv", index=False, date_format="%Y-%m-%d")

    flag = st.drop_duplicates(["cik", "period"])[["cik", "name", "period", "status"]]
    flag.to_csv(workdir.out / "listing_flag.csv", index=False)
    return st
