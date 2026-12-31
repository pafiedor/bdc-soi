"""The command line. Results go to stdout, progress and errors to stderr.

Exit codes: 0; 1 when a request failed or verify found an instance missing; 2 when the command cannot be run as given.
"""
from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

import pandas as pd
import requests

from bdc_soi import denominators, listing, manifest
from bdc_soi.build import build
from bdc_soi.coverage import coverage, read_block, replace_block, to_markdown
from bdc_soi.edgar import Client, user_agent
from bdc_soi.fetch import fetch_history, read_log
from bdc_soi.universe import WINDOW_START, build_universe, load_overrides, n54a_filers, registers
from bdc_soi.workdir import UsageError, Workdir, read_table


def _say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _error(line: str) -> None:
    _say(f"bdc-soi: {line}")


def _print_counts(statuses: pd.Series) -> None:
    for status, n in statuses.value_counts().items():
        print(f"  {status}: {n}")


def _coverage(w: Workdir) -> pd.DataFrame:
    w.require("recon_history.csv")
    return coverage(read_table(w.out / "recon_history.csv", dtype={"acc": str}))


# ---- the commands: each returns the exit code

def _universe(args: argparse.Namespace, w: Workdir) -> int:
    user_agent()  # before anything is written
    client = Client()
    reg = registers(client, w.out)
    crawl = w.out / "n54a_filers.csv"
    if args.refresh or not crawl.exists():
        _say("reading the N-54A filers from EDGAR full-text search")
        n54a_filers(client).to_csv(crawl, index=False)
    n54a = pd.read_csv(crawl)

    candidates = len(set(reg.CIK) | set(n54a.cik))
    asked = 0

    def submissions(cik: int) -> dict:
        nonlocal asked
        asked += 1
        if asked % 50 == 0:
            _say(f"{asked}/{candidates} candidates")
        return client.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()

    u = build_universe(reg, n54a, submissions, load_overrides())
    u.to_csv(w.out / "universe.csv", index=False)
    source = u.source.str.replace(r"^submissions_error.*", "submissions_error", regex=True)
    print(f"{len(u)} candidates, {u.include.sum()} included")
    _print_counts(u.include.map({True: "included, ", False: "left out, "}) + source)
    unread = (source == "submissions_error").sum()
    if unread:
        _say(f"the submissions of {unread} candidate(s) could not be read; they are left out, see out/universe.csv")
    return 0


def _fetch(args: argparse.Namespace, w: Workdir) -> int:
    w.require("universe.csv")
    user_agent()  # before anything is written
    universe = read_table(w.out / "universe.csv")
    included = set(universe[universe.include].cik)
    only = set(args.only) if args.only else None
    unknown = (only or set()) - included
    if unknown:
        raise UsageError(f"not included in universe.csv: {' '.join(map(str, sorted(unknown)))}")
    log, kept = fetch_history(Client(), universe, w, start=args.since, only=only, progress=_say)
    failed = log[log.cik.isin(only or included)].status.str.startswith(("error", "submissions error")).sum()
    if kept:
        _error(f"the submissions of {len(kept)} company(ies) could not be read; the log keeps their earlier rows; "
               "run fetch again to retry them")
    if failed:
        _error(f"{failed} row(s) of the log are failed requests; run fetch again to retry them")
    return 1 if failed or kept else 0


def _denominators(args: argparse.Namespace, w: Workdir) -> int:
    table = denominators.run(w, workers=args.workers, derive_only=args.derive_only, progress=_say)
    unread = table.parse_error.notna().sum() if "parse_error" in table else 0
    print(f"{len(table)} filings, {table.denom.notna().sum()} with a total, {unread} not readable")
    return 0


def _build(args: argparse.Namespace, w: Workdir) -> int:
    result = build(w, progress=_say)
    print(f"{result.filings} company-periods")
    for status in ("ok", "out_of_scope", "no_positions", "parse_errors"):
        print(f"  {status}: {getattr(result, status)}")
    print(f"{result.lines} lines kept that have a fair value")
    print(f"{sum(result.removed.values())} lines removed")
    for verdict, n in result.removed.items():
        print(f"  {verdict}: {n}")
    return 0


def _coverage_command(args: argparse.Namespace, w: Workdir) -> int:
    table = _coverage(w)
    if args.readme is not None:
        read_block(args.readme)  # a file that cannot take the table stops the command before it prints or writes
    print(to_markdown(table))
    table.to_csv(w.out / "coverage_by_quarter.csv", index=False)
    if args.readme is not None:
        replace_block(args.readme, to_markdown(table))
    return 0


def _listing(args: argparse.Namespace, w: Workdir) -> int:
    w.require("raw", "fetch_log_history.csv", "universe.csv")  # reading the cover pages takes minutes
    if listing.missing_submissions(w):
        user_agent()  # there will be requests: say now if they cannot be made, not after the cover pages
    listing.cover_tags(w, progress=_say)
    listing.cover(w)
    listing.fetch_submissions(Client(), w)
    listing.forms(w)
    table = listing.status(w, panel_end=args.panel_end)
    print(f"{len(table)} filings")
    _print_counts(table.status)
    print("cover pages")
    _print_counts(table.check)
    return 0


def _manifest(args: argparse.Namespace, w: Workdir) -> int:
    w.require("fetch_log_history.csv")
    if args.to.exists() and not args.to.is_dir():
        raise UsageError(f"{args.to} is not a directory")
    filings, quarters = manifest.filings(read_log(w)), _coverage(w)
    args.to.mkdir(parents=True, exist_ok=True)
    filings.to_csv(args.to / "filings.csv", index=False)
    quarters.to_csv(args.to / "coverage.csv", index=False)
    print(f"{len(filings)} filings of {filings.cik.nunique()} companies")
    _print_counts(filings.status)
    return 0


def _verify(args: argparse.Namespace, w: Workdir) -> int:
    if not args.manifest.is_file():
        raise UsageError(f"{args.manifest} is not there; run manifest first")
    try:
        filings = pd.read_csv(args.manifest, dtype={"accession": str})
    except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError):
        filings = pd.DataFrame()
    lacking = [c for c in manifest.COLUMNS if c not in filings]
    if lacking:
        raise UsageError(f"{args.manifest} is not a manifest: it has no column {', '.join(lacking)}")
    expected = (filings.status == "ok").sum()
    missing = manifest.missing(filings, w)
    for f in missing.itertuples():
        print(f"{f.cik} {f.accession} {f.form} {f.period} {f.name}")
    if len(missing):
        _error(f"{len(missing)} of {expected} instances of the manifest are missing")
        return 1
    print(f"all {expected} instances of the manifest are there")
    return 0


# ---- the parser

def _date(text: str) -> str:
    try:
        return str(datetime.date.fromisoformat(text))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a date, YYYY-MM-DD") from None


def _positive(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive integer")
    return int(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bdc-soi", description="Schedule-of-investments tables for US business development companies, from EDGAR.")
    parser.add_argument("--workdir", type=Path, default=Path("."), metavar="DIR",
                        help="holds raw/, subm/ and out/ (default: the current directory)")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, run, text: str) -> argparse.ArgumentParser:
        p = commands.add_parser(name, help=text, description=text)
        p.set_defaults(run=run)
        return p

    p = command("universe", _universe, "list the BDCs and the period each is in scope")
    p.add_argument("--refresh", action="store_true", help="search EDGAR for N-54A filers again")
    p = command("fetch", _fetch, "download the XBRL instances of their 10-Q and 10-K filings")
    p.add_argument("--since", type=_date, default=WINDOW_START, metavar="DATE",
                   help="earliest period end (default: %(default)s)")
    p.add_argument("--only", type=_positive, nargs="+", metavar="CIK", help="these companies only")
    p = command("denominators", _denominators, "choose the reported portfolio total of each filing")
    p.add_argument("--workers", type=_positive, metavar="N", help="processes (default: one per processor)")
    p.add_argument("--derive-only", action="store_true",
                   help="start from out/denominators_raw.csv instead of the instances")
    command("build", _build, "read and clean the positions and reconcile them with the totals")
    p = command("coverage", _coverage_command, "summarise the reconciliation by quarter")
    p.add_argument("--readme", type=Path, nargs="?", const=Path("README.md"), metavar="PATH",
                   help="also put the table between the coverage markers of this file (README.md if no path is given)")
    p = command("listing", _listing, "say for each filing whether the company was listed")
    p.add_argument("--panel-end", type=_date, metavar="DATE",
                   help="date that decides which tender programmes have stopped (default: the latest period end)")
    p = command("manifest", _manifest, "write the list of filings and the coverage table")
    p.add_argument("--to", type=Path, default=Path("manifest"), metavar="DIR", help="default: %(default)s/")
    p = command("verify", _verify, "check that the instances of a manifest are in the workdir")
    p.add_argument("--manifest", type=Path, default=Path("manifest/filings.csv"), metavar="PATH",
                   help="default: %(default)s")
    return parser


def _describe(e: requests.RequestException) -> str:
    """What failed, without the text of the error, which could quote the request's headers."""
    parts = [type(e).__name__]
    if e.response is not None:
        parts.append(f"status {e.response.status_code}")
    if e.request is not None and e.request.url:
        parts.append(e.request.url)
    return ", ".join(parts)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args, Workdir.at(args.workdir))
    except UsageError as e:
        _error(str(e))
        return 2
    except requests.RequestException as e:
        _error(f"request failed: {_describe(e)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
