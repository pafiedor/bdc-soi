"""The manifest: the filings behind the tables, without local paths, and which of them are on disk."""
import pandas as pd

from bdc_soi.manifest import filings, missing
from bdc_soi.workdir import Workdir

COLUMNS = ["cik", "name", "form", "accession", "filed", "period", "status"]
ACC = "000000000726000001"


def log(*rows):
    names = ["cik", "name", "last_register", "form", "acc", "filed", "period", "prim", "status", "instance"]
    return pd.DataFrame(rows, columns=names)


LOG = log((7, "Seven", 2026.0, "10-Q", ACC, "2026-08-01", "2026-06-30", "a.htm", "ok", "raw/2026-06-30/x_htm.xml"),
          (7, "Seven", 2026.0, "10-K", "000000000726000002", "2026-03-01", "2025-12-31", "b.htm",
           "no inline XBRL instance", None),
          (8, "Eight", None, None, None, None, None, None, "no 10-Q/10-K in window", None))


def test_the_rows_that_name_a_filing_and_no_path():
    m = filings(LOG)
    assert list(m) == COLUMNS
    assert m.values.tolist() == [
        [7, "Seven", "10-Q", ACC, "2026-08-01", "2026-06-30", "ok"],
        [7, "Seven", "10-K", "000000000726000002", "2026-03-01", "2025-12-31", "no inline XBRL instance"]]
    assert not m.astype(str).apply(lambda c: c.str.contains("raw/|_htm", regex=True)).any(axis=None)


def test_missing_lists_the_ok_filings_that_are_not_on_disk(tmp_path):
    w = Workdir.at(tmp_path)
    assert missing(filings(LOG), w).accession.tolist() == [ACC]        # no raw/ at all
    folder = w.raw / "2026-06-30"
    folder.mkdir(parents=True)
    (folder / f"7_{ACC}_x_htm.xml.part").write_bytes(b"x" * 500)       # left by an interrupted fetch
    assert missing(filings(LOG), w).accession.tolist() == [ACC]
    (folder / f"7_{ACC}_x_htm.xml.gz").write_bytes(b"x" * 500)
    assert missing(filings(LOG), w).empty
