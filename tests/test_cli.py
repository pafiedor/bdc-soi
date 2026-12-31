"""The command line, on small workdirs and with a fake client: what each command writes, prints and returns."""
import io
import json

import pandas as pd
import pytest
import requests

from bdc_soi import cli
from bdc_soi.workdir import Workdir
from fixtures import instance

FV = "InvestmentOwnedAtFairValue"
CO = "InvestmentOwnedAtCost"
PR = "InvestmentOwnedBalancePrincipalAmount"
PERIOD = "2026-06-30"
LOANS = [("Acme, Term loan", {FV: "60000000", CO: "60000000", PR: "60000000"}),
         ("Birch, Term loan", {FV: "40000000", CO: "40000000", PR: "40000000"})]
TOTALS = {FV: "100000000", "Assets": "120000000", "AssetsNet": "70000000"}
BODY = instance(PERIOD, [*LOANS, ("Total investments", {FV: "100000000"})], totals=TOTALS)
CONTACT = "Test Person test" + "@" + "example.org"
SEC = "https://data.sec.gov/submissions/"


def refused(status, url="https://data.sec.gov/x"):
    """The error raise_for_status() raises for this status."""
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} Error", response=response, request=requests.Request("GET", url).prepare())


class FakeClient:
    """Answers from a dict of url -> data, bytes or exception; any other url is a 404."""

    def __init__(self, pages=()):
        self.pages = dict(pages)
        self.asked = []

    def get(self, url, **kw):
        self.asked.append(url)
        page = self.pages.get(url, refused(404, url))
        if isinstance(page, Exception):
            raise page
        return type("Response", (), {"content": page, "json": lambda self: page})()


@pytest.fixture
def use(monkeypatch):
    """Make the command line use a fake client with these pages, and return it."""
    monkeypatch.setenv("SEC_USER_AGENT", CONTACT)

    def install(pages=()):
        client = FakeClient(pages)
        monkeypatch.setattr(cli, "Client", lambda: client)
        return client
    return install


def acc(cik):
    return f"{cik:018d}"


@pytest.fixture
def workdir(tmp_path):
    """Two companies with an instance each and one without, as fetch leaves them."""
    w = Workdir.at(tmp_path / "work")
    (w.raw / PERIOD).mkdir(parents=True)
    w.out.mkdir()
    rows = []
    for cik in (1, 2, 3):
        name = f"raw/{PERIOD}/{cik}_{acc(cik)}_x_htm.xml"
        if cik < 3:
            (w.root / name).write_bytes(BODY)
        rows.append(dict(cik=cik, name=f"Fund {cik}", last_register=2026, form="10-Q", acc=acc(cik), filed="2026-08-01",
                         period=PERIOD, prim="x.htm", status="ok" if cik < 3 else "no inline XBRL instance",
                         instance=name if cik < 3 else None))
    rows.append(dict(cik=4, name="Fund 4", last_register=2026, status="no 10-Q/10-K in window"))
    pd.DataFrame(rows).to_csv(w.out / "fetch_log_history.csv", index=False)
    pd.DataFrame([dict(cik=c, name=f"Fund {c}", include=c != 5, source="register", last_register=2026, scope_end=None)
                  for c in (1, 2, 3, 4, 5)]).to_csv(w.out / "universe.csv", index=False)
    return w


def run(w, *argv):
    return cli.main(["--workdir", str(w.root), *argv])


def one_line(capsys):
    """The only line on stderr; nothing may be on stdout."""
    out, err = capsys.readouterr()
    assert out == "" and err.count("\n") == 1 and "Traceback" not in err
    return err.strip()


# ---- universe

def submissions(name, *filings):
    keys = ["form", "filingDate", "reportDate", "accessionNumber", "primaryDocument"]
    return {"name": name, "filings": {"recent": {k: [f[i] for f in filings] for i, k in enumerate(keys)}}}


@pytest.fixture
def lists(tmp_path):
    """A workdir with the SEC lists on disk: companies 7 and 8."""
    from bdc_soi.universe import REGISTER_FILES
    w = Workdir.at(tmp_path)
    (w.out / "registers").mkdir(parents=True)
    for file in REGISTER_FILES.values():
        (w.out / "registers" / file).write_text("CIK,Registrant Name\n7,Seven\n8,Eight\n")
    return w


def test_universe_crawls_once_and_again_on_refresh(lists, use, monkeypatch, capsys):
    crawls = []

    def crawl(client):
        crawls.append(client)
        return pd.DataFrame([(9, "Nine", "2021-01-01")], columns=["cik", "name", "n54a_date"])

    monkeypatch.setattr(cli, "n54a_filers", crawl)
    use({SEC + "CIK0000000007.json": submissions("Seven Inc"),
         SEC + "CIK0000000009.json": submissions("Nine", ("10-Q", "2026-08-01", PERIOD, "a", "b"))})
    assert run(lists, "universe") == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == ["3 candidates, 2 included", "  included, register: 1",
                                "  left out, submissions_error: 1", "  included, n54a: 1"]
    assert "the submissions of 1 candidate(s) could not be read" in err
    u = pd.read_csv(lists.out / "universe.csv").set_index("cik")
    assert u.include.to_dict() == {7: True, 8: False, 9: True}
    assert u.name[7] == "Seven Inc"

    assert run(lists, "universe") == 0
    assert len(crawls) == 1
    assert run(lists, "universe", "--refresh") == 0
    assert len(crawls) == 2


@pytest.mark.parametrize("failure,described", [
    (requests.ConnectionError("down"), "ConnectionError"),
    (requests.Timeout("slow"), "Timeout"),
    (refused(403), "HTTPError, status 403, https://data.sec.gov/x"),
    (refused(429), "HTTPError, status 429, https://data.sec.gov/x"),
    (refused(500), "HTTPError, status 500, https://data.sec.gov/x"),
])
@pytest.mark.parametrize("before", [None, "the universe of an earlier run\n"])
def test_universe_keeps_the_earlier_table_when_a_request_fails(lists, use, capsys, failure, described, before):
    # the lists and the crawl are on disk, so the submissions are the first request; company 7 answers, 8 does not
    (lists.out / "n54a_filers.csv").write_text("cik,name,n54a_date\n")
    path = lists.out / "universe.csv"
    if before is not None:
        path.write_text(before)
    use({SEC + "CIK0000000007.json": submissions("Seven Inc"), SEC + "CIK0000000008.json": failure})
    assert run(lists, "universe") == 1
    assert one_line(capsys) == f"bdc-soi: request failed: {described}"
    assert (path.read_text() if path.exists() else None) == before


# ---- fetch

def fetched(cik, body=b"<x>" + b"y" * 200):
    flat = acc(cik)
    folder = f"https://www.sec.gov/Archives/edgar/data/{cik}/{flat}/"
    return {f"{SEC}CIK{cik:010d}.json": submissions(f"Fund {cik}", ("10-Q", "2026-08-01", PERIOD, flat, "x.htm")),
            folder + "index.json": {"directory": {"item": [{"name": "x_htm.xml"}]}},
            folder + "x_htm.xml": body}


def test_fetch_only_keeps_the_other_companies_in_the_log(workdir, use):
    client = use(fetched(3))
    before = pd.read_csv(workdir.out / "fetch_log_history.csv", dtype=str).set_index("cik")
    assert run(workdir, "fetch", "--only", "3") == 0
    after = pd.read_csv(workdir.out / "fetch_log_history.csv", dtype=str).set_index("cik")
    assert list(after.index) == ["1", "2", "3", "4"]
    text = ["name", "form", "acc", "filed", "period", "status", "instance"]
    pd.testing.assert_frame_equal(after.loc[["1", "2", "4"], text], before.loc[["1", "2", "4"], text])
    assert after.status["3"] == "ok"
    assert all("0003" in url for url in client.asked)


def test_fetch_since_moves_the_window(workdir, use):
    use(fetched(3))
    assert run(workdir, "fetch", "--only", "3", "--since", "2026-07-01") == 0
    log = pd.read_csv(workdir.out / "fetch_log_history.csv").set_index("cik")
    assert log.status[3] == "no 10-Q/10-K in window"


def test_fetch_with_failed_requests_says_so_and_returns_1(workdir, use, capsys):
    pages = fetched(3)
    folder = f"https://www.sec.gov/Archives/edgar/data/3/{acc(3)}/"
    use({**pages, folder + "x_htm.xml": requests.ConnectionError("down")})
    assert run(workdir, "fetch", "--only", "3") == 1
    assert capsys.readouterr().err.splitlines()[-1] == \
        "bdc-soi: 1 row(s) of the log are failed requests; run fetch again to retry them"
    use(pages)
    assert run(workdir, "fetch", "--only", "3") == 0
    use(fetched(2))
    assert run(workdir, "fetch", "--only", "2") == 0     # an earlier failure of another company does not count


def test_fetch_says_which_companies_keep_their_earlier_rows(workdir, use, capsys):
    before = (workdir.out / "fetch_log_history.csv").read_text()
    use({f"{SEC}CIK{cik:010d}.json": requests.ConnectionError("down") for cik in (1, 2, 3, 4)})
    assert run(workdir, "fetch") == 1
    out, err = capsys.readouterr()
    assert err.splitlines()[-1] == ("bdc-soi: the submissions of 4 company(ies) could not be read; the log keeps "
                                    "their earlier rows; run fetch again to retry them")
    after = (workdir.out / "fetch_log_history.csv").read_text()
    assert pd.read_csv(io.StringIO(after), dtype=str).equals(pd.read_csv(io.StringIO(before), dtype=str))
    assert run(workdir, "denominators", "--workers", "1") == 0   # the instances are still read


def test_fetch_of_an_empty_instance_returns_1_and_saves_nothing(workdir, use, capsys):
    use(fetched(3, body=b""))
    assert run(workdir, "fetch", "--only", "3") == 1
    assert "1 row(s) of the log are failed requests" in capsys.readouterr().err
    log = pd.read_csv(workdir.out / "fetch_log_history.csv").set_index("cik")
    assert log.status[3] == "error: empty instance"
    assert not list((workdir.raw / PERIOD).glob("3_*"))


@pytest.mark.parametrize("cik", ["5", "999"])
def test_fetch_only_refuses_a_company_that_is_not_included(workdir, use, capsys, cik):
    client = use()
    assert run(workdir, "fetch", "--only", "3", cik) == 2
    assert one_line(capsys) == f"bdc-soi: not included in universe.csv: {cik}"
    assert client.asked == []


# ---- denominators, build, coverage

def test_denominators_build_and_coverage(workdir, capsys):
    assert run(workdir, "denominators", "--workers", "1") == 0
    out, err = capsys.readouterr()
    assert out == "2 filings, 2 with a total, 0 not readable\n"
    assert "2/2 filings read" in err

    assert run(workdir, "build") == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == ["2 company-periods", "  ok: 2", "  out_of_scope: 0", "  no_positions: 0",
                                "  parse_errors: 0", "4 lines kept that have a fair value", "2 lines removed",
                                "  block: 2"]
    assert "2/2 instances parsed" in err and "2/2 company-periods cleaned" in err

    assert run(workdir, "coverage") == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[2:] == ["| 2026Q2 | 2 | 2 | 0.2 | 0.2 | 100.0 | 100.0 | 100.0 | 100.0 | 2 |"]
    table = pd.read_csv(workdir.out / "coverage_by_quarter.csv")
    assert table[["quarter", "companies", "within_2_n"]].values.tolist() == [["2026Q2", 2, 2]]


def test_derive_only_does_not_need_the_instances(workdir):
    assert run(workdir, "denominators", "--workers", "1") == 0
    for f in (workdir.raw / PERIOD).iterdir():
        f.unlink()
    (workdir.raw / PERIOD).rmdir()
    workdir.raw.rmdir()
    (workdir.out / "denominators_history.csv").unlink()
    assert run(workdir, "denominators", "--derive-only") == 0
    assert pd.read_csv(workdir.out / "denominators_history.csv").denom.tolist() == [1e8, 1e8]


@pytest.fixture
def built(workdir, capsys):
    assert run(workdir, "denominators", "--workers", "1") == 0
    assert run(workdir, "build") == 0
    capsys.readouterr()
    return workdir


@pytest.mark.parametrize("argv,file", [(["--readme"], "README.md"), (["--readme", "docs.md"], "docs.md")])
def test_the_readme_block_is_replaced_not_appended(built, tmp_path, monkeypatch, capsys, argv, file):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / file
    path.write_text("before\n<!-- coverage:start -->\nold\n<!-- coverage:end -->\nafter\n", encoding="utf-8")
    assert run(built, "coverage", *argv) == 0
    table = capsys.readouterr().out
    expected = f"before\n<!-- coverage:start -->\n{table}<!-- coverage:end -->\nafter\n"
    assert path.read_text(encoding="utf-8") == expected
    assert run(built, "coverage", *argv) == 0
    assert path.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize("text", [None, "no markers", "<!-- coverage:start -->",
                                  "<!-- coverage:end --> <!-- coverage:start -->",
                                  "<!-- coverage:start --> <!-- coverage:start --> <!-- coverage:end -->"])
def test_a_readme_without_one_pair_of_markers_is_left_alone(built, tmp_path, capsys, text):
    path = tmp_path / "x.md"
    if text is not None:
        path.write_text(text)
    assert run(built, "coverage", "--readme", str(path)) == 2
    assert one_line(capsys).startswith("bdc-soi: ")          # and nothing on stdout
    assert not (built.out / "coverage_by_quarter.csv").exists()
    assert path.exists() == (text is not None)
    assert text is None or path.read_text() == text


# ---- listing

def put_submissions(w, *ciks):
    w.subm.mkdir(exist_ok=True)
    recent = {"form": ["SC TO-I"] * 3, "filingDate": ["2025-04-05", "2025-07-05", "2025-10-05"],
              "accessionNumber": ["a", "b", "c"]}
    for cik in ciks:
        (w.subm / f"{cik}.json").write_text(json.dumps({"name": f"Fund {cik}", "filings": {"recent": recent},
                                                        "_older": []}))


def test_listing_without_a_request_when_the_submissions_are_there(workdir, use, monkeypatch, capsys):
    client = use()
    monkeypatch.delenv("SEC_USER_AGENT")
    put_submissions(workdir, 1, 2, 3, 4)
    assert run(workdir, "listing") == 0
    assert client.asked == []
    out = capsys.readouterr().out
    assert out.splitlines() == ["2 filings", "  nontraded_nav: 2", "cover pages", "  no_cover_tags: 2"]
    # the last tender is more than nine months before this panel end, so the programme ended six months after it
    assert run(workdir, "listing", "--panel-end", "2027-01-31") == 0
    assert "nontraded_other: 2" in capsys.readouterr().out


def test_listing_asks_for_the_submissions_that_are_missing(workdir, use):
    put_submissions(workdir, 1, 2, 3)
    client = use({f"{SEC}CIK0000000004.json": {"name": "Fund 4", "filings": {"recent": {"form": []}}}})
    assert run(workdir, "listing") == 0
    assert client.asked == [f"{SEC}CIK0000000004.json"]


def test_listing_skips_an_instance_that_is_not_well_formed(workdir, use, capsys):
    use()
    put_submissions(workdir, 1, 2, 3, 4)
    name = f"raw/{PERIOD}/1_{acc(1)}_x_htm.xml"
    (workdir.root / name).write_bytes(BODY[:len(BODY) // 2])
    assert run(workdir, "listing") == 0
    out, err = capsys.readouterr()
    assert [line for line in err.splitlines() if "skipped" in line] == [
        f"{name} is skipped, it is not well-formed: XMLSyntaxError"]
    assert str(workdir.root) not in err
    assert out.splitlines()[:1] == ["2 filings"]
    assert pd.read_csv(workdir.out / "listing_cover.csv").cover.tolist() == ["no_dei_tags", "no_dei_tags"]


def test_listing_names_a_submissions_file_that_is_cut_short(workdir, use, capsys):
    use()
    put_submissions(workdir, 1, 2, 3, 4)
    (workdir.subm / "2.json").write_text('{"name": "Fund 2", "filings": {"rec')
    assert run(workdir, "listing") == 2
    assert capsys.readouterr().err.splitlines()[-1] == \
        "bdc-soi: subm/2.json cannot be read; delete it and run listing again"


# ---- manifest and verify

def test_manifest_then_verify(built, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert run(built, "manifest") == 0
    assert capsys.readouterr().out.splitlines() == ["3 filings of 3 companies", "  ok: 2",
                                                    "  no inline XBRL instance: 1"]
    assert sorted(p.name for p in (tmp_path / "manifest").iterdir()) == ["coverage.csv", "filings.csv"]
    assert str(tmp_path) not in (tmp_path / "manifest" / "filings.csv").read_text()
    assert run(built, "coverage") == 0
    assert (tmp_path / "manifest" / "coverage.csv").read_bytes() == \
        (built.out / "coverage_by_quarter.csv").read_bytes()
    capsys.readouterr()

    assert run(built, "verify") == 0
    assert capsys.readouterr().out == "all 2 instances of the manifest are there\n"
    (built.raw / PERIOD / f"2_{acc(2)}_x_htm.xml").unlink()
    assert run(built, "verify") == 1
    out, err = capsys.readouterr()
    assert out == f"2 {acc(2)} 10-Q {PERIOD} Fund 2\n"
    assert err == "bdc-soi: 1 of 2 instances of the manifest are missing\n"


def test_manifest_to_another_directory(built, tmp_path):
    to = tmp_path / "a" / "b"
    assert run(built, "manifest", "--to", str(to)) == 0
    assert run(built, "verify", "--manifest", str(to / "filings.csv")) == 0


def test_verify_without_a_manifest(workdir, tmp_path, capsys):
    path = tmp_path / "none.csv"
    assert run(workdir, "verify", "--manifest", str(path)) == 2
    assert one_line(capsys) == f"bdc-soi: {path} is not there; run manifest first"


@pytest.mark.parametrize("text", ["a,b\n1,2\n", "", "cik,name,form\n1,x,10-Q\n"])
def test_verify_of_a_file_that_is_not_a_manifest(workdir, tmp_path, capsys, text):
    path = tmp_path / "bad.csv"
    path.write_text(text)
    assert run(workdir, "verify", "--manifest", str(path)) == 2
    line = one_line(capsys)
    assert line.startswith("bdc-soi: ") and "bad.csv" in line


def test_manifest_to_a_path_that_is_a_file(built, tmp_path, capsys):
    to = tmp_path / "taken"
    to.write_text("x")
    assert run(built, "manifest", "--to", str(to)) == 2
    assert one_line(capsys) == f"bdc-soi: {to} is not a directory"
    assert to.read_text() == "x"


# ---- what goes wrong

LOGS_WITHOUT_A_FETCHED_FILING = {
    "no filing in the window": [dict(cik=4, name="Fund 4", last_register=2026, status="no 10-Q/10-K in window")],
    "every request failed": [dict(cik=c, name=f"Fund {c}", last_register=2026, status="submissions error: down")
                             for c in (1, 2, 3, 4)],
    "no instance": [dict(cik=3, name="Fund 3", last_register=2026, form="10-Q", acc=acc(3), filed="2026-08-01",
                         period=PERIOD, prim="x.htm", status="no inline XBRL instance")],
}
COLUMNS = ["cik", "name", "last_register", "form", "acc", "filed", "period", "prim", "status", "instance"]


@pytest.mark.parametrize("rows", LOGS_WITHOUT_A_FETCHED_FILING.values(), ids=LOGS_WITHOUT_A_FETCHED_FILING)
@pytest.mark.parametrize("argv", [["denominators", "--workers", "1"], ["build"], ["listing"]])
def test_a_log_without_a_fetched_filing_stops_the_steps_that_read_instances(built, use, capsys, rows, argv):
    use()
    put_submissions(built, 1, 2, 3, 4)
    kept = ["denominators_raw.csv", "denominators_history.csv", "recon_history.csv", "recon_gap_panel.csv",
            "positions/positions_2026.parquet", "facts_long/facts_long_2026.parquet"]
    before = {name: (built.out / name).read_bytes() for name in kept}
    pd.DataFrame(rows, columns=COLUMNS).to_csv(built.out / "fetch_log_history.csv", index=False)
    assert run(built, *argv) == 2
    assert one_line(capsys) == "bdc-soi: fetch_log_history.csv has no fetched filing; run fetch again"
    assert {name: (built.out / name).read_bytes() for name in kept} == before
    assert not list(built.out.glob("cover_tags*")) and not list(built.out.glob("listing*"))


@pytest.mark.parametrize("argv,file,step", [
    (["fetch", "--only", "3"], "universe.csv", "universe"),
    (["fetch", "--only", "3"], "fetch_log_history.csv", "fetch"),
    (["denominators", "--workers", "1"], "fetch_log_history.csv", "fetch"),
    (["denominators", "--derive-only"], "denominators_raw.csv", "denominators"),
    (["build"], "fetch_log_history.csv", "fetch"),
    (["build"], "denominators_history.csv", "denominators"),
    (["build"], "universe.csv", "universe"),
    (["coverage"], "recon_history.csv", "build"),
    (["listing"], "fetch_log_history.csv", "fetch"),
    (["listing"], "universe.csv", "universe"),
    (["manifest"], "fetch_log_history.csv", "fetch"),
    (["manifest"], "recon_history.csv", "build"),
])
def test_an_empty_table_is_one_line_that_names_it(built, use, tmp_path, capsys, argv, file, step):
    use(fetched(3))
    put_submissions(built, 1, 2, 3, 4)
    (built.out / file).write_text("")
    assert run(built, *argv, *(["--to", str(tmp_path / "m")] if argv == ["manifest"] else [])) == 2
    assert capsys.readouterr().err.splitlines()[-1] == f"bdc-soi: {file} cannot be read; run {step} again"


@pytest.mark.parametrize("argv,message", [
    (["fetch"], "universe.csv is not there; run universe first"),
    (["denominators"], "raw/ is not there; run fetch first"),
    (["denominators", "--derive-only"], "denominators_raw.csv is not there; run denominators first"),
    (["build"], "raw/ is not there; run fetch first"),
    (["coverage"], "recon_history.csv is not there; run build first"),
    (["listing"], "raw/ is not there; run fetch first"),
    (["manifest"], "fetch_log_history.csv is not there; run fetch first"),
])
def test_an_empty_workdir_names_the_step_to_run(tmp_path, use, capsys, argv, message):
    use()
    assert run(Workdir.at(tmp_path / "empty"), *argv) == 2
    assert one_line(capsys) == f"bdc-soi: {message}"
    assert not (tmp_path / "empty").exists()


def test_build_before_denominators(workdir, capsys):
    assert run(workdir, "build") == 2
    assert one_line(capsys) == "bdc-soi: denominators_history.csv is not there; run denominators first"


def test_listing_without_a_universe_stops_before_reading_anything(workdir, capsys):
    (workdir.out / "universe.csv").unlink()
    assert run(workdir, "listing") == 2
    assert one_line(capsys) == "bdc-soi: universe.csv is not there; run universe first"


@pytest.mark.parametrize("command", ["universe", "fetch", "listing"])
@pytest.mark.parametrize("value", [None, "no address", CONTACT + "\u0142"])
def test_no_usable_user_agent_stops_before_any_request(workdir, use, monkeypatch, capsys, command, value):
    client = use()
    put_submissions(workdir, 1, 2, 3)   # company 4 has none, so listing has a request to make
    if value is None:
        monkeypatch.delenv("SEC_USER_AGENT")
    else:
        monkeypatch.setenv("SEC_USER_AGENT", value)
    before = sorted(p.name for p in workdir.out.iterdir())
    assert run(workdir, command) == 2
    line = one_line(capsys)
    assert line.startswith("bdc-soi: ") and "SEC_USER_AGENT" in line
    assert value is None or value not in line
    assert client.asked == []
    assert sorted(p.name for p in workdir.out.iterdir()) == before   # listing has not read the cover pages first


def test_a_network_failure_is_one_line_without_the_user_agent(tmp_path, use, monkeypatch, capsys):
    client = use()

    def fail(url, **kw):
        request = requests.Request("GET", url, headers={"User-Agent": CONTACT}).prepare()
        raise requests.ConnectionError(f"two\nlines, sent by {CONTACT}", request=request)

    monkeypatch.setattr(client, "get", fail)
    assert run(Workdir.at(tmp_path), "universe") == 1
    line = one_line(capsys)
    assert line.startswith("bdc-soi: request failed: ConnectionError, https://www.sec.gov/")
    assert "example" not in line and "Test Person" not in line


def test_a_refused_request_gives_the_status_code(tmp_path, use, monkeypatch, capsys):
    client = use()
    response = requests.Response()
    response.status_code = 403
    monkeypatch.setattr(client, "get", lambda url, **kw: (_ for _ in ()).throw(requests.HTTPError(response=response)))
    assert run(Workdir.at(tmp_path), "universe") == 1
    assert one_line(capsys) == "bdc-soi: request failed: HTTPError, status 403"


@pytest.mark.parametrize("argv", [[], ["nothing"], ["fetch", "--since", "June"], ["fetch", "--only", "x"],
                                  ["fetch", "--only"], ["denominators", "--workers", "0"],
                                  ["listing", "--panel-end", "2026-06-31"]])
def test_bad_arguments_keep_the_exit_code_of_argparse(argv, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    assert stop.value.code == 2
    assert "usage: bdc-soi" in capsys.readouterr().err


def test_the_workdir_is_the_current_directory_by_default(workdir, monkeypatch):
    monkeypatch.chdir(workdir.root)
    assert cli.main(["denominators", "--workers", "1"]) == 0
    assert (workdir.out / "denominators_history.csv").is_file()
