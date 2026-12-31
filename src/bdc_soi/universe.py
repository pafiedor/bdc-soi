"""The BDC universe and each BDC's in-scope window.

Sources
  1. SEC Business Development Company Report lists 2022-2026. Incomplete: they omit e.g. Sixth Street
     Specialty Lending, Trinity Capital, Varagon, and most 2025-26 launches.
  2. Every N-54A filer on EDGAR full-text search (2001-), admitted if it elected in 2010 or later and
     filed no N-54C before the window start. (Pre-2010 electors outside the lists that still file
     10-Qs are operating companies that once were BDCs.)

Scope
  scope_end = the last quarter-end before the BDC's N-54C (withdrawal of election), if any.
  Periods after scope_end are not BDC filings (NewtekOne became a bank holding company on
  6 Jan 2023; Terra Income Fund 6 merged into a REIT structure in 2022).
  data/scope_overrides.csv holds the cases where no N-54C is on EDGAR but the change of status is
  documented.
"""
from __future__ import annotations

import csv
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path

import pandas as pd
import requests

from bdc_soi.workdir import UsageError

WINDOW_START = "2022-06-30"
REGISTER_BASE = "https://www.sec.gov/files/investment/data/other/business-development-company-report/"
REGISTER_FILES = {
    2022: "business_development_company_2022.csv",
    2023: "business_development_company_2023.csv",
    2024: "business-development-company-2024.csv",
    2025: "business-development-company-2025.csv",
    2026: "business-development-company-2026.csv",
}
COLUMNS = ["cik", "name", "include", "source", "n54a_date", "last_register", "n54c_dates", "scope_end", "scope_note"]


def load_overrides() -> dict[int, tuple[str, str]]:
    """cik -> (scope_end, reason). Only for status changes EDGAR's N-54C record does not capture."""
    with (files("bdc_soi") / "data" / "scope_overrides.csv").open(encoding="utf-8") as fh:
        return {int(r["cik"]): (r["scope_end"], r["reason"]) for r in csv.DictReader(fh)}


def registers(client, out: Path) -> pd.DataFrame:
    """The SEC lists, one row per CIK (CIK, name, year) with the last list year. Lists on disk are not fetched again."""
    (out / "registers").mkdir(parents=True, exist_ok=True)
    rows = []
    for year, filename in REGISTER_FILES.items():
        path = out / "registers" / filename
        if not path.exists():
            path.write_bytes(client.get(REGISTER_BASE + filename).content)
        d = pd.read_csv(path, encoding="latin-1", dtype=str)
        d.columns = [c.replace("ï»¿", "").strip() for c in d.columns]  # a UTF-8 byte-order mark read as Latin-1
        d = d.rename(columns={c: "CIK" for c in d.columns if c.upper() == "CIK"})
        name = [c for c in d.columns if "name" in c.lower()][0]
        d["year"] = year
        rows.append(d[["CIK", name, "year"]].rename(columns={name: "name"}))
    reg = pd.concat(rows)
    reg["CIK"] = reg.CIK.str.strip().astype(int)
    reg = reg.sort_values("year").drop_duplicates("CIK", keep="last")
    reg.to_csv(out / "bdc_universe_2022_2026.csv", index=False)
    return reg


def n54a_filers(client, last_year: int | None = None) -> pd.DataFrame:
    """Every N-54A filer on EDGAR full-text search from 2001 to last_year (default: this year)."""
    if last_year is None:
        last_year = pd.Timestamp.today().year
    ciks = {}
    for year in range(2001, last_year + 1):
        start = 0
        while True:
            found = client.get("https://efts.sec.gov/LATEST/search-index", params={
                "forms": "N-54A", "dateRange": "custom",
                "startdt": f"{year}-01-01", "enddt": f"{year}-12-31", "from": start}).json()["hits"]
            hits = found["hits"]
            for h in hits:
                date = h["_source"]["file_date"]
                for cik, name in zip(h["_source"]["ciks"], h["_source"]["display_names"], strict=False):
                    cik = int(cik)
                    if cik not in ciks or date < ciks[cik][1]:  # earliest election
                        ciks[cik] = (name, date)
            start += len(hits)
            if not hits or start >= found["total"]["value"]:
                break
    return pd.DataFrame([(c, n, d) for c, (n, d) in ciks.items()], columns=["cik", "name", "n54a_date"])


def decide(in_register: bool, n54a_date: str | None, n54c_dates: list[str], has_periodic: bool,
           window_start: str) -> tuple[bool, str]:
    """Whether a candidate is in the universe, and why."""
    withdrawn_before = bool(n54c_dates) and max(n54c_dates) < window_start
    if in_register:
        return True, "register"
    if n54a_date and n54a_date >= "2010" and not withdrawn_before and has_periodic:
        return True, "n54a"
    if withdrawn_before:
        return False, "n54c_before_window"
    if n54a_date and n54a_date < "2010":
        return False, "pre2010_elector_not_in_register"
    return False, "no_periodic_filings"


def quarter_end_before(date: str) -> str:
    """The last day of the quarter before the one the date falls in."""
    return str((pd.Timestamp(date).to_period("Q") - 1).end_time.date())


def scope_end(n54c_dates: list[str], window_start: str, override: tuple[str, str] | None) -> tuple[str | None, str]:
    """The last period in scope and a note saying why; (None, "") when scope does not end."""
    if override is not None:
        return override
    if n54c_dates and max(n54c_dates) >= window_start:
        return quarter_end_before(max(n54c_dates)), f"N-54C filed {max(n54c_dates)}"
    return None, ""


def build_universe(reg: pd.DataFrame, n54a: pd.DataFrame, submissions: Callable[[int], dict],
                   overrides: dict[int, tuple[str, str]], window_start: str = WINDOW_START) -> pd.DataFrame:
    """One row per candidate, included or not, from registers(), n54a_filers() and the submissions API.

    A registrant the API does not know (404) is a row left out; any other failed request is raised.
    """
    last_register = reg.groupby("CIK")["year"].max().to_dict()
    elected = n54a.groupby("cik")["n54a_date"].min().to_dict()
    rows = []
    for cik in sorted(set(last_register) | set(elected)):
        try:
            doc = submissions(cik)
            recent = doc["filings"]["recent"]
        except UsageError:  # how the command was run, not this registrant
            raise
        except Exception as e:  # a few CIKs on the lists 404 on the submissions API
            if isinstance(e, requests.RequestException) and getattr(e.response, "status_code", None) != 404:
                raise  # no answer about this registrant: leaving it out would drop a BDC from the panel
            rows.append(dict(cik=cik, name=None, include=False, source=f"submissions_error: {str(e)[:40]}"))
            continue
        filings = list(zip(recent["form"], recent["filingDate"], recent["reportDate"], strict=True))
        n54c_dates = sorted(filed for form, filed, _ in filings if form == "N-54C")
        has_periodic = any(form in ("10-Q", "10-K") and (period or "") >= window_start for form, _, period in filings)
        include, source = decide(cik in last_register, elected.get(cik), n54c_dates, has_periodic, window_start)
        end, note = scope_end(n54c_dates, window_start, overrides.get(cik))
        rows.append(dict(cik=cik, name=doc["name"], include=include, source=source, n54a_date=elected.get(cik),
                         last_register=last_register.get(cik), n54c_dates="|".join(n54c_dates),
                         scope_end=end, scope_note=note))
    return pd.DataFrame(rows, columns=COLUMNS)
