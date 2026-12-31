"""Fetching instances: what is requested, what is on disk, and the log. The client is fake."""
import os
import stat

import pandas as pd
import pytest

from bdc_soi.fetch import fetch_history, filings, ok_filings
from bdc_soi.fetch import read_log as read_whole_log
from bdc_soi.manifest import filings as manifest_filings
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


def log_of(*args, **kwargs):
    return fetch_history(*args, **kwargs).log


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
    log = log_of(FakeClient(one_filing()), universe(), workdir)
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
    log = log_of(client, universe(), workdir)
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
    log = log_of(FakeClient(one_filing()), universe(), workdir)
    assert log[["status", "instance"]].values.tolist() == [["ok", INSTANCE]]
    assert (workdir.root / INSTANCE).read_bytes() == BODY


def test_a_filing_without_inline_xbrl(workdir):
    client = FakeClient(one_filing() | {FOLDER + "index.json": index("a.htm", "a.xml")})
    log = log_of(client, universe(), workdir)
    assert log.status.tolist() == ["no inline XBRL instance"]
    assert log.instance.isna().all()
    assert list(log.columns) == COLUMNS


@pytest.mark.parametrize("page", ["index.json", "a_htm.xml"])
def test_a_failed_request_leaves_no_file_and_an_error_status(workdir, page):
    client = FakeClient(one_filing() | {FOLDER + page: OSError("y" * 300)})
    log = log_of(client, universe(), workdir)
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

    log = log_of(FakeClient(one_filing()), universe(), workdir)
    assert log[["status", "instance"]].values.tolist() == [["ok", INSTANCE]]
    assert [p for p in workdir.raw.rglob("*") if p.is_file()] == [workdir.root / INSTANCE]


# ---- the companies

def test_a_company_with_no_periodic_filing_in_the_window(workdir):
    client = FakeClient({submissions_url(7): submissions(("8-K", ACC, "2023-05-10", "2023-05-09", "a.htm"))})
    log = log_of(client, universe(), workdir)
    assert log.status.tolist() == ["no 10-Q/10-K in window"]
    assert list(log.columns) == COLUMNS


def test_a_company_whose_submissions_fail_does_not_stop_the_others(workdir):
    client = FakeClient(one_filing() | {submissions_url(5): OSError("z" * 300)})
    log = log_of(client, universe((5, "Five", True, None), (7, "Seven", True, 2024)), workdir)
    assert log.cik.tolist() == [5, 7]
    assert log.status.tolist() == ["submissions error: " + "z" * 181, "ok"]
    assert log.last_register.isna().tolist() == [True, False]
    assert list(log.columns) == COLUMNS


def test_companies_not_included_are_left_out(workdir):
    client = FakeClient(one_filing())
    log = log_of(client, universe((5, "Five", False, 2024), (7, "Seven", True, 2024)), workdir)
    assert log.cik.tolist() == [7]
    assert submissions_url(5) not in client.asked


def test_only_restricts_the_companies(workdir):
    client = FakeClient(one_filing())
    log = log_of(client, universe((5, "Five", True, 2024), (7, "Seven", True, 2024)), workdir, only={7})
    assert log.cik.tolist() == [7]
    assert submissions_url(5) not in client.asked


def test_only_keeps_the_rows_of_companies_it_has_not_fetched(workdir):
    ciks = range(1, 28)
    everyone = universe(*[(c, f"C{c}", True, 2024) for c in ciks])
    pages = {submissions_url(c): submissions() for c in ciks}
    fetch_history(FakeClient(pages | one_filing()), everyone, workdir)
    before = read_log(workdir)

    fetch_history(FakeClient(pages), everyone, workdir, only={7, 9})
    after = read_log(workdir)
    assert after.cik.tolist() == before.cik.tolist() == list(ciks)
    assert after.status[6] == "no 10-Q/10-K in window"   # company 7, fetched again, replaces its row
    assert before.status[6] == "ok"


# ---- a run that does not finish, or cannot reach the SEC

def companies(n):
    ciks = range(1, n + 1)
    pages = {submissions_url(c): submissions() for c in ciks}
    return universe(*[(c, f"C{c}", True, 2024) for c in ciks]), pages


@pytest.mark.parametrize("only", [None, set(range(2, 61))])
def test_an_interrupted_rerun_leaves_the_complete_log_as_it_was(workdir, only):
    everyone, pages = companies(60)
    fetch_history(FakeClient(pages | one_filing()), everyone, workdir)
    path = workdir.out / "fetch_log_history.csv"
    before = path.read_bytes()
    assert len(read_log(workdir)) == 60

    pages[submissions_url(40)] = KeyboardInterrupt()     # after the interim write for the first 25
    with pytest.raises(KeyboardInterrupt):
        fetch_history(FakeClient(pages), everyone, workdir, only=only)
    assert path.read_bytes() == before


def test_an_interrupted_first_run_leaves_no_log(workdir):
    everyone, pages = companies(30)
    pages[submissions_url(27)] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        fetch_history(FakeClient(pages), everyone, workdir)
    assert not (workdir.out / "fetch_log_history.csv").exists()
    with pytest.raises(UsageError, match="^fetch_log_history.csv is not there; run fetch first$"):
        workdir.require("fetch_log_history.csv")


def test_a_finished_run_leaves_no_interim_log(workdir):
    everyone, pages = companies(30)
    fetch_history(FakeClient(pages), everyone, workdir)
    assert sorted(p.name for p in workdir.out.iterdir()) == ["fetch_log_history.csv"]


def test_a_company_whose_submissions_fail_keeps_its_rows_of_the_earlier_log(workdir):
    everyone = universe((5, "Five", True, None), (7, "Seven", True, 2024))
    pages = one_filing() | {submissions_url(5): submissions()}
    fetch_history(FakeClient(pages), everyone, workdir)
    before = read_log(workdir)

    down = {url: OSError("down") for url in pages}
    result = fetch_history(FakeClient(down), everyone, workdir)
    assert result.kept == [5, 7]
    pd.testing.assert_frame_equal(read_log(workdir), before)
    assert read_log(workdir).status.tolist() == ["no 10-Q/10-K in window", "ok"]

    # one company only, and with --only
    result = fetch_history(FakeClient(pages | {submissions_url(7): OSError("down")}), everyone, workdir)
    assert result.kept == [7]
    pd.testing.assert_frame_equal(read_log(workdir), before)
    result = fetch_history(FakeClient(down), everyone, workdir, only={7})
    assert result.kept == [7]
    pd.testing.assert_frame_equal(read_log(workdir), before)


def test_an_earlier_failure_is_not_kept_in_place_of_a_new_one(workdir):
    client = FakeClient({submissions_url(7): OSError("first")})
    assert fetch_history(client, universe(), workdir).kept == []
    result = fetch_history(FakeClient({submissions_url(7): OSError("second")}), universe(), workdir)
    assert result.kept == []
    assert result.log.status.tolist() == ["submissions error: second"]


# ---- an instance that is not one

@pytest.mark.parametrize("body", [b"", b"x" * 100])
def test_an_empty_instance_is_an_error_and_is_not_saved(workdir, body):
    client = FakeClient(one_filing() | {FOLDER + "a_htm.xml": Response(content=body)})
    log = log_of(client, universe(), workdir)
    assert log.status.tolist() == ["error: empty instance"]
    assert log.instance.isna().all()
    assert [p for p in workdir.raw.rglob("*") if p.is_file()] == []


# ---- no local directory in the log or in the manifest

@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a directory it cannot write to")
@pytest.mark.parametrize("relative", [False, True])
def test_an_error_of_the_file_system_names_no_local_directory(workdir, monkeypatch, relative):
    folder = workdir.raw / "2023-03-31"
    folder.mkdir(parents=True)
    folder.chmod(stat.S_IRUSR | stat.S_IXUSR)
    home = str(workdir.root.resolve().parent)
    if relative:
        monkeypatch.chdir(workdir.root.parent)
        workdir = Workdir.at(workdir.root.name)
    try:
        log = log_of(FakeClient(one_filing()), universe(), workdir)
    finally:
        folder.chmod(stat.S_IRWXU)
    name = f"raw/2023-03-31/7_{FLAT}_a_htm.xml.part"
    assert log.status.tolist() == [f"error: [Errno 13] Permission denied: '{name}'"]
    for table in (log, manifest_filings(log)):
        assert not table.astype(str).apply(lambda c: c.str.contains(home, regex=False)).any(axis=None)


# ---- reading the log

def test_the_log_is_read_with_its_text_columns_as_text(workdir):
    workdir.out.mkdir()
    (workdir.out / "fetch_log_history.csv").write_text(
        ",".join(COLUMNS) + "\n7,Seven,2024.0,,,,,,no 10-Q/10-K in window,\n")
    log = read_whole_log(workdir)
    assert log.instance.dtype == object and log.acc.dtype == object and len(log) == 1
    with pytest.raises(UsageError, match="^fetch_log_history.csv has no fetched filing; run fetch again$"):
        ok_filings(workdir)


@pytest.mark.parametrize("text", ["", "\n"])
def test_a_log_that_is_empty_is_a_usage_error(workdir, text):
    workdir.out.mkdir()
    (workdir.out / "fetch_log_history.csv").write_text(text)
    with pytest.raises(UsageError, match="^fetch_log_history.csv cannot be read; run fetch again$"):
        read_whole_log(workdir)


def test_the_ok_filings_are_those_with_an_instance(workdir):
    fetch_history(FakeClient(one_filing() | {submissions_url(5): submissions()}),
                  universe((5, "Five", True, None), (7, "Seven", True, 2024)), workdir)
    assert ok_filings(workdir).instance.tolist() == [INSTANCE]


def test_start_moves_the_window(workdir):
    log = log_of(FakeClient(one_filing()), universe(), workdir, start="2023-04-01")
    assert log.status.tolist() == ["no 10-Q/10-K in window"]


@pytest.mark.parametrize("url", [submissions_url(7), FOLDER + "index.json"])
def test_a_usage_error_stops_the_run(workdir, url):
    client = FakeClient(one_filing() | {url: UsageError("set SEC_USER_AGENT")})
    with pytest.raises(UsageError):
        fetch_history(client, universe(), workdir)


def test_the_interim_log_and_progress_every_25_companies(workdir):
    ciks = range(1, 28)
    pages = {submissions_url(c): submissions() for c in ciks}
    pages[submissions_url(25)] = OSError("down")       # a failure on the 25th does not skip the write
    pages[submissions_url(27)] = KeyboardInterrupt()
    lines = []
    with pytest.raises(KeyboardInterrupt):
        fetch_history(FakeClient(pages), universe(*[(c, f"C{c}", True, 2024) for c in ciks]), workdir,
                      progress=lines.append)
    # beside the log, never under its name: the log is that of the last run that finished
    interim = pd.read_csv(workdir.out / "fetch_log_history.csv.part")
    assert interim.cik.tolist() == list(range(1, 26))
    assert len(lines) == 1
    assert lines[0].startswith("25/27 registrants, 25 rows, ")


def test_progress_ends_with_the_status_counts_and_nothing_is_printed(workdir, capsys):
    lines = []
    fetch_history(FakeClient(one_filing()), universe(), workdir, progress=lines.append)
    fetch_history(FakeClient(one_filing()), universe(), workdir)
    assert [line.split() for line in lines] == [["ok", "1"]]
    assert capsys.readouterr() == ("", "")
