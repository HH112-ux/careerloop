#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REF="${1:-HEAD}"
VERSION="${BETA_VERSION:-careerloop-m8-internal-beta.1}"
OUT="${2:-$ROOT/.private/dist}"

cd "$ROOT"
COMMIT="$(git rev-parse "$REF^{commit}")"
mkdir -p "$OUT"
TMP="$(mktemp -d)"
STAGE="$TMP/$VERSION"
mkdir -p "$STAGE"
git archive --format=tar "$REF" | tar -x -C "$STAGE"

cp "$STAGE/release/beta/start-local.sh" "$STAGE/start-beta.sh"
chmod +x "$STAGE/start-beta.sh" "$STAGE/release/beta/seed_beta.py" \
  "$STAGE/release/beta/smoke_beta.py" "$STAGE/manage.py"
cp "$STAGE/docs/14-m8-internal-beta.md" "$STAGE/INVITE.md"
cat > "$STAGE/VERSION.txt" <<EOF
version=$VERSION
tag=m8-internal-beta.1
commit=$COMMIT
base=0a83c0a900b86d5f1da3809677033a13697cfeeb
EOF

if [[ "${WITH_WHEELS:-0}" == "1" ]]; then
  mkdir -p "$STAGE/wheelhouse"
  python3.12 -m pip download --only-binary=:all: \
    -r "$STAGE/requirements.txt" -d "$STAGE/wheelhouse" >/dev/null
fi

FORBIDDEN="$(find "$STAGE" \( \
  -name '.git' -o -name '.private' -o -name '.env' -o -name '*.sqlite3*' \
  -o -name '*.log' -o -name '*.pem' -o -name '*.key' -o -name '*.dump' \
  -o -name 'snapshot' -o -type d -name 'evidence' \
\) -print)"
if [[ -n "$FORBIDDEN" ]]; then
  printf '拒绝打包：发现禁止内容：\n%s\n' "$FORBIDDEN" >&2
  exit 1
fi

tar -C "$TMP" -czf "$OUT/$VERSION.tar.gz" "$VERSION"
(cd "$TMP" && zip -qr "$OUT/$VERSION.zip" "$VERSION")
(
  cd "$OUT"
  shasum -a 256 "$VERSION.tar.gz" "$VERSION.zip" > "$VERSION.sha256"
)
printf 'Built %s\n' "$OUT/$VERSION.tar.gz"
printf 'Built %s\n' "$OUT/$VERSION.zip"
cat "$OUT/$VERSION.sha256"
