#!/usr/bin/env bash
# 本地一键启动 WebMonitor（Django 5.2 + Python 3.13）
# 用法：bash scripts/local_start.sh
set -e
cd "$(dirname "$0")/.."

PY=".venv/Scripts/python.exe"
[ -x "$PY" ] || PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
  echo "未找到 .venv，请先执行：python -m venv .venv && .venv/Scripts/python.exe -m pip install -r requirements-local.txt"
  exit 1
fi

"$PY" manage.py migrate --noinput
"$PY" manage.py initadmin --username admin --password admin123 >/dev/null 2>&1 || true
"$PY" scripts/local_seed.py

if ! curl -s -m 2 http://127.0.0.1:8765/health >/dev/null 2>&1; then
  "$PY" scripts/local_echo_server.py &
  ECHO_PID=$!
else
  ECHO_PID=""
fi

cleanup() { [ -n "$ECHO_PID" ] && kill "$ECHO_PID" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

echo "后台地址: http://127.0.0.1:8000/  账号: admin / admin123"
"$PY" manage.py runserver 127.0.0.1:8000 --noreload
