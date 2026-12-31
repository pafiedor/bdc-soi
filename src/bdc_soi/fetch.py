"""Fetch every 10-Q/10-K inline XBRL instance with a period end on or after the start, for each BDC in the universe.

Resumable: an instance already in raw/ is not requested again, and the log covers every filing of the run,
fetched now or before. The log is that of the last run that finished: a run in progress writes beside it, and
takes its place only at the end.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pandas as pd

from bdc_soi.universe import WINDOW_START
from bdc_soi.workdir import UsageError, Workdir, read_table

FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A", "10-KT", "10-QT"}
LOG_COLUMNS = ["cik", "name", "last_register", "form", "acc", "filed", "period", "prim", "status", "instance"]
LOG_EVERY = 25          # companies
LOG_NAME = "fetch_log_history.csv"
SUBMISSIONS_ERROR = "submissions error"
MIN_BYTES = 100         # a file of this size or less is not an instance


class Fetched(NamedTuple):
    """What a run of fetch_history leaves: the log, and the companies whose submissions could not be read and whose
    rows of the earlier log it keeps."""
    log: pd.DataFrame
    kept: list[int]


def read_log(workdir: Workdir, acc_as_text: bool = True) -> pd.DataFrame:
    """Every row of the fetch log. The instance is text even if no row has one, and so is the accession number,
    which would lose its leading zeros as a number."""
    text = {"acc": str, "instance": str} if acc_as_text else {"instance": str}
    return read_table(workdir.out / LOG_NAME, dtype=text)


def ok_filings(workdir: Workdir) -> pd.DataFrame:
    """The rows of the fetch log with an instance. A log without one is a UsageError: the steps that read the
    instances have nothing to read, and must not replace their earlier output with empty tables."""
    log = read_log(workdir)
    log = log[log.status == "ok"]
    if log.empty:
        raise UsageError(f"{LOG_NAME} has no fetched filing; run fetch again")
    return log


def filings(client, cik: int, start: str) -> list[dict]:
    """The company's periodic filings with a period end on or after start, from the submissions API."""
    doc = client.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()
    blocks = [doc["filings"]["recent"]]
    for page in doc["filings"].get("files", []):
        if page.get("filingTo", "9999") >= start:  # older pages only if they reach into our window
            blocks.append(client.get("https://data.sec.gov/submissions/" + page["name"]).json())
    out = []
    for b in blocks:
        for i, form in enumerate(b["form"]):
            if form in FORMS and (b["reportDate"][i] or "") >= start:
                out.append(dict(form=form, acc=b["accessionNumber"][i].replace("-", ""), filed=b["filingDate"][i],
                                period=b["reportDate"][i], prim=b["primaryDocument"][i]))
    return out


def on_disk(folder: Path, prefix: str) -> str | None:
    """The name of the instance in folder that starts with prefix, if there is one."""
    for path in sorted(folder.iterdir()) if folder.is_dir() else ():
        # An interrupted run can leave <instance>.part, which has the prefix but may be cut short: never an instance.
        if path.name.startswith(prefix) and not path.name.endswith(".part") and path.stat().st_size > MIN_BYTES:
            return path.name
    return None


def _fetch_instance(client, cik: int, filing: dict, workdir: Workdir) -> dict:
    """The status of one filing and, if it has an instance, its path relative to the workdir."""
    folder = workdir.raw / filing["period"]
    folder.mkdir(parents=True, exist_ok=True)
    prefix = f"{cik}_{filing['acc']}_"
    name = on_disk(folder, prefix)
    if name is None:
        base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{filing['acc']}/"
        items = client.get(base + "index.json").json()["directory"]["item"]
        found = [x["name"] for x in items if x["name"].endswith("_htm.xml")]
        if not found:
            return dict(status="no inline XBRL instance")
        name = prefix + found[0]
        body = client.get(base + found[0]).content
        # The reference script saved whatever came and logged it ok. on_disk() does not take so small a file for
        # an instance, so the log would name a file that every later step and every rerun treats as absent.
        if len(body) <= MIN_BYTES:
            return dict(status="error: empty instance")
        part = folder / (name + ".part")
        part.write_bytes(body)  # the final name appears only once the file is whole
        os.replace(part, folder / name)
    return dict(status="ok", instance=f"raw/{filing['period']}/{name}")


def _fetch_company(client, company: dict, workdir: Workdir, start: str) -> list[dict]:
    """The log rows of one company. A failed request becomes a status; a UsageError stops the run.

    The text of an error names files from the workdir, never by their full path: the status goes into the manifest.
    """
    cik = company["cik"]
    try:
        found = filings(client, cik, start)
    except UsageError:
        raise
    except Exception as e:
        return [company | dict(status=f"{SUBMISSIONS_ERROR}: {workdir.relative(str(e))}"[:200])]
    if not found:
        return [company | dict(status="no 10-Q/10-K in window")]
    rows = []
    for filing in found:
        try:
            result = _fetch_instance(client, cik, filing, workdir)
        except UsageError:
            raise
        except Exception as e:
            result = dict(status=f"error: {workdir.relative(str(e))}"[:200])
        rows.append(company | filing | result)
    return rows


def _earlier(workdir: Workdir) -> dict[int, list[dict]]:
    """The rows of the log of the last run that finished, by company; empty without one."""
    if not (workdir.out / LOG_NAME).exists():
        return {}
    by_cik = {}
    for row in read_log(workdir).to_dict("records"):
        by_cik.setdefault(int(row["cik"]), []).append(row)
    return by_cik


def fetch_history(client, universe: pd.DataFrame, workdir: Workdir, start: str = WINDOW_START,
                  only: set[int] | None = None, progress: Callable[[str], None] | None = None) -> Fetched:
    """Fetch the instances of the included companies (those in only, if given) and return the log.

    universe is out/universe.csv as pandas reads it. The log replaces out/fetch_log_history.csv when the run has
    finished, and not before: an interrupted run leaves the earlier log as it was, and its own rows so far in
    out/fetch_log_history.csv.part. Two kinds of rows come from the earlier log: with only, those of the companies
    the run has not fetched; and those of a company whose submissions could not be read now, which still name
    instances on disk. progress, if given, is called with each progress line.
    """
    companies = universe[universe.include]
    if only is not None:
        companies = companies[companies.cik.isin(only)]
    workdir.raw.mkdir(parents=True, exist_ok=True)
    workdir.out.mkdir(parents=True, exist_ok=True)
    path = workdir.out / LOG_NAME
    interim = workdir.out / (LOG_NAME + ".part")
    earlier = _earlier(workdir)
    rows, kept = [], []

    def write_log() -> pd.DataFrame:
        fetched_now = {r["cik"] for r in rows}
        others = [] if only is None else [r for cik, rs in earlier.items() if cik not in fetched_now for r in rs]
        # the universe is in this order too
        merged = sorted(others + rows, key=lambda r: r["cik"]) if others else rows
        log = pd.DataFrame(merged, columns=LOG_COLUMNS)
        log.to_csv(interim, index=False)
        return log

    t0 = time.time()
    last_registers = companies.last_register.fillna(0).astype(int)
    for n, (cik, name, last) in enumerate(zip(companies.cik, companies.name, last_registers, strict=True), 1):
        company = dict(cik=int(cik), name=name, last_register=int(last) or None)
        got = _fetch_company(client, company, workdir, start)
        before = earlier.get(company["cik"], [])
        unread = got[0]["status"].startswith(SUBMISSIONS_ERROR)
        if unread and before and not str(before[0]["status"]).startswith(SUBMISSIONS_ERROR):
            got = before
            kept.append(company["cik"])
        rows += got
        if n % LOG_EVERY == 0:
            write_log()
            if progress:
                progress(f"{n}/{len(companies)} registrants, {len(rows)} rows, {time.time() - t0:.0f}s")
    log = write_log()
    os.replace(interim, path)
    if progress:
        progress(pd.DataFrame(rows, columns=LOG_COLUMNS).status.value_counts().to_string(header=False))
    return Fetched(log, kept)
