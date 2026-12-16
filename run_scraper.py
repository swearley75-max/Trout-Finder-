#!/usr/bin/env python3
"""CLI entrypoint to run the 4-state DNR trout stocking fetcher/scraper."""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import DB_PATH
from backend.scraper import refresh_all_agencies

if __name__ == "__main__":
    report = refresh_all_agencies(DB_PATH)
    print(f"Refreshed stocking cache at {report['refreshed_at']}:")
    for st, info in report["agencies"].items():
        print(
            f"  [{st}] {info['agency_code']} -> status={info['status']} | "
            f"records={info['cached_records']} | fallback={info['official_url']}"
        )
        print(f"       {info['message']}")
