"""Small XBRL instances for tests, with the namespaces of real filings."""
from __future__ import annotations

import gzip
from pathlib import Path
from xml.sax.saxutils import escape

IDENTIFIER_AXIS = "us-gaap:InvestmentIdentifierAxis"
ROOT = ('<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        'xmlns:us-gaap="http://fasb.org/us-gaap/2023">')


def _context(ref: str, period: str, dims: list[tuple[str, str]]) -> str:
    members = "".join(f'<xbrldi:explicitMember dimension="{axis}">{escape(member)}</xbrldi:explicitMember>'
                      for axis, member in dims)
    segment = f"<xbrli:segment>{members}</xbrli:segment>" if members else ""
    return (f'<xbrli:context id="{ref}"><xbrli:entity>'
            f'<xbrli:identifier scheme="http://www.sec.gov/CIK">0000000007</xbrli:identifier>{segment}</xbrli:entity>'
            f"<xbrli:period><xbrli:instant>{period}</xbrli:instant></xbrli:period></xbrli:context>")


def _facts(ref: str, values: dict[str, str]) -> str:
    return "".join(f'<us-gaap:{concept} contextRef="{ref}">{escape(value)}</us-gaap:{concept}>'
                   for concept, value in values.items())


def instance(period: str, positions: list[tuple[str, dict[str, str]]], totals: dict[str, str] | None = None,
             extra_dims: list[tuple[str, str, dict[str, str]]] | None = None,
             others: list[tuple[list[tuple[str, str]], dict[str, str]]] | None = None) -> bytes:
    """An instance at one balance-sheet date.

    positions are (identifier, {concept: value}); totals are undimensioned facts of any concept;
    extra_dims are (identifier, second axis, {concept: value}), facts that carry two dimensions;
    others are ([(axis, member)], {concept: value}), facts on any axes.
    """
    groups = [([(IDENTIFIER_AXIS, name)], values) for name, values in positions]
    groups.append(([], totals or {}))
    groups += [([(IDENTIFIER_AXIS, name), (axis, "us-gaap:OtherMember")], values)
               for name, axis, values in extra_dims or []]
    groups += others or []
    contexts = "".join(_context(f"c{i}", period, dims) for i, (dims, _) in enumerate(groups))
    facts = "".join(_facts(f"c{i}", values) for i, (_, values) in enumerate(groups))
    return f"{ROOT}{contexts}{facts}</xbrli:xbrl>".encode()


def write(tmp_path: Path, name: str, body: bytes, gz: bool = False) -> Path:
    """Write body as name, or gzipped as name.gz, and return the file written."""
    path = tmp_path / (name + ".gz" if gz else name)
    path.write_bytes(gzip.compress(body) if gz else body)
    return path
