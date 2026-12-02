#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Taskhole is free software under the GNU GPL v3 or later. See LICENSE.
# Stop the Taskhole server (if running) and start a fresh one. Does not open the browser.
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
pkill -f "$DIR/server.py" 2>/dev/null
sleep 0.5
mkdir -p "$DIR/data"
nohup python3 "$DIR/server.py" >>"$DIR/data/server.log" 2>&1 &
sleep 1
curl -s -o /dev/null "http://127.0.0.1:${TASKHOLE_PORT:-8765}/api/projects" && echo "Taskhole restarted" || echo "failed, see $DIR/data/server.log"
