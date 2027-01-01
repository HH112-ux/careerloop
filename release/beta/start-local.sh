#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$SCRIPT_DIR/manage.py" ]]; then
  ROOT="$SCRIPT_DIR"
else
  ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
fi
cd "$ROOT"

fail() {
  printf '错误：%s\n' "$1" >&2
  exit 1
}

PYTHON="${PYTHON:-}"
if [[ -z "$PYTHON" ]]; then
  for candidate in python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && \
      "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
      PYTHON="$candidate"
      break
    fi
  done
fi
[[ -n "$PYTHON" ]] || fail "需要 Python 3.12 或更高版本。"

if [[ ! -x .venv/bin/python ]]; then
  "$PYTHON" -m venv .venv
fi

install_requirements() {
  if .venv/bin/python -m pip --version >/dev/null 2>&1; then
    .venv/bin/python -m pip install "$@"
  elif command -v uv >/dev/null 2>&1; then
    uv pip install --python .venv/bin/python "$@"
  else
    .venv/bin/python -m ensurepip --upgrade
    .venv/bin/python -m pip install "$@"
  fi
}

if ! .venv/bin/python -c 'import django, cryptography, pdfplumber, pypdf, apscheduler, truststore, playwright, fontTools' >/dev/null 2>&1; then
  if [[ -d wheelhouse ]] && \
    install_requirements --no-index --find-links wheelhouse -r requirements.txt; then
    :
  else
    install_requirements -r requirements.txt
  fi
fi

mkdir -p .private
chmod 700 .private
CREDS="$ROOT/.private/beta-credentials.txt"

if [[ ! -f "$CREDS" ]]; then
  ACCOUNT="${BETA_ACCOUNT:-beta.tester}"
  PASSWORD="${BETA_PASSWORD:-$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(16))')}"
  umask 077
  .venv/bin/python - "$ACCOUNT" "$PASSWORD" > "$CREDS" <<'PY'
import shlex
import sys
print("BETA_ACCOUNT=" + shlex.quote(sys.argv[1]))
print("BETA_PASSWORD=" + shlex.quote(sys.argv[2]))
PY
fi

set -a
# shellcheck disable=SC1090
. "$CREDS"
set +a

export DB_ENGINE="${DB_ENGINE:-sqlite}"
export DJANGO_ALLOWED_HOSTS="${DJANGO_ALLOWED_HOSTS:-127.0.0.1,localhost,[::1]}"

if [[ -z "${BETA_PORT:-}" ]]; then
  BETA_PORT="$(.venv/bin/python - <<'PY'
import socket
for port in range(18901, 18941):
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            continue
        print(port)
        break
else:
    raise SystemExit("没有可用的本机内测端口")
PY
)"
fi

.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py check
BETA_ACCOUNT="$BETA_ACCOUNT" BETA_PASSWORD="$BETA_PASSWORD" \
  .venv/bin/python release/beta/seed_beta.py

cat <<EOF

CareerLoop M8 内测包已启动
  地址: http://127.0.0.1:${BETA_PORT}/
  演示入口: http://127.0.0.1:${BETA_PORT}/demo/
  测试账号: ${BETA_ACCOUNT}
  测试密码: ${BETA_PASSWORD}
  凭据文件: ${CREDS}
  停止方式: 在本终端按 Ctrl+C

EOF

exec .venv/bin/python manage.py runserver "127.0.0.1:${BETA_PORT}" --noreload
