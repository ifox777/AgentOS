#!/bin/sh
set -eu
python -m unittest discover -s tests
python -m agentos diagnostics
python -m agentos export
