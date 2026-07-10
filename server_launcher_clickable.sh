#!/bin/bash

# launch in terminal window:
path=$(pwd)
tty -s || [ -n "$1" ] ||  gnome-terminal -- $0 $path

# these instructions need to be edited to suit
# a local environment or commented out
condadir=~/miniconda3
vm_name="base"
if [[ -d $condadir ]]; then
  source $condadir/etc/profile.d/conda.sh
  conda activate $vm_name
fi

# kill any prior server invocation
PORT=8091
fuser -k $PORT/tcp
# launch the server
python $1/python_source/main.py

# prompt before exit
read -p "Server terminated. Press Enter to close this window: "
