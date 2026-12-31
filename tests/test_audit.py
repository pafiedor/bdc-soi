"""The publication audit must fail on the things it exists to catch, in what a push would publish.

This file is audited like any other, so the planted values are written in two pieces, joined by plant().
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "tools" / "audit_public.sh"
pytestmark = pytest.mark.skipif(shutil.which("git") is None or shutil.which("sh") is None, reason="needs git and sh")


def plant(text):
    return text.replace("|", "")


ADDRESS = plant("a.person|@example.org")
NOREPLY = plant("1234+someone|@users.noreply.github.com")


def environment():
    """Nothing of the caller's git: under a hook GIT_DIR and GIT_INDEX_FILE name the real repository, and a personal
    configuration can ignore files, sign commits or run hooks."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Someone", "GIT_AUTHOR_EMAIL": NOREPLY,
        "GIT_COMMITTER_NAME": "Someone", "GIT_COMMITTER_EMAIL": NOREPLY}


def git(repo, *args, **env):
    subprocess.run(["git", "-C", str(repo), *args], check=True, env=environment() | env, capture_output=True)


def put(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text + "\n", encoding="utf-8")


def commit(repo, message="Add a file", **env):
    git(repo, "add", "-A", "-f")          # -f: .gitignore must not keep a planted file out
    git(repo, "commit", "-q", "--allow-empty", "-m", message, **env)


def repo_with(tmp_path, name=None, text="", message="Add a file", **env):
    """A git repository with one commit: the audit script and, if named, one more file."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    put(repo, "tools/audit_public.sh", SCRIPT.read_text())
    if name is not None:
        put(repo, name, text)
    commit(repo, message, **env)
    return repo


def run_audit(repo, cwd=None, timeout=120):
    return subprocess.run(["sh", str(repo / "tools" / "audit_public.sh")], cwd=cwd or repo, env=environment(),
                          capture_output=True, text=True, timeout=timeout)


def fails_with(result, label):
    return result.returncode != 0 and f"AUDIT: {label}" in result.stdout


# ---- the fixture itself

def test_the_scratch_repository_is_its_own_even_under_a_git_hook(tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    put(other, "keep.md", "kept")
    commit(other, "The only commit")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))           # what git sets while it runs a hook
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))

    repo = repo_with(tmp_path, "x.py", f"UA = '{ADDRESS}'")
    assert (repo / ".git").is_dir()
    assert fails_with(run_audit(repo), "email address")
    monkeypatch.undo()
    log = subprocess.run(["git", "-C", str(other), "log", "--format=%s", "--name-only"], env=environment(),
                         capture_output=True, text=True, check=True).stdout.split("\n")
    status = subprocess.run(["git", "-C", str(other), "status", "--porcelain"], env=environment(),
                            capture_output=True, text=True, check=True).stdout
    assert [line for line in log if line] == ["The only commit", "keep.md"] and status == ""


def test_audit_passes_on_a_clean_repo(tmp_path):
    result = run_audit(repo_with(tmp_path, "x.py", "print(1)"))
    assert result.returncode == 0 and result.stdout == "audit: clean (2 tracked files, 1 commits)\n"


# ---- addresses

def test_audit_fails_on_an_email_address(tmp_path):
    result = run_audit(repo_with(tmp_path, "x.py", f"UA = '{ADDRESS}'"))
    assert fails_with(result, "email address") and "x.py:1:" in result.stdout


@pytest.mark.parametrize("name", [
    "tests/test_audit.py", "tests/test_other.py", "pyproject.toml", "LICENSE", "manifest/LICENSE",
    "docs/LICENSE.md", "a file.md", "zażółć.md",
])
def test_no_file_but_the_audit_itself_may_hold_an_address(tmp_path, name):
    assert fails_with(run_audit(repo_with(tmp_path, name, ADDRESS)), "email address")


@pytest.mark.parametrize("text", [
    plant("jane|@uni"),                                    # a host without a dot
    plant("jane.doe|@v2.example.org"),
    plant("Jane Doe jane.doe at| uni dot edu"),
    plant("jane.doe (at)| uni (dot) edu"),
])
def test_audit_fails_on_an_address_in_another_form(tmp_path, text):
    assert fails_with(run_audit(repo_with(tmp_path, "x.md", text)), "email address")


def test_what_is_not_an_address(tmp_path):
    lines = ["      - uses: actions/checkout@v4", "      - uses: actions/setup-python@v5.1.0", "@pytest.mark.slow",
             "c = a @ b"]
    assert run_audit(repo_with(tmp_path, "x.py", "\n".join(lines))).returncode == 0


@pytest.mark.parametrize("text,fails", [
    (plant("ua = os.environ.get('SEC_USER_AGENT',| 'Jane Doe')"), True),
    (plant('ua = os.getenv("SEC_USER_AGENT",| "bdc-soi")'), True),
    ('ua = os.environ.get("SEC_USER_AGENT", "")', False),
    ('monkeypatch.setenv("SEC_USER_AGENT", value)', False),
])
def test_audit_fails_on_a_default_user_agent(tmp_path, text, fails):
    result = run_audit(repo_with(tmp_path, "x.py", text))
    assert fails_with(result, "default for SEC_USER_AGENT") if fails else result.returncode == 0


# ---- paths, terms, browsers

@pytest.mark.parametrize("text", [
    "p = '/|Users/someone/x'", "p = '/|home/someone/x'", "p = '/|sessions/abc/x'", "P = '~|/research/raw'",
    "see ~|/notes", "/|Volumes/disk/x", "/|private/x", "/var|/folders/x", "/|root/x", "/|mnt/c/x", "/|tmp/x",
    "C:|\\Users\\jane", "cd t|mv/explorations",
])
def test_audit_fails_on_a_local_path(tmp_path, text):
    result = run_audit(repo_with(tmp_path, "x.py", plant(text)))
    assert fails_with(result, "local path")


def test_what_is_not_a_local_path(tmp_path):
    text = "https://www.sec.gov/Archives/edgar/data/1/x.htm\nraw/2026-06-30/1_x_htm.xml\na = b ~ c / d\ntmvx = 1"
    assert run_audit(repo_with(tmp_path, "x.py", text)).returncode == 0


@pytest.mark.parametrize("term", [
    "borrower|_id", "facility|_id", "track|_id", "disper|sion", "peer|_dev", "incremental|_test",
    "PRE|REG", "lead|-lag", "lead|_lag", "non|accrual", "non|-accrual", "non|_accrual", "html|_maturity",
    "same|-loan", "same|_loan", "same| loan", "multi|dim", "borrower| match",
])
def test_audit_fails_on_an_out_of_scope_term_in_any_casing(tmp_path, term):
    result = run_audit(repo_with(tmp_path, "x.py", f"# {plant(term).lower()}\n# {plant(term).upper()}"))
    assert fails_with(result, "out-of-scope term") and "x.py:1:" in result.stdout and "x.py:2:" in result.stdout


def test_what_is_not_an_out_of_scope_term(tmp_path):
    text = "It does not match borrowers across filers.\nnon-traded funds\n" + plant("loans on non|-accrual status")
    result = run_audit(repo_with(tmp_path, "x.md", text))
    assert result.returncode != 0 and "x.md:3:" in result.stdout and "x.md:1:" not in result.stdout


@pytest.mark.parametrize("name", ["multi|dim.py", "src/borrower|_id.py", "docs/Same|_Loan.md"])
def test_audit_fails_on_an_out_of_scope_term_in_a_file_name(tmp_path, name):
    assert fails_with(run_audit(repo_with(tmp_path, plant(name), "x = 1")), "out-of-scope term in a file name")


@pytest.mark.parametrize("text", ["UA = 'Moz|illa/5.0'", "ua = 'moz|illa/5.0 (x11)'", "Apple|WebKit/537.36",
                                  "Chro|me/120.0 Saf|ari/537.36"])
def test_audit_fails_on_a_browser_user_agent(tmp_path, text):
    assert fails_with(run_audit(repo_with(tmp_path, "x.py", plant(text))), "browser User-Agent")


# ---- what is checked: the commit, not only the files as they are now

def test_an_address_that_is_committed_fails_though_the_file_no_longer_has_it(tmp_path):
    repo = repo_with(tmp_path, "x.py", f"UA = '{ADDRESS}'")
    put(repo, "x.py", "UA = None")                  # edited, not committed: a push still publishes the address
    result = run_audit(repo)
    assert fails_with(result, "email address") and "HEAD:x.py:1:" in result.stdout


@pytest.mark.parametrize("stage", [False, True])
def test_an_address_that_is_not_yet_committed_fails_too(tmp_path, stage):
    repo = repo_with(tmp_path, "x.py", "UA = None")
    put(repo, "x.py", f"UA = '{ADDRESS}'")
    put(repo, "y.py", f"UA = '{ADDRESS}'")
    if stage:
        git(repo, "add", "-A")
    result = run_audit(repo)
    assert fails_with(result, "email address, not committed") and "x.py:1:" in result.stdout
    assert ("y.py:1:" in result.stdout) == stage     # a file git does not know yet is not checked


def test_uncommitted_changes_that_are_clean_pass_and_are_counted(tmp_path):
    repo = repo_with(tmp_path, "x.py", "UA = None")
    put(repo, "x.py", "UA = 1")
    put(repo, "y.py", "UA = 2")
    git(repo, "add", "-A")
    result = run_audit(repo)
    assert result.returncode == 0
    assert result.stdout == "audit: clean (3 tracked files, 1 commits, and the changes not committed)\n"


def test_audit_covers_the_whole_repository_from_a_subdirectory(tmp_path):
    repo = repo_with(tmp_path, "x.py", f"UA = '{ADDRESS}'")
    (repo / "src").mkdir()
    assert fails_with(run_audit(repo, cwd=repo / "src"), "email address")
    assert fails_with(run_audit(repo, cwd=repo / "tools"), "email address")


def test_audit_fails_when_nothing_is_committed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    put(repo, "tools/audit_public.sh", SCRIPT.read_text())
    git(repo, "add", "-A")
    assert fails_with(run_audit(repo), "no commit")


def test_audit_fails_outside_a_repository(tmp_path):
    put(tmp_path, "tools/audit_public.sh", SCRIPT.read_text())
    assert fails_with(run_audit(tmp_path), "not in a git repository")


# ---- commit messages and identities

@pytest.mark.parametrize("message,label", [
    (f"Add a file\n\nSigned-off-by: A Person <{ADDRESS}>", "email address in a commit message"),
    (plant("Add a file\n\nCo-Authored-By: A Tool <noreply|@tool.example>"), "email address in a commit message"),
    (plant("Add a file\n\nCopied from /|Users/someone/work"), "local path in a commit message"),
    (plant("Add a file\n\nCopied from ~|/work/raw"), "local path in a commit message"),
    (plant("Add a file\n\nwithout the disper|sion tables"), "out-of-scope term in a commit message"),
    (plant("Add a file\n\nRE|F's table is not reproduced"), "label of the private scripts in a commit message"),
    (plant("Port RE|F"), "label of the private scripts in a commit message"),
])
def test_audit_fails_on_a_commit_message(tmp_path, message, label):
    repo = repo_with(tmp_path, "x.py", "x = 1", message=message)
    put(repo, "y.py", "y = 1")
    commit(repo, "Add another")              # the message of an earlier commit is published too
    result = run_audit(repo)
    assert fails_with(result, label)
    assert message.splitlines()[0] in result.stdout and "Add another" not in result.stdout


def test_what_is_not_a_label_in_a_commit_message(tmp_path):
    repo = repo_with(tmp_path, "x.py", "x = 1", message="Add a file\n\nPREFER the reference scripts; XREF and REFS")
    assert run_audit(repo).returncode == 0


@pytest.mark.parametrize("who", ["AUTHOR", "COMMITTER"])
def test_audit_fails_on_an_identity_that_is_not_a_noreply_address(tmp_path, who):
    repo = repo_with(tmp_path, "x.py", "x = 1", **{f"GIT_{who}_EMAIL": ADDRESS})
    result = run_audit(repo)
    assert fails_with(result, "author or committer address that is not a GitHub noreply address")
    assert who.lower() in result.stdout and ADDRESS not in result.stdout     # the log of a run is public too


def test_the_committer_of_a_merge_made_by_github_passes(tmp_path):
    repo = repo_with(tmp_path, "x.py", "x = 1", GIT_COMMITTER_EMAIL=plant("noreply|@github.com"))
    assert run_audit(repo).returncode == 0


def test_audit_fails_on_a_shallow_clone(tmp_path):
    repo = repo_with(tmp_path, "x.py", "x = 1")
    put(repo, "y.py", "y = 1")
    commit(repo, "Add another")
    git(tmp_path, "clone", "-q", "--depth", "1", repo.as_uri(), "shallow")
    result = run_audit(tmp_path / "shallow")
    assert fails_with(result, "shallow clone") and "fetch-depth: 0" in result.stdout


# ---- what kind of file

@pytest.mark.parametrize("name", [
    "a.parquet", "raw/a.xml", "a.gz", "subm/a.json", "A.JSON", "subm/1.jsonl", "positions.pkl", "data/positions.xlsx",
    "positions.tsv", "raw/filing.htm", "notes.txt", "tests/data/a.xml", "tests/positions.parquet", "Makefile",
    "universe.csv", "out/a.CSV", "src/bdc_soi/a.csv", "tests/data/a.csv", "manifest/old/filings.csv",
])
def test_audit_fails_on_a_kind_of_file_that_is_not_published(tmp_path, name):
    result = run_audit(repo_with(tmp_path, name, "x"))
    assert fails_with(result, "file of a kind that is not published") and name in result.stdout


@pytest.mark.parametrize("name", [
    "manifest/filings.csv", "src/bdc_soi/data/rules.csv", "src/bdc_soi/x.py", "README.md", "pyproject.toml",
    ".github/workflows/ci.yml", "tools/x.sh", "LICENSE", "manifest/LICENSE", ".gitignore",
])
def test_the_kinds_of_file_that_are_published(tmp_path, name):
    assert run_audit(repo_with(tmp_path, name, "a,b")).returncode == 0


@pytest.mark.parametrize("name", [
    "src/bdc_soi/__pycache__/cli.cpython-312.pyc", "src/bdc_soi.egg-info/PKG-INFO", "build/lib/bdc_soi/cli.py",
    "dist/bdc_soi-0.1.0.tar.gz", ".pytest_cache/README.md", ".ruff_cache/x.md", "docs/.DS_Store", "x.pyc",
])
def test_audit_fails_on_a_build_artefact(tmp_path, name):
    assert fails_with(run_audit(repo_with(tmp_path, name, "x")), "build artefact")


@pytest.mark.parametrize("body,read_as_text", [
    (b"contact\x00 " + ADDRESS.encode(), True),             # one NUL byte hides a file from a text search
    (("contact " + ADDRESS).encode("utf-16"), False),
    (bytes(range(256)) * 4, False),
])
def test_audit_fails_on_a_binary_file_and_still_searches_it(tmp_path, body, read_as_text):
    result = run_audit(repo_with(tmp_path, "x.md", body))
    assert fails_with(result, "binary file") and "x.md" in result.stdout
    assert fails_with(result, "email address") == read_as_text


def test_audit_fails_on_a_symbolic_link(tmp_path):
    repo = repo_with(tmp_path)
    (repo / "raw.md").symlink_to(tmp_path / "elsewhere")
    commit(repo)
    result = run_audit(repo)
    assert fails_with(result, "symbolic link") and "raw.md" in result.stdout


def short_lines(size):
    """Text of up to 1 MB in lines of 64 characters. One line of that length can take a regex library for ever."""
    return (("x" * 63 + "\n") * 16_384)[:size]


@pytest.mark.parametrize("committed", [True, False])
def test_audit_fails_on_a_file_over_1_mb(tmp_path, committed):
    repo = repo_with(tmp_path)
    put(repo, "big one.md", short_lines(1_048_576))       # one byte over, with the newline
    git(repo, "add", "-A")
    if committed:
        commit(repo)
    result = run_audit(repo)
    assert fails_with(result, "file over 1 MB") and "big one.md" in result.stdout


def test_a_file_of_1_mb_passes(tmp_path):
    assert run_audit(repo_with(tmp_path, "big one.md", short_lines(1_048_575))).returncode == 0


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("name", ["big one.md", "docs/big [1]*.md"])
def test_a_file_over_1_mb_is_reported_and_its_contents_are_not_searched(tmp_path, name, committed):
    repo = repo_with(tmp_path, "docs/big 1.md", ADDRESS)       # the name of the large file is not taken as a pattern
    put(repo, name, "x" * 1_048_576 + ADDRESS)                 # all on one line
    git(repo, "add", "-A")
    if committed:
        commit(repo)
    result = run_audit(repo, timeout=10)
    assert fails_with(result, "file over 1 MB, contents not searched") and name in result.stdout
    assert fails_with(result, "email address") and "docs/big 1.md:1:" in result.stdout
    assert ADDRESS not in result.stdout.replace(f"docs/big 1.md:1:{ADDRESS}", "")


# ---- this repository

def test_build_artefacts_are_ignored():
    ignored = (REPO / ".gitignore").read_text().split()
    for entry in ("__pycache__/", "*.egg-info/", "build/", "dist/", ".pytest_cache/", ".ruff_cache/"):
        assert entry in ignored


def test_ci_fetches_the_whole_history_for_the_audit():
    assert "fetch-depth: 0" in (REPO / ".github" / "workflows" / "ci.yml").read_text()


def test_a_run_that_hangs_ends_and_names_the_test():
    assert "timeout-minutes: 15" in (REPO / ".github" / "workflows" / "ci.yml").read_text()
    assert "faulthandler_timeout = 300" in (REPO / "pyproject.toml").read_text()
