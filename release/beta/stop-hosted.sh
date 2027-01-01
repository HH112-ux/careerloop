#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUNTIME="${BETA_RUNTIME_DIR:-$ROOT/.private/hosted-beta/runtime}"

stop_one() {
  local file="$1"
  local expected="$2"
  local signal="${3:-TERM}"
  [[ -f "$file" ]] || return 0
  local pid
  pid="$(tr -dc '0-9' < "$file" || true)"
  if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
    unlink "$file" 2>/dev/null || true
    return 0
  fi
  local command
  command="$(ps -p "$pid" -o command= 2>/dev/null || true)"
  if [[ "$command" != *"$expected"* ]]; then
    printf '跳过 PID %s：命令行不匹配预期内测进程\n' "$pid" >&2
    return 0
  fi
  kill "-${signal}" "$pid" 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.2
  done
  if kill -0 "$pid" 2>/dev/null; then
    kill -KILL "$pid" 2>/dev/null || true
  fi
  unlink "$file" 2>/dev/null || true
  printf '已停止 PID %s (%s)\n' "$pid" "$expected"
}

stop_one "$RUNTIME/cloudflared.pid" ".private/hosted-beta/bin/cloudflared" TERM
stop_one "$RUNTIME/django.pid" "manage.py runserver 127.0.0.1:18901" TERM
stop_one "$RUNTIME/nginx.pid" ".private/hosted-beta/runtime/nginx.conf" QUIT

printf '内测临时进程已停止；独立数据库与凭据保持在 %s，未删除。\n' "$ROOT/.private"
