#!/bin/bash

# launch in terminal window:
path=$(pwd)
tty -s || [ -n "$1" ] ||  gnome-terminal -- $0 $path

path=$(dirname "$0")
cd $path

# these instructions need to be edited to suit
# a local environment or commented out
#condadir=~/miniconda3
#vm_name="base"
#if [[ -d $condadir ]]; then
#  source $condadir/etc/profile.d/conda.sh
#  conda activate $vm_name
#fi

conda deactivate

clear

# Port numbers are configured in python_source/main.py:
#   Piper  = 5002
#   HTTP   = 8091
#
# This script owns lifecycle management: the cleanup trap below kills
# the server process when the window closes, so ports are always
# released on exit.  (main.py also kills stale processes on its own
# ports at startup, as a safety net for processes orphaned by older
# versions of this script or other launch methods.)

# launch the server, and don't use "exec"
python3 $path/python_source/main.py 2>&1 &
SERVER_PID=$!

# Ensure the server process is killed when this script exits
# (window closed, Ctrl+C, or Enter pressed). Without this, the
# backgrounded server becomes an orphan and keeps holding ports
# 5002/8091, causing "Address already in use" on the next launch.
cleanup() {
    if kill -0 "$SERVER_PID" 2>/dev/null; then
        kill -TERM "$SERVER_PID" 2>/dev/null
        # Give it a moment to shut down cleanly (main.py handles SIGTERM)
        sleep 1
        # Force-kill if still alive
        kill -KILL "$SERVER_PID" 2>/dev/null
    fi
}
trap cleanup EXIT INT TERM

sleep 2

xdg-open http://localhost:8091 > /dev/null 2>&1 &

# prompt before exit
read -p "Press Enter to close this window: "
