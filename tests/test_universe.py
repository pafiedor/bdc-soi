"""The universe: who is in, and the last quarter each is in scope. The client and submissions are fake."""
import pandas as pd
import pytest
import requests

from bdc_soi.universe import (
    REGISTER_FILES,
    build_universe,
    decide,
    load_overrides,
    n54a_filers,
    registers,
    scope_end,
)
from bdc_soi.workdir import UsageError

W = "2022-06-30"
COLUMNS = ["cik", "name", "include", "source", "n54a_date", "last_register", "n54c_dates", "scope_end", "scope_note"]


class Response:
    def __init__(self, content=None, data=None):
        self.content = content
        self._data = data

    def json(self):
        return self._data


# ---- the inclusion rule

@pytest.mark.parametrize("args, expected", [
    ((True, None, [], False, W), (True, "register")),
    ((True, "2005-06-01", ["2022-01-10"], False, W), (True, "register")),
    ((False, "2021-03-01", [], True, W), (True, "n54a")),
    ((False, "2010-01-01", [], True, W), (True, "n54a")),
    ((False, "2021-03-01", ["2021-05-01", "2022-06-30"], True, W), (True, "n54a")),
    ((False, "2021-03-01", ["2022-01-10"], True, W), (False, "n54c_before_window")),
    ((False, "2005-06-01", ["2022-01-10"], True, W), (False, "n54c_before_window")),
    ((False, "2005-06-01", [], True, W), (False, "pre2010_elector_not_in_register")),
    ((False, "2021-03-01", [], False, W), (False, "no_periodic_filings")),
])
def test_decide(args, expected):
    assert decide(*args) == expected


# ---- the end of scope

def test_scope_ends_at_the_quarter_end_before_the_withdrawal():
    assert scope_end(["2024-02-14"], W, None) == ("2023-12-31", "N-54C filed 2024-02-14")


def test_the_latest_withdrawal_counts():
    assert scope_end(["2019-05-01", "2023-08-01"], W, None) == ("2023-06-30", "N-54C filed 2023-08-01")


@pytest.mark.parametrize("dates", [[], ["2022-06-29"]])
def test_no_withdrawal_in_the_window_leaves_scope_open(dates):
    assert scope_end(dates, W, None) == (None, "")


def test_an_override_wins():
    assert scope_end(["2024-02-14"], W, ("2022-12-31", "documented")) == ("2022-12-31", "documented")
    assert scope_end([], W, ("2022-12-31", "documented")) == ("2022-12-31", "documented")


def test_the_packaged_overrides():
    assert load_overrides() == {
        1587987: ("2022-12-31", "Ceased to be a BDC 6 Jan 2023 on acquiring National Bank of New York City; "
                                "now NewtekOne, a financial holding company (GlobeNewswire, 6 Jan 2023)"),
        1577134: ("2022-09-30", "Filings after 2022Q3 under 000-55429, not its 814- number; "
                                "Terra Income Fund 6 merged into Terra Property Trust structure in 2022"),
    }


# ---- the SEC lists

LIST_BODIES = {
    2022: "\ufeffCIK,Company Name\n0000000011,Old Name\n12,Gone Co\n".encode(),  # the SEC file starts with a BOM
    2023: b"File No, cik ,Registrant Name\n814-1, 11 ,New Name\n",
    2024: b"CIK,Name\n13,Caf\xe9 Capital\n",                                     # Latin-1, not UTF-8
    2025: b"CIK,Name\n13,Cafe Capital\n",
    2026: b"CIK,Name\n14,Newest Co\n",
}


class ListClient:
    def __init__(self):
        self.urls = []

    def get(self, url, **kw):
        self.urls.append(url)
        year = next(y for y, name in REGISTER_FILES.items() if url.endswith("/" + name))
        return Response(content=LIST_BODIES[year])


def test_registers_keep_one_row_per_cik_with_the_last_list_year(tmp_path):
    out = tmp_path / "out"
    client = ListClient()
    reg = registers(client, out)
    assert list(reg.columns) == ["CIK", "name", "year"]
    expected = {(12, "Gone Co", 2022), (11, "New Name", 2023), (13, "Cafe Capital", 2025), (14, "Newest Co", 2026)}
    assert len(reg) == 4 and set(reg.itertuples(index=False, name=None)) == expected
    on_disk = pd.read_csv(out / "bdc_universe_2022_2026.csv")
    assert list(on_disk.itertuples(index=False, name=None)) == list(reg.itertuples(index=False, name=None))
    assert {p.name: p.read_bytes() for p in (out / "registers").iterdir()} == {
        REGISTER_FILES[y]: body for y, body in LIST_BODIES.items()}
    base = "https://www.sec.gov/files/investment/data/other/business-development-company-report/"
    assert client.urls == [base + name for name in REGISTER_FILES.values()]


def test_registers_fetch_only_the_lists_not_on_disk(tmp_path):
    (tmp_path / "registers").mkdir()
    (tmp_path / "registers" / REGISTER_FILES[2022]).write_bytes(b"CIK,Name\n99,On Disk\n")
    client = ListClient()
    reg = registers(client, tmp_path)
    assert len(client.urls) == 4 and not any(REGISTER_FILES[2022] in u for u in client.urls)
    assert "On Disk" in set(reg.name)


def test_a_failed_list_request_leaves_no_file(tmp_path):
    class Failing:
        def get(self, url, **kw):
            raise requests.HTTPError("503")

    with pytest.raises(requests.HTTPError):
        registers(Failing(), tmp_path)
    assert list((tmp_path / "registers").iterdir()) == []


# ---- the N-54A crawl

class SearchClient:
    """Full-text search over the given (year, ciks, names, date) hits, two to a page."""

    def __init__(self, hits):
        self.hits = hits
        self.asked = []

    def get(self, url, params):
        assert url == "https://efts.sec.gov/LATEST/search-index"
        assert (params["forms"], params["dateRange"]) == ("N-54A", "custom")
        year, start = int(params["startdt"][:4]), params["from"]
        assert (params["startdt"], params["enddt"]) == (f"{year}-01-01", f"{year}-12-31")
        self.asked.append((year, start))
        found = [dict(_source=dict(ciks=c, display_names=n, file_date=d)) for y, c, n, d in self.hits if y == year]
        return Response(data={"hits": {"hits": found[start:start + 2], "total": {"value": len(found)}}})


def test_n54a_filers_read_every_page_and_keep_the_earliest_election():
    client = SearchClient([
        (2001, ["0000000021"], ["A Co"], "2001-05-01"),
        (2002, ["0000000022", "0000000023"], ["B Co", "C Co"], "2002-06-01"),
        (2002, ["0000000022"], ["B Co early"], "2002-03-01"),
        (2002, ["0000000021"], ["A Co again"], "2002-07-01"),
    ])
    n54a = n54a_filers(client, last_year=2003)
    assert client.asked == [(2001, 0), (2002, 0), (2002, 2), (2003, 0)]
    assert list(n54a.columns) == ["cik", "name", "n54a_date"]
    assert list(n54a.itertuples(index=False, name=None)) == [
        (21, "A Co", "2001-05-01"), (22, "B Co early", "2002-03-01"), (23, "C Co", "2002-06-01")]


def test_n54a_filers_run_to_the_current_year():
    client = SearchClient([])
    before = pd.Timestamp.today().year
    n54a_filers(client)
    assert client.asked[0] == (2001, 0) and client.asked[-1][0] in (before, pd.Timestamp.today().year)


# ---- the table

def filer(name, *filings):
    """A submissions document; each filing is (form, filingDate, reportDate)."""
    form, filed, report = (list(x) for x in zip(*filings, strict=True)) if filings else ([], [], [])
    return {"name": name, "filings": {"recent": {"form": form, "filingDate": filed, "reportDate": report}}}


def http_error(status, message=""):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(message, response=response)


def build(reg=(), n54a=(), docs=None, overrides=None):
    asked = []

    def submissions(cik):
        asked.append(cik)
        doc = docs[cik]
        if isinstance(doc, Exception):
            raise doc
        return doc

    table = build_universe(pd.DataFrame(list(reg), columns=["CIK", "name", "year"]),
                           pd.DataFrame(list(n54a), columns=["cik", "name", "n54a_date"]),
                           submissions, overrides or {})
    return table, asked


def test_build_universe_has_one_row_per_candidate_in_cik_order():
    table, asked = build(
        reg=[(30, "Listed", 2024), (10, "Both", 2026)],
        n54a=[(20, "Elector", "2015-01-02"), (10, "Both", "2012-03-04")],
        docs={
            10: filer("Both Inc", ("N-54C", "2024-02-14", ""), ("10-Q", "2023-11-09", "2023-09-30"),
                      ("N-54C", "2011-01-01", None)),
            20: filer("Elector Inc", ("10-K", "2023-03-01", "2022-12-31")),
            30: filer("Listed Inc"),
        })
    assert asked == [10, 20, 30]
    assert list(table.columns) == COLUMNS
    both, elector, listed = table.to_dict("records")
    assert both == dict(cik=10, name="Both Inc", include=True, source="register", n54a_date="2012-03-04",
                        last_register=2026, n54c_dates="2011-01-01|2024-02-14", scope_end="2023-12-31",
                        scope_note="N-54C filed 2024-02-14")
    assert (elector["include"], elector["source"], elector["n54c_dates"]) == (True, "n54a", "")
    assert pd.isna(elector["last_register"]) and pd.isna(elector["scope_end"]) and elector["scope_note"] == ""
    assert (listed["include"], listed["source"], listed["last_register"]) == (True, "register", 2024)
    assert pd.isna(listed["n54a_date"])


@pytest.mark.parametrize("form, period, source", [
    ("10-Q", "2022-06-30", "n54a"),
    ("10-K", "2022-12-31", "n54a"),
    ("10-Q", "2022-06-29", "no_periodic_filings"),
    ("10-Q", None, "no_periodic_filings"),
    ("10-K/A", "2022-12-31", "no_periodic_filings"),
])
def test_only_a_10q_or_10k_for_a_period_in_the_window_is_periodic(form, period, source):
    docs = {20: filer("Elector Inc", (form, "2023-03-01", period))}
    table, _ = build(n54a=[(20, "Elector", "2015-01-02")], docs=docs)
    assert list(table.source) == [source]


def test_build_universe_applies_an_override():
    table, _ = build(reg=[(10, "A", 2023), (11, "B", 2023)], docs={10: filer("A Inc"), 11: filer("B Inc")},
                     overrides={10: ("2022-12-31", "documented")})
    assert list(table.scope_note) == ["documented", ""]
    assert table.scope_end[0] == "2022-12-31" and pd.isna(table.scope_end[1])


def test_a_cik_without_submissions_is_a_row_not_a_crash():
    message = "404 Client Error: Not Found for url: https://data.sec.gov/x"
    table, asked = build(reg=[(10, "Missing", 2023), (11, "B", 2023)],
                         docs={10: http_error(404, message), 11: filer("B Inc")})
    assert asked == [10, 11]
    assert list(table.columns) == COLUMNS
    assert list(table.include) == [False, True]
    assert table.source[0] == "submissions_error: " + message[:40]
    assert table.loc[0, ["name", "n54a_date", "last_register", "n54c_dates", "scope_end", "scope_note"]].isna().all()


def test_the_columns_are_there_when_no_submissions_can_be_read():
    table, _ = build(reg=[(10, "Missing", 2023)], docs={10: http_error(404)})
    assert list(table.columns) == COLUMNS and len(table) == 1


@pytest.mark.parametrize("error", [requests.ConnectionError("down"), requests.Timeout("slow"), http_error(503)])
def test_a_failed_request_is_not_a_missing_registrant(error):
    with pytest.raises(type(error)):
        build(reg=[(10, "A", 2023), (11, "B", 2023)], docs={10: filer("A Inc"), 11: error})


def test_a_usage_error_is_not_a_missing_registrant():
    # without a User-Agent every request fails: stop, rather than write a table of errors
    with pytest.raises(UsageError):
        build(reg=[(10, "A", 2023)], docs={10: UsageError("set SEC_USER_AGENT")})
