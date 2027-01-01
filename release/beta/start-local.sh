#!/usr/bin/env sh
set -eu

SCRIPT_DIR="$(CDPATH= cd "$(dirname "$0")" && pwd)"
if [ -f "$SCRIPT_DIR/start-beta.py" ]; then
  LAUNCHER="$SCRIPT_DIR/start-beta.py"
elif [ -f "$SCRIPT_DIR/release/beta/start-beta.py" ]; then
  LAUNCHER="$SCRIPT_DIR/release/beta/start-beta.py"
else
  printf '错误：找不到 start-beta.py，请在解压后的内测包目录中运行。\n' >&2
  exit 1
fi

PYTHON_BIN="${PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
  for candidate in python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && \
      "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi

if [ -z "$PYTHON_BIN" ]; then
  printf '错误：需要 Python 3.12 或更高版本。\n' >&2
  exit 1
fi
if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
  printf '错误：PYTHON 指向的解释器不可用或低于 Python 3.12。\n' >&2
  exit 1
fi

exec "$PYTHON_BIN" "$LAUNCHER" "$@"
