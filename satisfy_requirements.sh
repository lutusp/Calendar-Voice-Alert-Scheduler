#!/usr/bin/env bash

# launch in console
args="$@"
tty -s || [ -n "$1" ] || exec terminal -- $0 "$args"

# to become root:
#[[ $UID == 0 ]] || exec sudo bash -c "$0 $args"

conda deactivate

# get path:
path=$(dirname $0)
cd $path

pip install -r requirements.txt --break-system-packages

# the client area

# prompt if no arg is present
#[[ $1 == "" ]] && {
#	read -p "Press Enter to close this window:"
#}
