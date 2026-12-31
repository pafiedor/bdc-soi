"""Fetching instances: what is requested, what is on disk, and the log. The client is fake."""
import os

import pandas as pd
import pytest

from bdc_soi.fetch import fetch_history, filings
from bdc_soi.workdir import UsageError, Workdir

START = "2022-06-30"
COLUMNS = ["cik", "name", "last_register", "form", "acc", "filed", "period", "prim", "status", "instance"]
BODY = b"<xbrl>" + b"x" * 200 + b"</xbrl>"
ACC = "0000000007-23-000001"
FLAT = ACC.replace("-", "")
FOLDER = f"https://www.sec.gov/Archives/edgar/data/7/{FLAT}/"
INSTANCE = f"raw/2023-03-31/7_{FLAT}_a_htm.xml"


class Response:
    def __init__(self, data=None, content=None):
        self._data = data
        self.content = content

    def json(self):
        return self._data


class FakeClient:
    """Answers from a dict of url -> Response or exception, and records what was asked for."""

    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def get(self, url):
        self.asked.append(url)
        page = self.pages[url]
        if isinstance(page, BaseException):
            raise page
        return page


def block(*rows):
    keys = ["form", "accessionNumber", "filingDate", "reportDate", "primaryDocument"]
    return {k: [r[i] for r in rows] for i, k in enumerate(keys)}


def submissions_url(cik):
    return f"https://data.sec.gov/submissions/CIK{cik:010d}.json"


def submissions(*rows, files=()):
    return Response({"filings": {"recent": block(*rows), "files": list(files)}})


def index(*names):
    return Response({"directory": {"item": [{"name": n} for n in names]}})


def one_filing():
    """Company 7 with one 10-Q that has an inline XBRL instance."""
    return {
        submissions_url(7): submissions(("10-Q", ACC, "2023-05-10", "2023-03-31", "a.htm")),
        FOLDER + "index.json": index("a.htm", "a_htm.xml", "a.xsd"),
        FOLDER + "a_htm.xml": Response(content=BODY),
    }


def universe(*rows):
    return pd.DataFrame(rows or [(7, "Seven", True, 2024.0)], columns=["cik", "name", "include", "last_register"])


def read_log(workdir):
    return pd.read_csv(workdir.out / "fetch_log_history.csv", dtype={"acc": str})


@pytest.fixture
def workdir(tmp_path):
    return Workdir.at(tmp_path)


# ---- the filings of one company

def test_filings_keeps_periodic_forms_that_reach_the_window():
    client = FakeClient({submissions_url(7): submissions(
        ("10-Q", "0000000007-22-000002", "2022-08-10", "2022-06-30", "in.htm"),
        ("10-Q", "0000000007-22-000001", "2022-05-10", "2022-03-31", "before.htm"),
        ("8-K", "0000000007-22-000003", "2022-09-10", "2022-09-09", "other.htm"),
        ("10-K/A", "0000000007-23-000001", "2023-03-10", "2022-12-31", "amended.htm"),
        ("10-K", "0000000007-23-000002", "2023-03-11", None, "undated.htm"))})
    assert filings(client, 7, START) == [
        dict(form="10-Q", acc="000000000722000002", filed="2022-08-10", period="2022-06-30", prim="in.htm"),
        dict(form="10-K/A", acc="000000000723000001", filed="2023-03-10", period="2022-12-31", prim="amended.htm"),
    ]


def test_filings_reads_only_the_older_pages_that_reach_the_window():
    base = "https://data.sec.gov/submissions/"
    client = FakeClient({
        submissions_url(7): submissions(files=[{"name": "reaches.json", "filingTo": "2022-06-30"},
                                               {"name": "undated.json"},
                                               {"name": "older.json", "filingTo": "2022-06-29"}]),
        base + "reaches.json": Response(block(("10-Q", "7-22-1", "2022-08-10", "2022-06-30", "a.htm"))),
        base + "undated.json": Response(block(("10-K", "7-23-1", "2023-03-10", "2022-12-31", "b.htm")))})
    assert [f["acc"] for f in filings(client, 7, START)] == ["7221", "7231"]
    assert client.asked == [submissions_url(7), base + "reaches.json", base + "undated.json"]


# ---- one filing

def test_an_instance_is_saved_and_logged(workdir):
    log = fetch_history(FakeClient(one_filing()), universe(), workdir)
    assert (workdir.root / INSTANCE).read_bytes() == BODY
    assert list(log.columns) == COLUMNS
    assert log.iloc[0].to_dict() == dict(cik=7, name="Seven", last_register=2024, form="10-Q", acc=FLAT,
                                         filed="2023-05-10", period="2023-03-31", prim="a.htm", status="ok",
                                         instance=INSTANCE)
    pd.testing.assert_frame_equal(read_log(workdir), log)


@pytest.mark.parametrize("name", [f"7_{FLAT}_a_htm.xml", f"7_{FLAT}_a_htm.xml.gz"])
def test_an_instance_on_disk_is_not_requested_again(workdir, name):
    path = workdir.raw / "2023-03-31" / name
    path.parent.mkdir(parents=True)
    path.write_bytes(BODY)
    client = FakeClient(one_filing())
    log = fetch_history(client, universe(), workdir)
    assert client.asked == [submissions_url(7)]
    assert log[["status", "instance"]].values.tolist() == [["ok", f"raw/2023-03-31/{name}"]]


@pytest.mark.parametrize("name, size", [
    (f"7_{FLAT}_a_htm.xml", 100),            # too small to be an instance
    (f"7_{FLAT}_a_htm.xml.part", 5000),      # left by an interrupted run
    (f"17_{FLAT}_a_htm.xml", 5000),          # another company's
])
def test_a_file_that_is_not_the_instance_does_not_stop_the_request(workdir, name, size):
    path = workdir.raw / "2023-03-31" / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * size)
    log = fetch_history(FakeClient(one_filing()), universe(), workdir)
    assert log[["status", "instance"]].values.tolist() == [["ok", INSTANCE]]
    assert (workdir.root / INSTANCE).read_bytes() == BODY


def test_a_filing_without_inline_xbrl(workdir):
    client = FakeClient(one_filing() | {FOLDER + "index.json": index("a.htm", "a.xml")})
    log = fetch_history(client, universe(), workdir)
    assert log.status.tolist() == ["no inline XBRL instance"]
    assert log.instance.isna().all()
    assert list(log.columns) == COLUMNS


@pytest.mark.parametrize("page", ["index.json", "a_htm.xml"])
def test_a_failed_request_leaves_no_file_and_an_error_status(workdir, page):
    client = FakeClient(one_filing() | {FOLDER + page: OSError("y" * 300)})
    log = fetch_history(client, universe(), workdir)
    assert log.status.tolist() == ["error: " + "y" * 193]
    assert log.instance.isna().all()
    assert [p for p in workdir.raw.rglob("*") if p.is_file()] == []


def test_a_run_interrupted_while_saving_is_completed_by_a_rerun(workdir, monkeypatch):
    def interrupted(src, dst):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(os, "replace", interrupted)
        with pytest.raises(KeyboardInterrupt):
            fetch_history(FakeClient(one_filing()), universe(), workdir)
    assert not (workdir.root / INSTANCE).exists()  # nothing under the name of an instance

    log = fetch_history(FakeClient(one_filing()), universe(), workdir)
    assert log[["status", "instance"]].values.tolist() == [["ok", INSTANCE]]
    assert [p for p in workdir.raw.rglob("*") if p.is_file()] == [workdir.root / INSTANCE]


# ---- the companies

def test_a_company_with_no_periodic_filing_in_the_window(workdir):
    client = FakeClient({submissions_url(7): submissions(("8-K", ACC, "2023-05-10", "2023-05-09", "a.htm"))})
    log = fetch_history(client, universe(), workdir)
    assert log.status.tolist() == ["no 10-Q/10-K in window"]
    assert list(log.columns) == COLUMNS


def test_a_company_whose_submissions_fail_does_not_stop_the_others(workdir):
    client = FakeClient(one_filing() | {submissions_url(5): OSError("z" * 300)})
    log = fetch_history(client, universe((5, "Five", True, None), (7, "Seven", True, 2024)), workdir)
    assert log.cik.tolist() == [5, 7]
    assert log.status.tolist() == ["submissions error: " + "z" * 181, "ok"]
    assert log.last_register.isna().tolist() == [True, False]
    assert list(log.columns) == COLUMNS


def test_companies_not_included_are_left_out(workdir):
    client = FakeClient(one_filing())
    log = fetch_history(client, universe((5, "Five", False, 2024), (7, "Seven", True, 2024)), workdir)
    assert log.cik.tolist() == [7]
    assert submissions_url(5) not in client.asked


def test_only_restricts_the_companies(workdir):
    client = FakeClient(one_filing())
    log = fetch_history(client, universe((5, "Five", True, 2024), (7, "Seven", True, 2024)), workdir, only={7})
    assert log.cik.tolist() == [7]
    assert submissions_url(5) not in client.asked


def test_only_keeps_the_rows_of_companies_it_has_not_fetched(workdir):
    ciks = range(1, 28)
    everyone = universe(*[(c, f"C{c}", True, 2024) for c in ciks])
    pages = {submissions_url(c): submissions() for c in ciks}
    fetch_history(FakeClient(pages | one_filing()), everyone, workdir)
    before = read_log(workdir)

    pages[submissions_url(27)] = KeyboardInterrupt()     # interrupted after the log of the first 25 of 26
    with pytest.raises(KeyboardInterrupt):
        fetch_history(FakeClient(pages), everyone, workdir, only=set(ciks) - {1})
    after = read_log(workdir)
    assert after.cik.tolist() == before.cik.tolist() == list(ciks)
    assert after.status[6] == "no 10-Q/10-K in window"   # company 7, fetched again, replaces its row
    assert before.status[6] == "ok"


def test_start_moves_the_window(workdir):
    log = fetch_history(FakeClient(one_filing()), universe(), workdir, start="2023-04-01")
    assert log.status.tolist() == ["no 10-Q/10-K in window"]


@pytest.mark.parametrize("url", [submissions_url(7), FOLDER + "index.json"])
def test_a_usage_error_stops_the_run(workdir, url):
    client = FakeClient(one_filing() | {url: UsageError("set SEC_USER_AGENT")})
    with pytest.raises(UsageError):
        fetch_history(client, universe(), workdir)


def test_the_log_and_progress_every_25_companies(workdir):
    ciks = range(1, 28)
    pages = {submissions_url(c): submissions() for c in ciks}
    pages[submissions_url(25)] = OSError("down")       # a failure on the 25th does not skip the write
    pages[submissions_url(27)] = KeyboardInterrupt()
    lines = []
    with pytest.raises(KeyboardInterrupt):
        fetch_history(FakeClient(pages), universe(*[(c, f"C{c}", True, 2024) for c in ciks]), workdir,
                      progress=lines.append)
    assert read_log(workdir).cik.tolist() == list(range(1, 26))
    assert len(lines) == 1
    assert lines[0].startswith("25/27 registrants, 25 rows, ")


def test_progress_ends_with_the_status_counts_and_nothing_is_printed(workdir, capsys):
    lines = []
    fetch_history(FakeClient(one_filing()), universe(), workdir, progress=lines.append)
    fetch_history(FakeClient(one_filing()), universe(), workdir)
    assert [line.split() for line in lines] == [["ok", "1"]]
    assert capsys.readouterr() == ("", "")
