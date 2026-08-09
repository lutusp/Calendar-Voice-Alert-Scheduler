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
# Prior processes on these ports are killed by main.py before starting.

# launch the server, and don't use "exec"
python $path/python_source/main.py 2>&1 &
SERVER_PID=$!

sleep 2

xdg-open http://localhost:8091 > /dev/null 2>&1 &

# prompt before exit
read -p "Press Enter to close this window: "
