"""The working directory: raw downloads, submissions and outputs, all under one root."""
from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import pandas as pd

T = TypeVar("T")

# the command that writes each file in out/ that a later step needs
STEP_FOR = {
    "fetch_log_history.csv": "fetch",
    "universe.csv": "universe",
    "denominators_history.csv": "denominators",
    "denominators_raw.csv": "denominators",
    "recon_history.csv": "build",
    "cover_tags_wide.csv": "listing",
    "listing_cover.csv": "listing",
    "listing_forms.csv": "listing",
}

# the command that fills each directory
STEP_FOR_DIR = {"raw": "fetch", "subm": "listing"}


class UsageError(Exception):
    """A one-line message about how the command was run; the command line exits with code 2."""


@dataclass(frozen=True)
class Workdir:
    root: Path

    @classmethod
    def at(cls, root: Path) -> Workdir:
        return cls(Path(root))

    @property
    def raw(self) -> Path:
        return self.root / "raw"

    @property
    def out(self) -> Path:
        return self.root / "out"

    @property
    def subm(self) -> Path:
        return self.root / "subm"

    def require(self, *names: str) -> None:
        """Raise UsageError for the first missing name: a file in out/, or "raw" or "subm" for the directory."""
        for name in names:
            if name in STEP_FOR_DIR:
                if not (self.root / name).is_dir():
                    raise UsageError(f"{name}/ is not there; run {STEP_FOR_DIR[name]} first")
            elif not (self.out / name).is_file():
                step = f"; run {STEP_FOR[name]} first" if name in STEP_FOR else ""
                raise UsageError(f"{name} is not there{step}")

    def relative(self, text: str) -> str:
        """text with the paths under the root written from the root, so that no message or table names where the
        workdir is on this computer."""
        for root in sorted({str(self.root.resolve()), str(self.root.absolute())}, key=len, reverse=True):
            text = text.replace(root + os.sep, "")
        if not self.root.is_absolute() and str(self.root) != ".":
            # only where a path starts: the name of a relative root can also be part of a URL
            text = re.sub(r"(?<![\w/.-])" + re.escape(str(self.root) + os.sep), "", text)
        return text


def read_table(path: Path, **options) -> pd.DataFrame:
    """pandas.read_csv, with a UsageError in place of a traceback for a file that is empty or not a table."""
    try:
        return pd.read_csv(path, **options)
    except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError):
        again = f"; run {STEP_FOR[path.name]} again" if path.name in STEP_FOR else ""
        raise UsageError(f"{path.name} cannot be read{again}") from None


def counted(items: Iterable[T], total: int, what: str, progress: Callable[[str], None] | None,
            every: int = 250) -> Iterator[T]:
    """The items unchanged, with a progress line after every so many of them and after the last."""
    t0 = time.time()
    for n, item in enumerate(items, 1):
        yield item
        if progress and (n % every == 0 or n == total):
            progress(f"{n}/{total} {what}, {time.time() - t0:.0f}s")
