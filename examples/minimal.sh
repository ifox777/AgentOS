#!/bin/sh
set -eu
python -m agentos project demo /tmp/agentos-demo
python -m agentos dispatch demo initial 'Review example' --key example
python -m agentos events
