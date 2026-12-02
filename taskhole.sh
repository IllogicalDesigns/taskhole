#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Taskhole is free software under the GNU GPL v3 or later. See LICENSE.
# Start the Taskhole server if it is not running, then open it in the browser.
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
HOST="${TASKHOLE_HOST:-127.0.0.1}"
PORT="${TASKHOLE_PORT:-8765}"
URL="http://127.0.0.1:$PORT"

if ! curl -s -o /dev/null --max-time 1 "$URL/api/projects"; then
  mkdir -p "$DIR/data"
  nohup python3 "$DIR/server.py" >>"$DIR/data/server.log" 2>&1 &
  for _ in $(seq 1 50); do
    curl -s -o /dev/null --max-time 1 "$URL/api/projects" && break
    sleep 0.1
  done
fi

xdg-open "$URL" >/dev/null 2>&1
