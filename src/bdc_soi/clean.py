"""The first pass over one filing's lines: split the identifiers, mark cash, look-through and plain repeats."""
from __future__ import annotations

import re

import pandas as pd

AFF = {"non-controlled/non-affiliated", "controlled affiliates", "non-affiliated issuer", "non-controlled affiliates",
       "affiliated issuer", "controlled affiliate", "non-controlled/affiliated"}


def split(inv_id: str) -> tuple[str, str]:
    """Issuer and instrument of a "|"-separated identifier, without footnote markers and affiliation labels."""
    parts = [p.strip() for p in inv_id.split("|")]
    issuer = re.sub(r"(\((?:[a-z]{1,2}|\d{1,2})\))+\s*$", "", parts[0]).strip()
    issuer = re.sub(r"\s+\d+$", "", issuer).strip()
    rest = [p for p in parts[1:] if p.lower() not in AFF]
    return issuer, " | ".join(rest)


def dedupe(w: pd.DataFrame) -> pd.DataFrame:
    """Add `issuer`, `instrument` and the verdict `drop` ('' = kept) to lines with `bdc`, `inv_id` and fair value.

    At most one line per issuer gets a verdict from the loop, which stops at the first it finds. If an
    issuer has just two lines, with values within $1m of each other, the first is an "issuer subtotal" of the second.
    """
    w = w.copy()
    w[["issuer", "instrument"]] = w.inv_id.apply(lambda s: pd.Series(split(s)))
    fv = "InvestmentOwnedAtFairValue"
    w["drop"] = ""
    w.loc[w.inv_id.str.contains(r"cash and cash equivalents|money market", case=False), "drop"] = "cash"
    w.loc[w.inv_id.str.contains(r"\|\s*\w+ JV LP\s*$", regex=True), "drop"] = "JV look-through"
    for _, g in w[w["drop"] == ""].groupby(["bdc", "issuer"]):
        if len(g) < 2:
            continue
        for ix, r in g.iterrows():
            others = g.drop(ix)
            if pd.notna(r[fv]) and abs(others[fv].sum() - r[fv]) <= max(1e6, 0.005 * abs(r[fv])):
                w.loc[ix, "drop"] = "issuer subtotal"
                break
            same = others[(others[fv] - r[fv]).abs() < 1]
            if len(same) and (r["instrument"] == "" or "affiliat" in r["inv_id"].lower().split("|")[-1]
                              and "non-affiliated issuer" not in r["inv_id"].lower()):
                w.loc[ix, "drop"] = "duplicate line"
                break
    return w
