# Regional Trout Finder (WV • PA • MD • OH)

A clean, mobile-friendly web application for discovering stocked trout streams and tailwaters within a **200-mile radius** of any 5-digit U.S. ZIP code across **West Virginia, Pennsylvania, Maryland, and Ohio**, complete with **live USGS flow & gauge height**, **public access parking coordinates & one-tap Google Maps directions**, **multi-state DNR stocking cache with graceful fallbacks**, and a **SQLite-backed Personal Fishing Logbook** with automatic Drive-folder backups.

## Quick Start

1. **Refresh 4-State DNR Stocking Cache (WVDNR, PFBC, MDDNR, ODNR):**
   ```bash
   python3 -B /storage/emulated/10/Documents/regional-trout-finder/run_scraper.py
   ```

2. **Start the Web Server:**
   ```bash
   python3 -B /storage/emulated/10/Documents/regional-trout-finder/run_server.py --host 0.0.0.0 --port 8080
   ```
   Open **http://localhost:8080** in Chrome / your mobile or laptop browser.

3. **Run Automated Tests:**
   ```bash
   PYTHONPATH=/storage/emulated/10/Documents/regional-trout-finder python3 -B -m unittest discover -s /storage/emulated/10/Documents/regional-trout-finder/tests -v
   ```

## Cross-Device Logbook Backup & Sync
- **Automatic Synced-Folder Backup:** Every trip log addition, edit, or deletion automatically performs an online atomic SQLite backup (`trout_finder_backup.db`) plus `trip_logs_latest.json` and `trip_logs_latest.csv` into `/storage/emulated/10/Documents/RegionalTroutFinder-Backup/` (configurable in the **DNR Stocking & Sync** tab to point to any Google Drive–synced folder).
- **Optional Google Sheets Sync:** Enter a Google Apps Script Web App URL in the **DNR Stocking & Sync** tab to push entries directly to a Google Sheet across your HP Googlebook 14 and Pixel 10 Pro XL.
