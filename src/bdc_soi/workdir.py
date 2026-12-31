"""The working directory: raw downloads, submissions and outputs, all under one root."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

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
        """Raise UsageError for the first missing name: a file in out/, or "raw" for the raw/ directory."""
        for name in names:
            if name == "raw":
                if not self.raw.is_dir():
                    raise UsageError("raw/ is not there; run fetch first")
            elif not (self.out / name).is_file():
                raise UsageError(f"{name} is not there; run {STEP_FOR[name]} first")
