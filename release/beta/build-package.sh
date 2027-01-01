#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REF="${1:-HEAD}"
VERSION="${BETA_VERSION:-careerloop-m8-internal-beta.2}"
TAG="${BETA_TAG:-${VERSION#careerloop-}}"
OUT="${2:-$ROOT/.private/dist}"

PYTHON_BIN="${PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
  for candidate in python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && \
      "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi
[[ -n "$PYTHON_BIN" ]] || {
  printf '错误：打包需要 Python 3.12 或更高版本。\n' >&2
  exit 1
}

ARGS=(
  --repo "$ROOT"
  --ref "$REF"
  --version "$VERSION"
  --tag "$TAG"
  --out "$OUT"
)
if [[ "${WITH_WHEELS:-0}" == "1" ]]; then
  ARGS+=(--wheel-platforms "${BETA_WHEEL_PLATFORMS:-macos-arm64-cp312,windows-x64-cp312}")
fi

exec "$PYTHON_BIN" "$ROOT/release/beta/build-package.py" "${ARGS[@]}"
