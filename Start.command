#!/bin/bash
# Double-click this to start the LD Speech Builder. You can close this window afterwards.
cd "$(dirname "$0")" || exit 1
echo "Starting LD Speech Builder (first time takes a minute to set up)..."
python3 -m pip install -q --user -r requirements.txt 2>/dev/null || \
python3 -m pip install -q --user --break-system-packages -r requirements.txt
pkill -f "streamlit run app.py" 2>/dev/null
nohup python3 -m streamlit run app.py --server.headless true --server.port 8501 \
  --browser.gatherUsageStats false > ld_tool.log 2>&1 &
disown
sleep 5
open "http://localhost:8501"
echo "Running. Opened http://localhost:8501 in your browser. You can close this window."
osascript -e 'tell application "Terminal" to close (every window whose name contains "Start.command")' >/dev/null 2>&1 &
exit 0
