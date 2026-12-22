"""Configuration constants and official state agency endpoints for Regional Trout Finder."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BUNDLED_DATA_DIR = PROJECT_ROOT / "data"
# Render must use its persistent disk; local development retains the project data folder.
ON_RENDER = os.environ.get("RENDER", "").lower() == "true"
DATA_DIR = Path(os.environ.get("TROUT_DATA_DIR") or ("/var/data" if ON_RENDER else BUNDLED_DATA_DIR))
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DB_PATH = DATA_DIR / "trout_finder.db"
# ZIP reference data is shipped with the application, not the writable database.
ZIPS_CSV_PATH = BUNDLED_DATA_DIR / "us_zips.csv"
STOCKING_CACHE_JSON = DATA_DIR / "stocking_cache.json"
DEFAULT_BACKUP_DIR = DATA_DIR / "backups" if ON_RENDER or os.environ.get("TROUT_DATA_DIR") else Path("/storage/emulated/10/Documents/RegionalTroutFinder-Backup")
DEFAULT_RADIUS_MILES = 200.0
USGS_CACHE_TTL_SECONDS = 600  # 10 minutes

AGENCIES = {
    "WV": {
        "code": "WVDNR",
        "name": "West Virginia Division of Natural Resources",
        "official_url": "https://wvdnr.gov/fishing/fish-stocking/",
        "scrape_urls": [
            "https://wvdnr.gov/fishing/fish-stocking/",
            "https://wvdnr.gov/fish-stocking/",
        ],
    },
    "PA": {
        "code": "PFBC",
        "name": "Pennsylvania Fish and Boat Commission",
        "official_url": "https://fbweb.pa.gov/TroutStocking/",
        "scrape_urls": [
            "https://www.fishandboat.com/Fishing/Stocking/Pages/default.aspx",
            "https://fbweb.pa.gov/TroutStocking/",
        ],
    },
    "MD": {
        "code": "MDDNR",
        "name": "Maryland Department of Natural Resources",
        "official_url": "https://dnr.maryland.gov/fisheries/pages/trout/stocking.aspx",
        "scrape_urls": [
            "https://dnr.maryland.gov/fisheries/pages/trout/stocking.aspx",
            "https://dnr.maryland.gov/fisheries/Pages/trout/default.aspx",
        ],
    },
    "OH": {
        "code": "ODNR",
        "name": "Ohio Department of Natural Resources",
        "official_url": "https://ohiodnr.gov/discover-and-learn/safety-conservation/about-ODNR/wildlife/documents-publications/rainbow-trout-release-dates",
        "scrape_urls": [
            "https://ohiodnr.gov/discover-and-learn/safety-conservation/about-ODNR/wildlife/documents-publications/rainbow-trout-release-dates",
            "https://ohiodnr.gov/discover-and-learn/plants-animals/fish/fish-stocking-records",
        ],
    },
}
