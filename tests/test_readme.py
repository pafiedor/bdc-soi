"""The README agrees with the command line, the rules and the shipped manifest."""
import re
import shlex
from pathlib import Path

import pandas as pd
import pytest

from bdc_soi.cli import build_parser
from bdc_soi.coverage import to_markdown
from bdc_soi.subtotals import FILER_RULES, RULES
from bdc_soi.universe import load_overrides

REPO = Path(__file__).resolve().parents[1]
README = (REPO / "README.md").read_text(encoding="utf-8")
COMMANDS = [line for block in re.findall(r"^```\w*\n(.*?)^```", README, flags=re.M | re.S)
            for line in block.splitlines() if line.startswith("bdc-soi")]


@pytest.mark.parametrize("line", COMMANDS)
def test_every_example_parses(line):
    build_parser().parse_args(shlex.split(line, comments=True)[1:])


def test_every_command_has_an_example():
    shown = {build_parser().parse_args(shlex.split(line, comments=True)[1:]).command for line in COMMANDS}
    assert shown == {"universe", "fetch", "denominators", "build", "coverage", "listing", "manifest", "verify"}


def test_the_coverage_block_is_the_table_of_the_manifest():
    block = README.split("<!-- coverage:start -->\n")[1].split("\n<!-- coverage:end -->")[0]
    assert block == to_markdown(pd.read_csv(REPO / "manifest" / "coverage.csv"))


def test_the_manifest_sentence_counts_the_filings_of_the_manifest():
    said = re.search(r"lists the (\d+) filings, by (\d+) companies, behind the reference build: (\d+) have an inline "
                     r"XBRL instance and (\d+) do not", " ".join(README.split()))
    filings = pd.read_csv(REPO / "manifest" / "filings.csv", dtype={"accession": str})
    ok = int((filings.status == "ok").sum())
    assert [int(n) for n in said.groups()] == [len(filings), filings.cik.nunique(), ok, len(filings) - ok]


def test_the_manifest_holds_no_error_text():
    # the text of an error could name a local file; the shipped list has only these two statuses
    filings = pd.read_csv(REPO / "manifest" / "filings.csv", dtype=str)
    assert set(filings.status) == {"ok", "no inline XBRL instance"}


def test_every_file_that_universe_writes_is_in_the_table():
    row = next(line for line in README.splitlines() if line.startswith("| `universe` |"))
    for name in ("out/universe.csv", "out/registers/", "out/bdc_universe_2022_2026.csv", "out/n54a_filers.csv"):
        assert f"`{name}`" in row


def test_every_verdict_is_described():
    rules = [name for name, _ in RULES] + [name for rs in FILER_RULES.values() for name, _ in rs]
    for verdict in ["cash", "JV look-through", "issuer subtotal", "duplicate line", *rules]:
        assert f"| `{verdict}` |" in README, verdict


def test_both_scope_overrides_are_named():
    for cik in load_overrides():
        assert str(cik) in README
