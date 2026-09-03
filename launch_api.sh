#!/usr/bin/env bash
# Launch the FastAPI server detached (no --reload) into the background.
# Usage: ./launch_api.sh
set -eu
cd "$(dirname "$0")"
export LD_LIBRARY_PATH=".pg16/usr/lib/postgresql/16/lib:.pg16/usr/lib/x86_64-linux-gnu"
setsid nohup ./.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 \
  > /tmp/opencode/uvicorn.log 2>&1 < /dev/null &
echo "API launched with setsid PID $!"
