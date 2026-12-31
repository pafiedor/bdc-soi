"""The publication audit must fail on the things it exists to catch."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "audit_public.sh"
pytestmark = pytest.mark.skipif(shutil.which("git") is None or shutil.which("sh") is None, reason="needs git and sh")

ADDRESS = "a.person@example.org"


def repo_with(tmp_path, name, text):
    """A git repository holding the audit script and one tracked file."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "tools").mkdir()
    shutil.copy(SCRIPT, tmp_path / "tools" / "audit_public.sh")
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")
    # -f and an empty global config: a personal ignore file must not keep the planted file out
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A", "-f"], check=True, env=env)
    return tmp_path


def run_audit(repo):
    return subprocess.run(["sh", "tools/audit_public.sh"], cwd=repo, capture_output=True, text=True)


def test_audit_fails_on_an_email_address(tmp_path):
    result = run_audit(repo_with(tmp_path, "x.py", f"UA = '{ADDRESS}'"))
    assert result.returncode != 0 and "email address" in result.stdout and "x.py:1:" in result.stdout


def test_audit_passes_on_a_clean_repo(tmp_path):
    result = run_audit(repo_with(tmp_path, "x.py", "print(1)"))
    assert result.returncode == 0 and "audit: clean (2 tracked files)" in result.stdout


@pytest.mark.parametrize("name", ["tests/test_audit.py"])
def test_files_that_may_hold_an_address(tmp_path, name):
    assert run_audit(repo_with(tmp_path, name, ADDRESS)).returncode == 0


@pytest.mark.parametrize("name", [
    "tests/test_other.py", "pyproject.toml", "LICENSE", "manifest/LICENSE",
    "docs/LICENSE.md", "a file.txt", "zażółć.txt",
])
def test_no_other_file_may_hold_an_address(tmp_path, name):
    assert run_audit(repo_with(tmp_path, name, ADDRESS)).returncode != 0


@pytest.mark.parametrize("text", ["p = '/Users/someone/x'", "p = '/home/someone/x'", "p = '/sessions/abc/x'"])
def test_audit_fails_on_a_local_path(tmp_path, text):
    result = run_audit(repo_with(tmp_path, "x.py", text))
    assert result.returncode != 0 and "local path" in result.stdout


@pytest.mark.parametrize("term", [
    "borrower_id", "facility_id", "track_id", "dispersion", "peer_dev", "incremental_test",
    "PREREG", "lead-lag", "nonaccrual", "html_maturity", "same-loan",
])
@pytest.mark.parametrize("casing", [str.lower, str.upper])
def test_audit_fails_on_an_out_of_scope_term(tmp_path, term, casing):
    result = run_audit(repo_with(tmp_path, "x.py", f"# {casing(term)}"))
    assert result.returncode != 0 and "out-of-scope term" in result.stdout


def test_audit_fails_on_a_browser_user_agent(tmp_path):
    result = run_audit(repo_with(tmp_path, "x.py", "UA = 'Mozilla/5.0'"))
    assert result.returncode != 0 and "browser User-Agent" in result.stdout


@pytest.mark.parametrize("name", ["a.parquet", "raw/a.xml", "a.gz", "subm/a.json", "A.JSON"])
def test_audit_fails_on_a_data_file(tmp_path, name):
    result = run_audit(repo_with(tmp_path, name, "x"))
    assert result.returncode != 0 and "data file tracked" in result.stdout


def test_a_data_file_may_be_a_test_fixture(tmp_path):
    assert run_audit(repo_with(tmp_path, "tests/data/a.xml", "x")).returncode == 0


@pytest.mark.parametrize("name", ["universe.csv", "out/a.CSV", "src/bdc_soi/a.csv"])
def test_audit_fails_on_a_stray_table(tmp_path, name):
    result = run_audit(repo_with(tmp_path, name, "a,b"))
    assert result.returncode != 0 and "table tracked outside" in result.stdout


@pytest.mark.parametrize("name", ["manifest/filings.csv", "src/bdc_soi/data/rules.csv", "tests/data/a.csv"])
def test_tables_that_are_shipped(tmp_path, name):
    assert run_audit(repo_with(tmp_path, name, "a,b")).returncode == 0


def test_audit_fails_on_a_file_over_1_mb(tmp_path):
    result = run_audit(repo_with(tmp_path, "big one.txt", "x" * 1_048_576))  # one byte over, with the newline
    assert result.returncode != 0 and "over 1 MB" in result.stdout


def test_audit_fails_when_nothing_is_tracked(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "tools").mkdir()
    shutil.copy(SCRIPT, tmp_path / "tools" / "audit_public.sh")
    assert run_audit(tmp_path).returncode != 0
