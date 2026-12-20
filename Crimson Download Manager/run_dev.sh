#!/bin/bash
# Run the engine + UI without building the app: opens the UI in your browser. Ctrl-C to stop.
cd "$(dirname "$0")"
python3 server.py &
SRV=$!
trap 'kill $SRV 2>/dev/null' EXIT
sleep 1.2
PORT=$(python3 -c "import json,os;print(json.load(open(os.path.expanduser('~/Library/Application Support/Crimson Download Manager/server.json')))['port'])")
echo "UI: http://127.0.0.1:$PORT/"
open "http://127.0.0.1:$PORT/"
wait $SRV
