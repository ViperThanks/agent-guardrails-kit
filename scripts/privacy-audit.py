#!/usr/bin/env python3
"""Zero-dependency privacy audit for agent-guardrails-kit.

Walks the repository text files (skipping dependency, build and VCS
directories) and fails when a line matches any of:

  * secret / token patterns (cloud keys, GitHub tokens, Slack tokens,
    private key blocks, bearer tokens, JWTs, generic credential assignments)
  * private / internal IPv4 ranges (RFC 1918, CGNAT/Tailscale)
  * machine hostnames from the maintainer's lab
  * personal home or temp paths (macOS / Linux user directories)

Every finding prints ``path:line [rule] <redacted>``; matched values are
masked so the audit log itself does not leak the secret it found.

Exit codes: 0 = clean, 1 = findings, 2 = usage / unreadable root.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "target",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "coverage",
    ".tox",
    ".nox",
}

# Sensitive literals are assembled from fragments so this scanner never
# matches its own source file.
_P_HOST_A = "viper" + "thanks"
_P_HOST_B = "vipermac" + "-mini"
_P_HOST_C = r"\.ts\." + "net\b"
_P_USERS = "/" + "Users" + "/" + r"[A-Za-z0-9._-]+"
_P_HOME = "/" + "home" + "/" + r"[A-Za-z0-9._-]+"
_P_VAR_FOLDERS = "/" + "(?:private/)?var" + "/folders" + "/"

RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "aws-access-key-id",
        re.compile(r"AKIA[0-9A-Z]{16}"),
    ),
    (
        "github-token",
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
            r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
        ),
    ),
    (
        "provider-api-key",
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "slack-token",
        re.compile(r"\bxox[abp]-[A-Za-z0-9-]{10,}\b"),
    ),
    (
        "private-key-block",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "bearer-token",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
    ),
    (
        "generic-secret-assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|token|secret|password)\b"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{12,}"
        ),
    ),
    (
        "jwt",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
        ),
    ),
    (
        "private-ipv4",
        re.compile(
            r"\b(?:"
            r"10\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\."
            r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r"|192\.168\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\."
            r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r"|172\.(?:1[6-9]|2\d|3[01])\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\."
            r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\."
            r"(?:25[0-5]|2[0-4]\d|1?\d?\d)\."
            r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
            r")\b"
        ),
    ),
    (
        "hostname",
        re.compile(_P_HOST_A + "|" + _P_HOST_B + "|" + _P_HOST_C, re.IGNORECASE),
    ),
    (
        "personal-path",
        re.compile(_P_USERS + "|" + _P_HOME + "|" + _P_VAR_FOLDERS),
    ),
]


def redact(value: str) -> str:
    """Mask a matched value while keeping a short prefix/suffix for triage."""
    if len(value) <= 4:
        return "*" * len(value)
    stars = "*" * min(len(value) - 4, 8)
    return f"{value[:2]}{stars}{value[-2:]}"


def is_binary(data: bytes) -> bool:
    """Treat files containing NUL bytes as binary and skip them."""
    return b"\x00" in data[:8192]


def iter_files(root: Path):
    """Yield repository files in deterministic order, pruning skip dirs."""
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        yield path, rel


def scan(root: Path) -> tuple[int, list[tuple[str, int, str, str]]]:
    """Scan all text files under *root* and return (count, findings)."""
    findings: list[tuple[str, int, str, str]] = []
    scanned = 0
    for path, rel in iter_files(root):
        try:
            data = path.read_bytes()
        except OSError as exc:
            print(f"[WARN] {rel}: unreadable ({exc.strerror})", file=sys.stderr)
            continue
        if is_binary(data):
            continue
        scanned += 1
        text = data.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for rule, pattern in RULES:
                for match in pattern.finditer(line):
                    findings.append(
                        (rel.as_posix(), lineno, rule, redact(match.group(0)))
                    )
    return scanned, findings


def main() -> int:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Scan repository tree for secrets and private data.")
    parser.add_argument(
        "root",
        nargs="?",
        default=str(default_root),
        help="repository root to scan (default: parent of scripts/)",
    )
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"privacy audit: root is not a directory: {args.root}", file=sys.stderr)
        return 2

    scanned, findings = scan(root)
    for rel, lineno, rule, masked in findings:
        print(f"{rel}:{lineno}: [{rule}] {masked}")

    if findings:
        print(f"privacy audit: FAIL ({scanned} files scanned, {len(findings)} finding(s))")
        return 1
    print(f"privacy audit: OK ({scanned} files scanned, 0 findings)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
