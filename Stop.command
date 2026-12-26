#!/bin/bash
# Double-click to stop the LD Speech Builder.
pkill -f "streamlit run app.py" && echo "Stopped." || echo "It wasn't running."
sleep 1
