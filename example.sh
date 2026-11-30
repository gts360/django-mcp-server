#!/usr/bin/env bash
# Set up .venv if needed, register the demo's /altmcp server (skill + @confirm tools) with Claude Code, then start the demo.
# Usage: ./example.sh   (PORT=8001 ./example.sh, PYTHON=/path/to/python ./example.sh to skip the venv)
set -euo pipefail

PORT="${PORT:-8000}"
HERE="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${PYTHON:-$HERE/.venv/bin/python}"

if [ "$PYTHON" = "$HERE/.venv/bin/python" ] && [ ! -x "$PYTHON" ]; then
  python3 -m venv "$HERE/.venv"
fi

# Checked by import, so an interrupted install is retried on the next run.
if ! "$PYTHON" -c 'import django, rest_framework, rest_framework_csv, mcp, yaml' 2>/dev/null; then
  "$PYTHON" -m pip install -e "$HERE[skills]" djangorestframework-csv
fi

if ! "$PYTHON" -c 'import socket, sys; socket.socket().bind(("127.0.0.1", int(sys.argv[1])))' "$PORT" 2>/dev/null; then
  echo "Port $PORT is in use. Pick another: PORT=8001 $0" >&2
  exit 1
fi

# Local scope is per directory: register it for the repo root, where you run claude.
cd "$HERE"
claude mcp remove birds >/dev/null 2>&1 || true
claude mcp add --transport http birds "http://localhost:$PORT/altmcp"

echo "Start a new claude session in $HERE to use /birds:bird-census."
exec "$PYTHON" "$HERE/examples/mcpexample/manage.py" runserver "$PORT"
