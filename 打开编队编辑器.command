#!/bin/sh
cd -- "$(dirname -- "$0")" || exit 1
exec ./python/bin/python3 -X utf8 ./agent/battle_editor/launcher.py "$@"
