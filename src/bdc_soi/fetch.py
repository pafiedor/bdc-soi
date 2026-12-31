"""Fetch every 10-Q/10-K inline XBRL instance with a period end on or after the start, for each BDC in the universe.

Resumable: an instance already in raw/ is not requested again, and the log covers every filing of the run,
fetched now or before.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd

from bdc_soi.universe import WINDOW_START
from bdc_soi.workdir import UsageError, Workdir

FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A", "10-KT", "10-QT"}
LOG_COLUMNS = ["cik", "name", "last_register", "form", "acc", "filed", "period", "prim", "status", "instance"]
LOG_EVERY = 25          # companies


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
        if path.name.startswith(prefix) and not path.name.endswith(".part") and path.stat().st_size > 100:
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
        part = folder / (name + ".part")
        part.write_bytes(body)  # the final name appears only once the file is whole
        os.replace(part, folder / name)
    return dict(status="ok", instance=f"raw/{filing['period']}/{name}")


def _fetch_company(client, company: dict, workdir: Workdir, start: str) -> list[dict]:
    """The log rows of one company. A failed request becomes a status; a UsageError stops the run."""
    cik = company["cik"]
    try:
        found = filings(client, cik, start)
    except UsageError:
        raise
    except Exception as e:
        return [company | dict(status=f"submissions error: {e}"[:200])]
    if not found:
        return [company | dict(status="no 10-Q/10-K in window")]
    rows = []
    for filing in found:
        try:
            result = _fetch_instance(client, cik, filing, workdir)
        except UsageError:
            raise
        except Exception as e:
            result = dict(status=f"error: {e}"[:200])
        rows.append(company | filing | result)
    return rows


def fetch_history(client, universe: pd.DataFrame, workdir: Workdir, start: str = WINDOW_START,
                  only: set[int] | None = None, progress: Callable[[str], None] | None = None) -> pd.DataFrame:
    """Fetch the instances of the included companies (those in only, if given) and return the log.

    universe is out/universe.csv as pandas reads it. The log replaces out/fetch_log_history.csv, but a
    run with only keeps the rows that an existing log has for companies it has not fetched. progress, if given, is
    called with each progress line.
    """
    companies = universe[universe.include]
    if only is not None:
        companies = companies[companies.cik.isin(only)]
    workdir.raw.mkdir(parents=True, exist_ok=True)
    workdir.out.mkdir(parents=True, exist_ok=True)
    path = workdir.out / "fetch_log_history.csv"
    earlier = []
    if only is not None and path.exists():
        earlier = pd.read_csv(path, dtype={"acc": str}).to_dict("records")
    rows = []

    def write_log() -> pd.DataFrame:
        fetched = {r["cik"] for r in rows}
        kept = [r for r in earlier if r["cik"] not in fetched]
        merged = sorted(kept + rows, key=lambda r: r["cik"]) if kept else rows   # the universe is in this order too
        log = pd.DataFrame(merged, columns=LOG_COLUMNS)
        log.to_csv(path, index=False)
        return log

    t0 = time.time()
    last_registers = companies.last_register.fillna(0).astype(int)
    for n, (cik, name, last) in enumerate(zip(companies.cik, companies.name, last_registers, strict=True), 1):
        company = dict(cik=int(cik), name=name, last_register=int(last) or None)
        rows += _fetch_company(client, company, workdir, start)
        if n % LOG_EVERY == 0:
            write_log()
            if progress:
                progress(f"{n}/{len(companies)} registrants, {len(rows)} rows, {time.time() - t0:.0f}s")
    log = write_log()
    if progress:
        progress(pd.DataFrame(rows, columns=LOG_COLUMNS).status.value_counts().to_string(header=False))
    return log
