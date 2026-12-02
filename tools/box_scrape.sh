#!/bin/sh
# Legacy Box entry point for explicit non-publishing modes.
set -eu
exec "${BOX_PYTHON:-python3}" "$(dirname "$0")/box_scrape.py" "$@"
