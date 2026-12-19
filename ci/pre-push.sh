#!/usr/bin/env bash
# Local pre-push hook delegating to the same verification entrypoint as CI.
#
# Install:
#   ln -sf ../../ci/pre-push.sh .git/hooks/pre-push
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$REPO_ROOT/scripts/verify_all.py"
