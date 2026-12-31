"""Read the schedule-of-investments facts of one XBRL instance, and choose the filing to read for a period.

Instances may be .xml or .xml.gz.
"""
from __future__ import annotations

import gzip
import os
from pathlib import Path
from typing import IO

from lxml import etree

X = "{http://www.xbrl.org/2003/instance}"
D = "{http://xbrl.org/2006/xbrldi}"
FV = "InvestmentOwnedAtFairValue"
CORE = ["InvestmentOwnedAtFairValue", "InvestmentOwnedAtCost", "InvestmentOwnedBalancePrincipalAmount",
        "InvestmentOwnedBalanceShares", "InvestmentOwnedPercentOfNetAssets",
        "InvestmentBasisSpreadVariableRate", "InvestmentInterestRate", "InvestmentInterestRatePaidInKind",
        "InvestmentInterestRateFloor", "InvestmentCompanyFinancialCommitmentToInvesteeFutureAmount"]


def open_any(path: str | Path) -> IO[bytes]:
    """Open an instance for reading: the path itself, gzipped if it ends in .gz, else the .gz beside it."""
    path = str(path)
    if os.path.exists(path):
        return gzip.open(path) if path.endswith(".gz") else open(path, "rb")
    if os.path.exists(path + ".gz"):
        return gzip.open(path + ".gz")
    raise FileNotFoundError(path)


def parse(path: str | Path, period: str) -> tuple[list[tuple[str, str, str]], float | None]:
    """The position facts and the portfolio total at the period.

    Only contexts whose instant or end date is the period count. A position fact, (identifier, concept, value)
    in document order, is one whose only dimension is the investment identifier. The total is the largest
    undimensioned fair value, or None if there is none.
    """
    with open_any(path) as fh:
        root = etree.parse(fh, etree.XMLParser(huge_tree=True)).getroot()
    ctx = {}
    for c in root.findall(X + "context"):
        d = c.findtext(".//" + X + "instant") or c.findtext(".//" + X + "endDate")
        if d != period:
            continue
        ctx[c.get("id")] = {m.get("dimension"): "".join(m.itertext()).strip()
                            for m in c.iter(D + "explicitMember", D + "typedMember")}
    pos, tot = [], []
    for e in root:
        cr = e.get("contextRef")
        if cr not in ctx:
            continue
        dims = ctx[cr]
        ln = etree.QName(e).localname
        if "us-gaap:InvestmentIdentifierAxis" in dims:
            if len(dims) == 1:
                pos.append((dims["us-gaap:InvestmentIdentifierAxis"], ln, (e.text or "").strip()))
        elif ln == FV and not dims:
            try:
                tot.append(float(e.text))
            except (TypeError, ValueError):
                pass
    return pos, (max(tot) if tot else None)


def choose_filing(candidates: dict[str, tuple[int, bool, str]]) -> str:
    """The accession to read among the filings of one company and period.

    candidates maps accession to (number of position facts, or -1 if there are none or the file did not parse;
    has a portfolio total; filed date). Most position facts wins, then having a total, then the latest filed;
    on an exact tie, the first in the mapping's order.

    10-K/As are often Part III only: without the total in the rule, a Part III 10-K/A beats the 10-K whenever
    neither has position facts.
    """
    return max(candidates, key=candidates.get)
