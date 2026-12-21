#!/usr/bin/env python3
"""Verify that a task specification is ready to hand to a coding agent.

Usage:
  python3 verify_spec.py SPEC.md [SPEC.md ...]

Checks:
  - Front matter carries id (3-5 digits), title, status, owner, requires_approval_for.
  - Sections "## Requirements", "## Out of scope", and "## Risks" are present.
  - Zero unresolved TBD/TODO/XXX/??? markers remain.
  - Non-draft specs have at least one requirement (- R1: ...) and every
    requirement has at least one Given/When/Then acceptance criterion (- AC1: ...).
  - No duplicate AC numbering within a requirement.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

STATUSES = ("draft", "ready", "in-progress", "done")
FRONT_KEYS = ("id", "title", "status", "owner", "requires_approval_for")
REQ_RE = re.compile(r"^- R(\d+):", re.MULTILINE)
MARKER_RE = re.compile(r"\b(?:TBD|TODO|XXX|\?\?\?)\b")
ID_RE = re.compile(r"^\d{3,5}$")


def split_front_matter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    i = 0
    while i < len(lines) and (
        not lines[i].strip() or lines[i].lstrip().startswith("<!--")
    ):
        starts_comment = lines[i].lstrip().startswith("<!--")
        if starts_comment and "-->" not in lines[i]:
            while i < len(lines) and "-->" not in lines[i]:
                i += 1
        i += 1
    if i >= len(lines) or lines[i].strip() != "---":
        return {}, "\n".join(lines)
    front: dict[str, str] = {}
    j = i + 1
    while j < len(lines) and lines[j].strip() != "---":
        key, sep, value = lines[j].partition(":")
        if sep and not key.startswith(" "):
            front[key.strip()] = value.strip().strip("'\"")
        j += 1
    if j >= len(lines):
        raise SystemExit("unterminated front matter (missing closing ---)")
    return front, "\n".join(lines[j + 1 :])


def acceptance_criteria(body: str) -> dict[int, list[str]]:
    result: dict[int, list[str]] = {}
    current: int | None = None
    for line in body.splitlines():
        req = re.match(r"^- R(\d+):", line)
        ac = re.match(r"^\s+- AC(\d+):(.*)$", line)
        if req:
            current = int(req.group(1))
            result.setdefault(current, [])
        elif ac and current is not None:
            result[current].append(ac.group(2).strip())
        elif (
            current is not None
            and line.startswith("    ")
            and result[current]
        ):
            result[current][-1] += " " + line.strip()
        elif line.startswith("## "):
            current = None
    return result


def gwt_ok(text: str) -> bool:
    """整词匹配 Given/When/Then；避免 when 命中 whenever、then 命中 strengthen 的误判。"""
    low = text.lower()
    return (
        re.search(r"\bgiven\b", low) is not None
        and re.search(r"\bwhen\b", low) is not None
        and re.search(r"\bthen\b", low) is not None
    )


def verify(path: Path) -> list[str]:
    """校验单个 spec：front matter、必需章节、未决标记、AC 的 GWT 与编号唯一性。"""
    text = path.read_text(encoding="utf-8")
    front, body = split_front_matter(text)
    problems: list[str] = []
    for key in FRONT_KEYS:
        if key not in front:
            problems.append(f"front matter lacks '{key}'")
    status = front.get("status", "")
    if status not in STATUSES:
        problems.append(f"status '{status}' is not one of {STATUSES}")
    spec_id = front.get("id", "")
    if not ID_RE.match(spec_id):
        problems.append(f"id '{spec_id}' is not a 3 to 5 digit number")
    if "## Requirements" not in body:
        problems.append("missing section '## Requirements'")
    if "## Out of scope" not in body:
        problems.append("missing section '## Out of scope'")
    if "## Risks" not in body:
        problems.append("missing section '## Risks'")
    for marker in MARKER_RE.finditer(text):
        line = text.count("\n", 0, marker.start()) + 1
        problems.append(
            f"unresolved marker '{marker.group(0)}' at line {line}"
        )
    acs = acceptance_criteria(body)
    if status != "draft":
        reqs = [int(m.group(1)) for m in REQ_RE.finditer(body)]
        if not reqs:
            problems.append("no requirements (- R1: ...) found")
        for req in reqs:
            criteria = [c for c in acs.get(req, []) if gwt_ok(c)]
            if not criteria:
                problems.append(
                    f"R{req} has no Given/When/Then acceptance criterion"
                )
    numbers: dict[int | None, list[int]] = {}
    current: int | None = None
    for line in body.splitlines():
        req = re.match(r"^- R(\d+):", line)
        if req:
            current = int(req.group(1))
        ac = re.match(r"^\s+- AC(\d+):", line)
        if ac:
            numbers.setdefault(current, []).append(int(ac.group(1)))
        elif line.startswith("## "):
            current = None
    duplicates = sorted(
        {
            f"R{req}:AC{n}"
            for req, ns in numbers.items()
            for n in set(ns)
            if ns.count(n) > 1
        }
    )
    if duplicates:
        problems.append(f"duplicate AC numbering: {duplicates}")
    return problems


def main() -> int:
    """入口：逐个校验 spec 路径；任一路径不存在时 fail-closed 返回 2。"""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("specs", nargs="+")
    args = ap.parse_args()
    paths = [Path(name) for name in args.specs]
    missing = [path for path in paths if not path.exists()]
    if missing:
        for path in missing:
            print(f"[FAIL] path not found: {path}")
        print("spec check: missing path")
        return 2
    failed = 0
    for path in paths:
        problems = verify(path)
        if problems:
            failed += 1
            for p in problems:
                print(f"[FAIL] {path}: {p}")
        else:
            print(f"[OK]   {path}")
    passed = len(paths) - failed
    print(f"scanned {len(paths)} files")
    print(f"spec check: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
