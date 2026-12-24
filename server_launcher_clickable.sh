#!/bin/bash

# Launch in terminal window if not already running in one.
# When clicked from desktop, this spawns a new terminal and exits.
if ! tty -s; then
    gnome-terminal -- "$0" "$@"
    exit $?
fi

path=$(dirname "$0")
cd "$path"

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
