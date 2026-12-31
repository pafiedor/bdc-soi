"""The manifest: which filings the tables were built from, so that the inputs can be fetched again."""
from __future__ import annotations

import pandas as pd

from bdc_soi.fetch import on_disk
from bdc_soi.workdir import Workdir

COLUMNS = ["cik", "name", "form", "accession", "filed", "period", "status"]


def filings(fetch_log: pd.DataFrame) -> pd.DataFrame:
    """The rows of the fetch log that name a filing, whatever their status. No column holds a path: the status of
    a failed request is the text of its error, in which fetch names files from the workdir.

    accession is the 18-digit number without dashes, as text: read it as text, or its leading zeros are lost.
    """
    named = fetch_log[fetch_log.acc.notna()]
    return named.rename(columns={"acc": "accession"})[COLUMNS].reset_index(drop=True)


def missing(manifest: pd.DataFrame, workdir: Workdir) -> pd.DataFrame:
    """The filings with status ok whose instance is not in the workdir."""
    ok = manifest[manifest.status == "ok"]
    there = [on_disk(workdir.raw / period, f"{cik}_{accession}_") is not None
             for cik, accession, period in zip(ok.cik, ok.accession, ok.period, strict=True)]
    return ok[[not t for t in there]]
