#!/usr/bin/env python3
"""CLI entrypoint to start the Regional Trout Finder web server."""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.server import main

if __name__ == "__main__":
    main()
