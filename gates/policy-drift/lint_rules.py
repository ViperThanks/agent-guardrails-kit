#!/usr/bin/env python3
"""Lint layered instruction files (AGENTS.md and scoped rules/*.md) so they
stay compact, explicit, and within context byte/word budgets.

Usage:
  python3 lint_rules.py ROOT_FILE RULES_DIR [RULES_DIR ...]
      [--max-root-words 150] [--max-root-bytes 4096] [--max-total-bytes 32768]

Contract:
  - Root file (AGENTS.md) stays within word and byte caps, contains no fenced
    code blocks, and points to file-map.md.
  - Each rule file defines YAML front matter with layer (global|module|task),
    applies_to ("always" or a glob), load (always|on-match), and title.
  - Each rule file has sections: "## Rules", "## Commands", "## Stop conditions".
  - Every bullet under "## Rules" includes a "Why:" rationale.
  - Vague directives ("be careful", "best practices", "as needed",
    "when appropriate", "etc.") are rejected.
  - Combined instruction bytes stay within --max-total-bytes (default 32 KiB).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

LAYERS = ("global", "module", "task")
LOADS = ("always", "on-match")
FRONT_KEYS = ("layer", "applies_to", "load", "title")
REQUIRED_SECTIONS = ("## Rules", "## Commands", "## Stop conditions")
VAGUE = (
    r"\bbe careful\b",
    r"\bbest practices\b",
    r"\bas needed\b",
    r"\bwhen appropriate\b",
    r"\betc\b\.?",
)
WORD_LIMITS = {"global": 300, "module": 1200, "task": 800}
RULE_BULLET = re.compile(r"^- ", re.MULTILINE)


def split_front_matter(text: str) -> tuple[dict[str, str], str]:
    """Return (front matter dict, body); skips leading HTML comment headers."""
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


def section(body: str, heading: str) -> str:
    start = body.find(heading)
    if start < 0:
        return ""
    rest = body[start + len(heading) :]
    nxt = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: nxt.start()] if nxt else rest


def words(text: str) -> int:
    return len(re.findall(r"\S+", text))


def lint_rule_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    front, body = split_front_matter(text)
    problems: list[str] = []
    for key in FRONT_KEYS:
        if not front.get(key):
            problems.append(f"front matter lacks '{key}'")
    layer, load = front.get("layer", ""), front.get("load", "")
    applies = front.get("applies_to", "")
    if layer not in LAYERS:
        problems.append(f"layer '{layer}' is not one of {LAYERS}")
    if load not in LOADS:
        problems.append(f"load '{load}' is not one of {LOADS}")
    if layer == "global" and applies != "always":
        problems.append("global rules must set applies_to: always")
    if layer == "module" and load == "always":
        problems.append("module rules must load: on-match")
    if layer == "task" and applies == "always":
        problems.append("task rules cannot be applies_to: always")
    for heading in REQUIRED_SECTIONS:
        if heading not in body:
            problems.append(f"missing section '{heading}'")
    body_words = words(body)
    limit = WORD_LIMITS.get(layer, WORD_LIMITS["module"])
    if body_words > limit:
        problems.append(
            f"{body_words} words exceed the {layer} cap of {limit}"
        )
    rules = section(body, "## Rules")
    bullets = RULE_BULLET.split(rules)[1:]
    missing_why = sum(1 for bullet in bullets if "Why:" not in bullet)
    if bullets and missing_why:
        problems.append(f"{missing_why} rule bullet(s) without a 'Why:' line")
    for lineno, line in enumerate(body.splitlines(), 1):
        for pattern in VAGUE:
            if re.search(pattern, line, re.IGNORECASE):
                problems.append(
                    f"vague phrase at body line {lineno}: {line.strip()[:48]}"
                )
    return problems


def lint_root_file(
    path: Path, max_words: int, max_bytes: int = 4096
) -> list[str]:
    raw = path.read_text(encoding="utf-8")
    byte_len = len(raw.encode("utf-8"))
    text = re.sub(r"<!--.*?-->", "", raw, flags=re.DOTALL)
    problems: list[str] = []
    count = words(text)
    if count > max_words:
        problems.append(f"{count} words exceed the root cap of {max_words}")
    if byte_len > max_bytes:
        problems.append(
            f"{byte_len} bytes exceed the root byte cap of {max_bytes}"
        )
    if "```" in text:
        problems.append("root file contains a code block")
    if "file-map.md" not in text:
        problems.append("root file does not point to file-map.md")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root_file")
    ap.add_argument("rules_dirs", nargs="+")
    ap.add_argument("--max-root-words", type=int, default=150)
    ap.add_argument("--max-root-bytes", type=int, default=4096)
    ap.add_argument("--max-total-bytes", type=int, default=32768)
    args = ap.parse_args()

    failed = 0
    root_path = Path(args.root_file)
    total_bytes = root_path.stat().st_size

    problems = lint_root_file(
        root_path, args.max_root_words, args.max_root_bytes
    )
    if problems:
        failed += 1
        for p in problems:
            print(f"[FAIL] {root_path}: {p}")
    else:
        print(f"[OK]   {root_path}")

    for directory in args.rules_dirs:
        for path in sorted(Path(directory).rglob("*.md")):
            total_bytes += path.stat().st_size
            problems = lint_rule_file(path)
            if problems:
                failed += 1
                for p in problems:
                    print(f"[FAIL] {path}: {p}")
            else:
                print(f"[OK]   {path}")

    if total_bytes > args.max_total_bytes:
        failed += 1
        print(
            f"[FAIL] total instruction bytes ({total_bytes}) exceed "
            f"cap ({args.max_total_bytes})"
        )
    else:
        print(
            f"[OK]   total instruction budget: {total_bytes:,d} / "
            f"{args.max_total_bytes:,d} bytes"
        )

    print(f"rules lint: {failed} failure(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
