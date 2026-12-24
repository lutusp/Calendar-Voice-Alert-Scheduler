#!/bin/bash

# Launch in terminal window:
path=$(pwd)
tty -s || [ -n "$1" ] ||  gnome-terminal -- $0 $path

path=$(dirname "$0")
cd $path

conda deactivate

clear

# Open the browser first (the server may take a moment to start).
xdg-open http://localhost:8091 > /dev/null 2>&1 &

# Run the server in the foreground so:
#   - Log output appears directly in this terminal
#   - Ctrl+C shuts it down cleanly (main.py handles SIGINT/SIGTERM)
#   - Closing the window terminates the server (no orphan processes)
#   - No backgrounding race conditions with single-instance enforcement
python3 "$path/python_source/main.py" 2>&1

read -p "Press Enter to close this window:"
