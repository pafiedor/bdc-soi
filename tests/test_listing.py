"""Listing status: cover-page tags, submissions and the rules on top of them. The client is fake."""
import json

import pandas as pd
import pytest

from bdc_soi.listing import cover, cover_tags, fetch_submissions, forms, missing_submissions, status
from bdc_soi.workdir import UsageError, Workdir
from fixtures import write

DEI = "http://xbrl.sec.gov/dei/2023"
LISTED_2024 = 1737924      # listing_dates.csv: listed on 2024-01-24
DELISTED_2023 = 1495584    # listing_dates.csv: delisted on 2023-10-17
OVERRIDDEN_IN = 2061670    # nav_overrides.csv: a programme, whatever the tenders
OVERRIDDEN_OUT = 1825248   # nav_overrides.csv: not a programme, whatever the tenders


@pytest.fixture
def workdir(tmp_path):
    w = Workdir.at(tmp_path)
    w.raw.mkdir()
    w.out.mkdir()
    return w


def read(workdir, name):
    return pd.read_csv(workdir.out / name)


# ---- cover pages

COMMON = {"Security12bTitle": "Common Stock, par value $0.001", "TradingSymbol": "AAA", "SecurityExchangeName": "NYSE"}
NOTE = {"Security12bTitle": "6.00% Notes due 2028", "TradingSymbol": "AAAZ", "SecurityExchangeName": "NYSE"}


def cover_page(*contexts):
    """An instance with only cover-page tags: one dict of tag -> text per context."""
    facts = "".join(f'<dei:{tag} contextRef="c{i}">{text}</dei:{tag}>'
                    for i, tags in enumerate(contexts) for tag, text in tags.items())
    return f'<x xmlns:dei="{DEI}" xmlns:o="http://other"><o:TradingSymbol>NO</o:TradingSymbol>{facts}</x>'.encode()


def log(workdir, *names, status="ok"):
    """A fetch log with one filing per instance name, companies numbered from 1."""
    pd.DataFrame([dict(cik=i, name=f"Fund {i}", form="10-Q", acc=f"00000000012300000{i}", filed="2023-05-10",
                       period="2023-03-31", status=status, instance=f"raw/{name}")
                  for i, name in enumerate(names, 1)]).to_csv(workdir.out / "fetch_log_history.csv", index=False)


def covers(workdir, *pages):
    """The listing_cover rows of one filing per page."""
    names = [f"{i}_htm.xml" for i in range(1, len(pages) + 1)]
    for name, page in zip(names, pages, strict=True):
        write(workdir.raw, name, page)
    log(workdir, *names)
    cover_tags(workdir)
    cover(workdir)
    return read(workdir, "listing_cover.csv").set_index("cik")


def test_common_stock_with_an_exchange_is_listed(workdir):
    row = covers(workdir, cover_page(COMMON)).loc[1]
    assert (row.cover, row.ticker, row.exch, row.note_listed) == ("listed", "AAA", "NYSE", False)


def test_a_listed_note_does_not_make_the_common_stock_listed(workdir):
    c = covers(workdir, cover_page(NOTE), cover_page(COMMON, NOTE))
    assert (c.cover[1], c.note_listed[1]) == ("not_listed", True)
    assert pd.isna(c.ticker[1])
    assert (c.cover[2], c.note_listed[2], c.ticker[2]) == ("listed", True, "AAA")


def test_the_no_trading_symbol_flag_overrides_a_stale_exchange_tag(workdir):
    c = covers(workdir, cover_page(COMMON | {"NoTradingSymbolFlag": "true"}), cover_page(COMMON))
    assert c.cover.tolist() == ["not_listed", "listed"]


def test_a_filing_without_cover_tags_says_so(workdir):
    c = covers(workdir, cover_page(COMMON), cover_page())
    assert c.cover.tolist() == ["listed", "no_dei_tags"]


def test_cover_tags_are_read_once_and_again_on_request(workdir):
    write(workdir.raw, "1_htm.xml", cover_page(COMMON))
    log(workdir, "1_htm.xml", "2_htm.xml")
    assert cover_tags(workdir).TradingSymbol.tolist() == ["AAA"]

    write(workdir.raw, "1_htm.xml", cover_page(COMMON | {"TradingSymbol": "BBB"}))
    write(workdir.raw, "2_htm.xml", cover_page(COMMON | {"TradingSymbol": "CCC"}))
    assert cover_tags(workdir).TradingSymbol.tolist() == ["AAA", "CCC"]
    assert cover_tags(workdir, all_instances=True).TradingSymbol.tolist() == ["BBB", "CCC"]
    assert read(workdir, "cover_tags_wide.csv").TradingSymbol.tolist() == ["BBB", "CCC"]


def test_an_instance_gzipped_after_the_fetch_is_found_and_not_read_twice(workdir):
    write(workdir.raw, "1_htm.xml", cover_page(COMMON), gz=True)
    log(workdir, "1_htm.xml")
    for _ in range(2):
        wide = cover_tags(workdir)
        assert wide.instance.tolist() == ["raw/1_htm.xml.gz"]
        assert (wide.cik.tolist(), wide.period.tolist()) == ([1], ["2023-03-31"])
        assert len(read(workdir, "cover_tags_raw.csv")) == 3
    cover(workdir)
    assert read(workdir, "listing_cover.csv").cover.tolist() == ["listed"]


def test_an_instance_that_is_not_well_formed_is_skipped_and_the_others_are_kept(workdir):
    whole = cover_page(COMMON)
    write(workdir.raw, "1_htm.xml", whole[:-10])       # cut short after its cover tags
    write(workdir.raw, "2_htm.xml", whole)
    write(workdir.raw, "3_htm.xml", b"")
    write(workdir.raw, "4_htm.xml", whole, gz=True)
    (workdir.raw / "4_htm.xml.gz").write_bytes((workdir.raw / "4_htm.xml.gz").read_bytes()[:-12])
    log(workdir, "1_htm.xml", "2_htm.xml", "3_htm.xml", "4_htm.xml")
    lines = []
    wide = cover_tags(workdir, progress=lines.append)
    assert wide.instance.tolist() == ["raw/2_htm.xml"]
    assert [line for line in lines if "skipped" in line] == [
        "raw/1_htm.xml is skipped, it is not well-formed: XMLSyntaxError",
        "raw/3_htm.xml is skipped, it is not well-formed: XMLSyntaxError",
        "raw/4_htm.xml.gz is skipped, it is not well-formed: EOFError"]
    assert set(read(workdir, "cover_tags_raw.csv").instance) == {"raw/2_htm.xml"}
    assert cover(workdir).cover.tolist() == ["no_dei_tags", "listed", "no_dei_tags", "no_dei_tags"]

    write(workdir.raw, "1_htm.xml", whole)             # fetched again: a later run reads it
    assert cover_tags(workdir).instance.tolist() == ["raw/1_htm.xml", "raw/2_htm.xml"]


@pytest.mark.parametrize("status", ["no inline XBRL instance", "error: down"])
def test_a_log_without_a_fetched_filing_is_a_usage_error(workdir, status):
    pd.DataFrame([dict(cik=1, name="Fund 1", form="10-Q", acc="1", filed="2023-05-10", period="2023-03-31",
                       status=status, instance=None)]).to_csv(workdir.out / "fetch_log_history.csv", index=False)
    with pytest.raises(UsageError, match="^fetch_log_history.csv has no fetched filing; run fetch again$"):
        cover_tags(workdir)
    assert not (workdir.out / "cover_tags_raw.csv").exists()


# ---- submissions

class Client:
    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def get(self, url):
        self.asked.append(url)
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return type("Response", (), {"json": lambda self: page})()


def block(*rows):
    keys = ["form", "filingDate", "accessionNumber", "items", "primaryDocDescription"]
    return {k: [r[i] for r in rows] for i, k in enumerate(keys)}


SUBMISSIONS = "https://data.sec.gov/submissions/"
RECENT = {"name": "Seven", "tickers": ["SVN"], "exchanges": [None],
          "formerNames": [{"name": "Six"}, {"name": "Five"}],
          "filings": {"recent": block(("8-K", "2026-01-02", "a-1", "2.02", ""), ("10-K", "2026-01-01", "a-2", "", "")),
                      "files": [{"name": "older.json"}]}}
OLDER = block(("424B9", "2020-01-02", "a-3", "", "SUPPLEMENT"), ("SC TO-I", "2020-01-01", "a-4", "", "OFFER"))


def universe(workdir, *ciks):
    pd.DataFrame([dict(cik=c, name=f"Fund {c}", source="register", include=True) for c in ciks]
                 + [dict(cik=99, name="Out", source="n54a", include=False)]
                 ).to_csv(workdir.out / "universe.csv", index=False)


def test_submissions_are_fetched_with_their_older_pages_and_only_once(workdir):
    universe(workdir, 7)
    client = Client({SUBMISSIONS + "CIK0000000007.json": RECENT, SUBMISSIONS + "older.json": OLDER})
    fetch_submissions(client, workdir)
    fetch_submissions(client, workdir)
    assert client.asked == [SUBMISSIONS + "CIK0000000007.json", SUBMISSIONS + "older.json"]
    assert [p.name for p in workdir.subm.iterdir()] == ["7.json"]
    assert json.loads((workdir.subm / "7.json").read_text()) == RECENT | {"_older": [OLDER]}


def test_an_interrupted_write_leaves_no_submissions_file(workdir, monkeypatch):
    universe(workdir, 7)
    client = Client({SUBMISSIONS + "CIK0000000007.json": RECENT, SUBMISSIONS + "older.json": OLDER})

    def interrupted(data, fh):
        fh.write('{"name": ')
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(json, "dump", interrupted)
        with pytest.raises(KeyboardInterrupt):
            fetch_submissions(client, workdir)
    assert not (workdir.subm / "7.json").exists()
    forms(workdir)  # what is left behind is not read as submissions
    assert len(read(workdir, "listing_meta.csv")) == 0

    fetch_submissions(client, workdir)
    assert [p.name for p in workdir.subm.iterdir()] == ["7.json"]


def test_forms_keeps_the_listing_forms_of_all_pages_in_cik_order(workdir):
    workdir.subm.mkdir()
    ten = {"name": "Ten", "_older": [], "filings": {"recent": block(("25-NSE", "2023-01-01", "b-1", "", ""))}}
    (workdir.subm / "10.json").write_text(json.dumps(ten))
    (workdir.subm / "7.json").write_text(json.dumps(RECENT | {"_older": [OLDER]}))
    forms(workdir)
    f = read(workdir, "listing_forms.csv")
    assert list(f.columns) == ["cik", "form", "filed", "acc", "items", "doc"]
    assert list(zip(f.cik, f.form, strict=True)) == [(7, "8-K"), (7, "424B9"), (7, "SC TO-I"), (10, "25-NSE")]
    meta = read(workdir, "listing_meta.csv")
    assert meta.cik.tolist() == [7, 10]
    assert meta.loc[0, ["name_now", "tickers", "former"]].tolist() == ["Seven", "SVN", "Six;Five"]


# ---- status

def evidence(workdir, filings, tenders=()):
    """The inputs of status(): (cik, period, filed, cover) per filing and (cik, filed) per tender offer."""
    universe(workdir, *dict.fromkeys(f[0] for f in filings))
    pd.DataFrame([dict(cik=c, name=f"Fund {c}", form="10-Q", filed=filed, period=period, acc=f"a{i}", cover=cov,
                       ticker=None, exch=None) for i, (c, period, filed, cov) in enumerate(filings)]
                 ).to_csv(workdir.out / "listing_cover.csv", index=False)
    pd.DataFrame([dict(cik=c, form="SC TO-I", filed=filed, acc="t", items="", doc="") for c, filed in tenders],
                 columns=["cik", "form", "filed", "acc", "items", "doc"]
                 ).to_csv(workdir.out / "listing_forms.csv", index=False)


def test_a_listing_between_period_end_and_filing_is_a_lag_not_a_conflict(workdir):
    evidence(workdir, [(LISTED_2024, "2023-09-30", "2023-11-10", "not_listed"),
                       (LISTED_2024, "2023-12-31", "2024-03-01", "listed"),
                       (LISTED_2024, "2023-12-31", "2024-01-10", "listed"),
                       (LISTED_2024, "2024-03-31", "2024-05-10", "listed"),
                       (LISTED_2024, "2024-06-30", "2024-08-10", "no_dei_tags")])
    st = status(workdir)
    assert st.status.tolist() == ["nontraded_other", "nontraded_other", "nontraded_other", "listed", "listed"]
    assert st.check.tolist() == ["agree", "expected_lag", "CONFLICT", "agree", "no_cover_tags"]
    entity = read(workdir, "listing_entities.csv").set_index("cik").loc[LISTED_2024]
    assert (entity.list_date, entity.n_cover_conflicts) == ("2024-01-24", 1)


def test_a_company_trades_otc_from_its_delisting(workdir):
    evidence(workdir, [(DELISTED_2023, "2023-06-30", "2023-08-10", "listed"),
                       (DELISTED_2023, "2023-09-30", "2023-11-10", "not_listed"),
                       (DELISTED_2023, "2023-12-31", "2024-03-01", "not_listed")])
    st = status(workdir)
    assert st.status.tolist() == ["listed", "listed", "otc"]
    assert st.check.tolist() == ["agree", "expected_lag", "agree"]


def test_the_company_with_only_its_notes_listed_is_never_listed(workdir):
    evidence(workdir, [(1577134, "2022-06-30", "2022-08-10", "listed")])
    assert status(workdir).status.tolist() == ["nontraded_other"]


QUARTERLY = ["2026-01-05", "2026-04-05", "2026-06-05"]


def test_three_tenders_since_2021_make_a_nav_programme(workdir):
    ends = [(c, "2026-06-30", "2026-08-10", "not_listed") for c in (1, 2, 3)]
    evidence(workdir, ends, [(1, d) for d in QUARTERLY] + [(2, d) for d in QUARTERLY[:2]]
             + [(3, d) for d in ["2020-12-31", *QUARTERLY[:2]]])
    assert status(workdir).status.tolist() == ["nontraded_nav", "nontraded_other", "nontraded_other"]


def test_an_override_switches_a_nav_programme_either_way(workdir):
    ends = [(c, "2026-06-30", "2026-08-10", "not_listed") for c in (OVERRIDDEN_IN, OVERRIDDEN_OUT)]
    evidence(workdir, ends, [(OVERRIDDEN_OUT, d) for d in QUARTERLY])
    assert status(workdir).status.tolist() == ["nontraded_nav", "nontraded_other"]


def test_the_words_in_an_override_set_the_confidence(workdir):
    low = 2043759
    evidence(workdir, [(c, "2026-06-30", "2026-08-10", "not_listed") for c in (1, OVERRIDDEN_IN, OVERRIDDEN_OUT, low)])
    status(workdir)
    e = read(workdir, "listing_entities.csv").set_index("cik").confidence
    assert e[[1, OVERRIDDEN_IN, OVERRIDDEN_OUT, low]].tolist() == ["high", "high", "moderate", "low"]


def test_a_programme_ends_when_the_tenders_stopped_long_before_the_panel_end(workdir):
    evidence(workdir, [(1, "2024-06-30", "2024-08-10", "not_listed"), (1, "2025-03-31", "2025-05-10", "not_listed")],
             [(1, d) for d in ("2024-01-05", "2024-04-05", "2024-07-05")])
    assert status(workdir, panel_end="2026-06-30").status.tolist() == ["nontraded_nav", "nontraded_other"]
    # by default the panel ends with the latest period, here less than nine months after the last tender
    assert status(workdir).status.tolist() == ["nontraded_nav", "nontraded_nav"]


def test_the_flag_has_one_row_per_company_and_period(workdir):
    evidence(workdir, [(1, "2026-06-30", "2026-08-10", "not_listed"), (1, "2026-06-30", "2026-09-10", "not_listed"),
                       (1, "2026-03-31", "2026-05-10", "not_listed")])
    assert len(status(workdir)) == 3
    flag = read(workdir, "listing_flag.csv")
    assert list(flag.columns) == ["cik", "name", "period", "status"]
    assert flag.period.tolist() == ["2026-06-30", "2026-03-31"]


def test_a_submissions_file_that_is_cut_short_is_named(workdir):
    workdir.subm.mkdir()
    (workdir.subm / "7.json").write_text('{"name": ')
    with pytest.raises(UsageError, match="^subm/7.json cannot be read; delete it and run listing again$"):
        forms(workdir)


def test_missing_submissions_are_those_of_included_companies_without_a_file(workdir):
    universe(workdir, 7, 8)
    assert missing_submissions(workdir) == [7, 8]
    workdir.subm.mkdir()
    (workdir.subm / "7.json").write_text("{}")
    assert missing_submissions(workdir) == [8]


# ---- a step that is run too early

@pytest.mark.parametrize("step,missing", [
    (cover_tags, "fetch_log_history.csv is not there; run fetch first"),
    (cover, "cover_tags_wide.csv is not there; run listing first"),
    (lambda w: fetch_submissions(Client({}), w), "universe.csv is not there; run universe first"),
    (forms, "subm/ is not there; run listing first"),
    (status, "universe.csv is not there; run universe first"),
])
def test_a_missing_input_names_the_step_to_run(workdir, step, missing):
    with pytest.raises(UsageError, match=f"^{missing}$"):
        step(workdir)
