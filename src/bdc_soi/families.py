"""BDC -> manager family, from registrant names.

data/families.csv maps keywords to families: patterns are searched in the lower-cased name in the order of the
file, and the first match wins. The BDCs of a family share a valuation process. An unmapped BDC is its own family.
"""
from __future__ import annotations

import csv
import re
from importlib.resources import files


def load_families() -> list[tuple[str, str]]:
    """(family, pattern) in the order in which they are tried."""
    with (files("bdc_soi") / "data" / "families.csv").open(encoding="utf-8") as fh:
        return [(r["family"], r["pattern"]) for r in csv.DictReader(fh)]


# An oddity of the table, kept: names with "gs " that no earlier pattern matches get the family "Goldman", which is
# separate from "Goldman Sachs".
FAMILIES = load_families()


def family(name: str) -> str:
    n = str(name).lower()
    for fam, pattern in FAMILIES:
        if re.search(pattern, n):
            return fam
    return str(name)
