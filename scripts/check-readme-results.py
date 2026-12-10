#!/usr/bin/env python3
"""Fails when a results table in README.md (or another document in DOCUMENTS) disagrees with the generated report
it cites. Reports are kept locally (evals/results is not committed), so a table whose report is not present, as in
CI, is skipped.

Each README results table is preceded by `<!-- results: <report path> -->`, or `<!-- results: <path>#<n> -->` for
the report's n-th table (1-based; multi-part questions are the second). Every cell in it must equal the cell
of the same system and column in that report (README may show fewer columns, and writes post-filter / RLS for
the report's post_filter / rls). Results are generated, never typed; this keeps the copy honest.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = ("README.md",)
NAMES = {"post-filter": "post_filter", "rls": "rls", "unfiltered": "unfiltered"}


def tables(text: str) -> list[list[list[str]]]:
    out, current = [], []
    for line in text.splitlines():
        if line.startswith("|"):
            current.append([c.strip() for c in line.strip().strip("|").split("|")])
        elif current:
            out.append(current)
            current = []
    if current:
        out.append(current)
    return out


def as_dict(table: list[list[str]]) -> dict[str, dict[str, str]]:
    header, rows = table[0], [r for r in table[2:]]
    return {NAMES.get(r[0].lower(), r[0].lower()): dict(zip(header[1:], r[1:], strict=True)) for r in rows}


def main() -> int:
    problems = []
    found = skipped = 0
    marked = [
        (doc, m)
        for doc in DOCUMENTS
        for m in re.finditer(r"<!-- results: ([^\s#]+)(?:#(\d+))? -->\n((?:\|.*\n)+)", (ROOT / doc).read_text())
    ]
    for doc, m in marked:
        found += 1
        path = ROOT / m.group(1)
        if not path.is_file():
            skipped += 1
            continue
        report = path.read_text()
        index = int(m.group(2) or 1) - 1
        report_tables = tables(report)
        if index >= len(report_tables):
            problems.append(f"{m.group(1)}: has no table {index + 1}")
            continue
        want = as_dict(report_tables[index])
        got = as_dict(tables(m.group(3))[0])
        for system, cells in got.items():
            for column, value in cells.items():
                expected = want.get(system, {}).get(column)
                if expected != value:
                    where = m.group(1) + (f"#{m.group(2)}" if m.group(2) else "")
                    problems.append(f"{doc}: {where}: {system} / {column}: {value!r}, report {expected!r}")
    if found == 0:
        problems.append("no results tables marked")
    for p in problems:
        print("check-readme-results:", p, file=sys.stderr)
    if not problems:
        checked = found - skipped
        note = f" ({skipped} skipped: their reports are kept locally)" if skipped else ""
        print(f"check-readme-results: {checked} tables match their reports{note}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
