#!/bin/sh
set -eu
if [ -x .venv/bin/python ]; then python=.venv/bin/python; else python=python3; fi
PYTHONPATH=src "$python" -m unittest discover -s tests -v
"$python" -m compileall -q src tests scripts
"$python" scripts/check-build-pins.py
