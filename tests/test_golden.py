"""The package's tables against the baseline, built from the same raw files by the scripts it was ported from.

The comparison needs the local _ref/ and _baseline/ directories and some minutes: pytest -m slow tests/test_golden.py
"""
import runpy
import shutil
from importlib.resources import files
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from bdc_soi.build import build
from bdc_soi.denominators import run
from bdc_soi.families import family
from bdc_soi.listing import cover, cover_tags, forms, status
from bdc_soi.workdir import Workdir
from golden import frames_equal

REPO = Path(__file__).resolve().parents[1]
REF = REPO / "_ref"
BASELINE = REPO / "_baseline"
TEXT = {"acc": str, "fv_total_all": str, "aff_values": str}


def table(path):
    """A CSV table in which only an empty cell is missing: the texts "None" and "N/A", which cover pages hold, are
    kept as text, so that a table with one of them is not equal to a table with an empty cell in its place."""
    return pd.read_csv(path, dtype=TEXT, keep_default_na=False, na_values=[""])

needs_baseline = pytest.mark.skipif(not ((REF / "raw").is_dir() and BASELINE.is_dir()),
                                    reason="needs the local _ref/raw and _baseline")


# the comparison itself

def test_only_an_empty_cell_is_read_as_missing(tmp_path):
    (tmp_path / "a.csv").write_text("tag,value\nTradingSymbol,None\nTradingSymbol,N/A\nTradingSymbol,\n")
    (tmp_path / "b.csv").write_text("tag,value\nTradingSymbol,\nTradingSymbol,N/A\nTradingSymbol,\n")
    a, b = table(tmp_path / "a.csv"), table(tmp_path / "b.csv")
    assert a.value.tolist()[:2] == ["None", "N/A"] and a.value.isna().tolist() == [False, False, True]
    assert not frames_equal(a, b)


TABLE = pd.DataFrame({"cik": [1, 2, 3], "name": ["a", None, "c"], "v": [1.0, None, 0.3]})


def test_a_table_equals_itself_and_a_rounding_of_its_floats():
    assert frames_equal(TABLE, TABLE.copy())
    assert frames_equal(TABLE, TABLE.assign(v=[1.0 + 1e-13, None, 0.1 + 0.2]))


@pytest.mark.parametrize("other,said", [
    (TABLE.assign(v=[1.0, None, 0.3 + 1e-9]), "v: 1 cells differ"),
    (TABLE.assign(v=[1.0, 0.0, 0.3]), "v: 1 cells differ"),
    (TABLE.assign(name=["a", "", "c"]), "name: 1 cells differ"),
    (TABLE.assign(cik=[1, 2, 4]), "cik: 1 cells differ"),
    (TABLE.assign(cik=[1.0, 2.0, 3.0]), "dtypes differ"),
    (TABLE[["name", "cik", "v"]], "columns differ"),
    (TABLE.head(2), "row counts differ"),
    (TABLE.set_axis([0, 1, 5]), "index differs"),
])
def test_a_difference_is_found_and_printed(other, said, capsys):
    assert not frames_equal(TABLE, other)
    assert said in capsys.readouterr().out


# the tables

def seeded(root):
    """A workdir with the raw files of _ref, read through a symlink, and its fetch log and universe."""
    w = Workdir.at(root)
    w.raw.symlink_to(REF / "raw", target_is_directory=True)
    w.out.mkdir()
    for name in ("fetch_log_history.csv", "universe.csv"):
        shutil.copyfile(REF / "out" / name, w.out / name)
    return w


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    w = seeded(tmp_path_factory.mktemp("golden"))
    run(w)
    build(w)
    return w


@pytest.fixture(scope="module")
def listed(tmp_path_factory):
    w = seeded(tmp_path_factory.mktemp("golden_listing"))
    shutil.copytree(REF / "subm", w.subm)
    cover_tags(w, all_instances=True)
    cover(w)
    forms(w)
    status(w, panel_end="2026-06-30")
    return w


@pytest.mark.slow
@needs_baseline
@pytest.mark.parametrize("name", ["denominators_raw.csv", "denominators_history.csv"])
def test_denominators_equal_the_baseline(built, name):
    new, old = (table(d / name) for d in (built.out, BASELINE))
    # by column name: the baseline's order of the candidate columns followed a set and changed from run to run
    assert sorted(new.columns) == sorted(old.columns)
    assert frames_equal(new[old.columns], old)


@pytest.mark.slow
@needs_baseline
@pytest.mark.parametrize("name", ["recon_history.csv", "recon_gap_panel.csv"])
def test_reconciliation_equals_the_baseline(built, name):
    new, old = (table(d / name) for d in (built.out, BASELINE))
    assert frames_equal(new, old)


@pytest.mark.slow
@needs_baseline
@pytest.mark.parametrize("name", ["positions", "facts_long"])
def test_yearly_files_equal_the_baseline(built, name):
    files = sorted(p.name for p in (BASELINE / name).iterdir())
    assert files and sorted(p.name for p in (built.out / name).iterdir()) == files
    for file in files:
        new, old = built.out / name / file, BASELINE / name / file
        assert pq.read_schema(new).equals(pq.read_schema(old)), file
        assert frames_equal(pd.read_parquet(new), pd.read_parquet(old)), file


@pytest.mark.slow
@needs_baseline
@pytest.mark.parametrize("name", ["cover_tags_raw.csv", "cover_tags_wide.csv", "listing_cover.csv",
                                  "listing_status.csv", "listing_entities.csv", "listing_flag.csv"])
def test_listing_equals_the_baseline(listed, name):
    new, old = (table(d / name) for d in (listed.out, BASELINE))
    assert frames_equal(new, old)


@pytest.mark.slow
@needs_baseline
@pytest.mark.parametrize("name", ["listing_forms.csv", "listing_meta.csv"])
def test_submissions_tables_equal_the_baseline_in_any_row_order(listed, name):
    # the baseline's rows follow the order in which the file system listed subm/
    new, old = (table(d / name) for d in (listed.out, BASELINE))
    assert frames_equal(*(t.sort_values(list(t.columns), ignore_index=True) for t in (new, old)))


@pytest.mark.slow
@needs_baseline
def test_families_equal_the_reference():
    ref = runpy.run_path(str(REF / "src" / "managers.py"))  # leaves no __pycache__ in _ref
    with (files("bdc_soi") / "data" / "families.csv").open(encoding="utf-8") as fh:
        patterns = pd.read_csv(fh)
    assert list(patterns.itertuples(index=False, name=None)) == ref["FAMILIES"]
    names = pd.read_csv(BASELINE / "universe.csv").name
    assert [family(n) for n in names] == [ref["family"](n) for n in names]
