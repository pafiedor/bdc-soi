"""The package's tables against the baseline, built from the same raw files by the scripts it was ported from.

The comparison needs the local _ref/ and _baseline/ directories and some minutes: pytest -m slow tests/test_golden.py
"""
import shutil
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from bdc_soi.build import build
from bdc_soi.denominators import run
from bdc_soi.workdir import Workdir
from golden import frames_equal

REPO = Path(__file__).resolve().parents[1]
REF = REPO / "_ref"
BASELINE = REPO / "_baseline"
TEXT = {"acc": str, "fv_total_all": str, "aff_values": str}

needs_baseline = pytest.mark.skipif(not ((REF / "raw").is_dir() and BASELINE.is_dir()),
                                    reason="needs the local _ref/raw and _baseline")


# the comparison itself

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

@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A workdir built from the raw files of _ref, read through a symlink, and its fetch log and universe."""
    w = Workdir.at(tmp_path_factory.mktemp("golden"))
    w.raw.symlink_to(REF / "raw", target_is_directory=True)
    w.out.mkdir()
    for name in ("fetch_log_history.csv", "universe.csv"):
        shutil.copyfile(REF / "out" / name, w.out / name)
    run(w)
    build(w)
    return w


@pytest.mark.slow
@needs_baseline
@pytest.mark.parametrize("name", ["denominators_raw.csv", "denominators_history.csv"])
def test_denominators_equal_the_baseline(built, name):
    new, old = (pd.read_csv(d / name, dtype=TEXT) for d in (built.out, BASELINE))
    # by column name: the baseline's order of the candidate columns followed a set and changed from run to run
    assert sorted(new.columns) == sorted(old.columns)
    assert frames_equal(new[old.columns], old)


@pytest.mark.slow
@needs_baseline
@pytest.mark.parametrize("name", ["recon_history.csv", "recon_gap_panel.csv"])
def test_reconciliation_equals_the_baseline(built, name):
    new, old = (pd.read_csv(d / name, dtype=TEXT) for d in (built.out, BASELINE))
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
