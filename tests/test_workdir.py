"""The working directory: where files live, and which step to run when one is missing."""
import socket

import pytest

from bdc_soi.workdir import UsageError, Workdir


def test_directories_sit_under_the_root(tmp_path):
    w = Workdir.at(tmp_path)
    assert (w.raw, w.out, w.subm) == (tmp_path / "raw", tmp_path / "out", tmp_path / "subm")


@pytest.mark.parametrize("name,step", [
    ("fetch_log_history.csv", "fetch"),
    ("universe.csv", "universe"),
    ("denominators_history.csv", "denominators"),
    ("denominators_raw.csv", "denominators"),
    ("recon_history.csv", "build"),
    ("cover_tags_wide.csv", "listing"),
    ("listing_cover.csv", "listing"),
    ("listing_forms.csv", "listing"),
])
def test_require_names_the_step_to_run(tmp_path, name, step):
    with pytest.raises(UsageError, match=f"^{name} is not there; run {step} first$"):
        Workdir.at(tmp_path).require(name)


def test_require_says_to_fetch_when_raw_is_missing(tmp_path):
    with pytest.raises(UsageError, match="^raw/ is not there; run fetch first$"):
        Workdir.at(tmp_path).require("raw")


def test_require_says_to_run_listing_when_subm_is_missing(tmp_path):
    with pytest.raises(UsageError, match="^subm/ is not there; run listing first$"):
        Workdir.at(tmp_path).require("subm")


def test_require_passes_when_everything_is_there(tmp_path):
    w = Workdir.at(tmp_path)
    w.raw.mkdir()
    w.subm.mkdir()
    w.out.mkdir()
    (w.out / "universe.csv").write_text("cik\n")
    w.require("raw", "subm", "universe.csv")


def test_require_reports_the_first_missing_file(tmp_path):
    w = Workdir.at(tmp_path)
    w.out.mkdir()
    (w.out / "universe.csv").write_text("cik\n")
    with pytest.raises(UsageError, match="^recon_history.csv is not there; run build first$"):
        w.require("universe.csv", "recon_history.csv", "listing_forms.csv")


def test_require_reports_a_name_no_step_writes(tmp_path):
    with pytest.raises(UsageError, match="^other.csv is not there$"):
        Workdir.at(tmp_path).require("other.csv")


def test_a_test_cannot_open_a_connection():
    with socket.socket() as s, pytest.raises(pytest.fail.Exception, match="network connection"):
        s.connect(("127.0.0.1", 9))


def test_a_test_cannot_look_up_a_host():
    with pytest.raises(pytest.fail.Exception, match="network connection"):
        socket.create_connection(("localhost", 9))
