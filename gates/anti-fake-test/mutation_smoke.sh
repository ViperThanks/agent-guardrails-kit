#!/usr/bin/env bash
# 变异冒烟门禁：证明测试套件能真正因断言失败而变红，而不是没跑起来。
#
# 流程：复制被测目录到临时工作区 -> 先跑未变异基线（必须 rc=0）->
# 在副本上翻转一处运算符/逻辑 -> 再跑测试，仅当出现 unittest 断言失败
# （FAILED (failures=N[, skipped=...][, expected failures=...])，且无 errors=）
# 才判定变异被杀死；任何 ImportError/SyntaxError/崩溃/基础设施错误都判 FAIL。
#
# Usage:
#   bash mutation_smoke.sh [SRC_DIR] [FILE:OLD:NEW] [TEST_CMD]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${1:-$HERE/fixtures/calc}"
MUTATION="${2:-calc.py:return a + b:return a - b}"
TEST_CMD="${3:-python3 -m unittest discover -s . -p '*_test.py'}"
FILE="${MUTATION%%:*}"
REST="${MUTATION#*:}"
OLD="${REST%%:*}"
NEW="${REST#*:}"

# 源目录必须存在，否则 fail-closed，避免拼错路径时假绿。
if [ ! -d "$SRC" ]; then
  echo "[FAIL] source directory not found: $SRC"
  exit 2
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
# 禁止写入 .pyc：否则同秒内等长替换会命中旧字节码缓存，导致变异看似存活。
export PYTHONDONTWRITEBYTECODE=1
# 复制被测目录，但跳过依赖/缓存目录，避免把 node_modules/.venv 拷进临时工作区。
(cd "$SRC" && tar --exclude='node_modules' --exclude='.venv' --exclude='__pycache__' --exclude='.git' -cf - .) | tar -C "$WORK" -xf -

# 基线：未变异源码下测试必须全绿，否则后续任何非零退出都不能算“杀死变异”。
set +e
(cd "$WORK" && bash -c "$TEST_CMD") >"$WORK/baseline.log" 2>&1
BASELINE_STATUS=$?
set -e
if [ "$BASELINE_STATUS" -ne 0 ]; then
  echo "[FAIL] baseline test suite is not green (rc=$BASELINE_STATUS); refusing to count a broken suite as a killed mutant"
  tail -n 40 "$WORK/baseline.log"
  exit 1
fi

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
(cd "$WORK" && bash -c "$TEST_CMD") >"$WORK/mutant.log" 2>&1
STATUS=$?
set -e

if [ "$STATUS" -eq 0 ]; then
  echo "[FAIL] mutant survived: tests pass with '$OLD' -> '$NEW'"
  tail -n 40 "$WORK/mutant.log"
  exit 1
fi

# 只有 unittest 断言失败才视为真正被杀死；errors=/ImportError 属于测试基础设施故障。
if grep -Eq '^FAILED \(failures=[0-9]+(, (skipped|expected failures)=[0-9]+)*\)$' "$WORK/mutant.log" \
  && ! grep -q 'errors=' "$WORK/mutant.log"; then
  echo "[OK]   baseline green; mutant killed ($FILE: '$OLD' -> '$NEW')"
  exit 0
fi

echo "[FAIL] mutant run failed without an assertion failure (infrastructure error: rc=$STATUS)"
tail -n 40 "$WORK/mutant.log"
exit 1
