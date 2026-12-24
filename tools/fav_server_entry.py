#!/usr/bin/env python3
"""Isolated-mode-safe CLI entry point for Shiguang favorites vault (item:925 L3/B1).

Works under `python3 -I` from ANY working directory by resolving its own release
directory (`<release>/tools/fav_server_entry.py` -> `<release>`) and inserting only
that read-only release root onto sys.path before delegating to rebang.fav_server.cli.
"""
from __future__ import annotations

import sys
from pathlib import Path

RELEASE_ROOT = Path(__file__).resolve().parents[1]
if str(RELEASE_ROOT) not in sys.path:
    sys.path.insert(0, str(RELEASE_ROOT))

from rebang.fav_server.cli import main

if __name__ == '__main__':
    raise SystemExit(main())
