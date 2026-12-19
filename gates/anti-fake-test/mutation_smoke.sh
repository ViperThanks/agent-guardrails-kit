#!/usr/bin/env bash
# Mutation smoke gate: prove a unit test suite can actually fail.
#
# Copies a Python package to a temporary directory, flips one operator in the
# source, executes the test suite, and requires the tests to fail. A suite that
# survives the mutant cannot catch the defect it claims to verify.
#
# Usage:
#   bash mutation_smoke.sh [SRC_DIR] [FILE:OLD:NEW]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${1:-$HERE/fixtures/calc}"
MUTATION="${2:-calc.py:return a + b:return a - b}"
FILE="${MUTATION%%:*}"
REST="${MUTATION#*:}"
OLD="${REST%%:*}"
NEW="${REST#*:}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp -R "$SRC/." "$WORK/"

python3 - "$WORK/$FILE" "$OLD" "$NEW" <<'PY'
import sys
from pathlib import Path

target, old, new = sys.argv[1:4]
source = Path(target).read_text(encoding="utf-8")
if old not in source:
    sys.exit(f"mutation target not found in {target}: {old!r}")
Path(target).write_text(source.replace(old, new, 1), encoding="utf-8")
PY

set +e
python3 -m unittest discover -s "$WORK" -p '*_test.py' >/dev/null 2>&1
STATUS=$?
set -e

if [ "$STATUS" -eq 0 ]; then
  echo "[FAIL] mutant survived: tests pass with '$OLD' -> '$NEW'"
  exit 1
fi
echo "[OK]   mutant killed ($FILE: '$OLD' -> '$NEW')"
