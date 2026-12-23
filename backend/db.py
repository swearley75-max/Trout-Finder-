"""SQLite database initialization, queries, exports, and Drive-folder / Sheets backup sync."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from .config import AGENCIES, DATA_DIR, DB_PATH, DEFAULT_BACKUP_DIR, ZIPS_CSV_PATH


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    target = Path(db_path) if db_path else DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    # TRUNCATE avoids shared-memory mmap issues on virtiofs/FUSE while remaining fast & ACID-safe
    conn.execute("PRAGMA journal_mode=TRUNCATE;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS zip_codes (
    zip TEXT PRIMARY KEY,
    city TEXT NOT NULL,
    state TEXT NOT NULL,
    county TEXT DEFAULT '',
    lat REAL NOT NULL,
    lon REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS streams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    state TEXT NOT NULL,
    county TEXT NOT NULL,
    region TEXT NOT NULL,
    water_type TEXT NOT NULL,
    species TEXT NOT NULL,
    regulations TEXT NOT NULL,
    usgs_site_id TEXT DEFAULT '',
    usgs_site_name TEXT DEFAULT '',
    lat REAL,
    lon REAL,
    road_factor REAL DEFAULT 1.32,
    description TEXT NOT NULL,
    default_stocking_schedule TEXT NOT NULL,
    is_stocked INTEGER,
    is_wild INTEGER,
    section_name TEXT DEFAULT '',
    regulation_type TEXT DEFAULT '',
    artificial_lures_allowed INTEGER,
    fly_fishing_only INTEGER,
    source_url TEXT DEFAULT '',
    last_verified TEXT DEFAULT '',
    coordinate_status TEXT DEFAULT 'unknown'
);

CREATE TABLE IF NOT EXISTS access_points (
    id TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL REFERENCES streams(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    lat REAL,
    lon REAL,
    parking_notes TEXT NOT NULL,
    amenities TEXT DEFAULT '',
    access_type TEXT DEFAULT 'unknown',
    directions TEXT DEFAULT '',
    road_name TEXT DEFAULT '',
    source_url TEXT DEFAULT '',
    last_verified TEXT DEFAULT '',
    coordinate_status TEXT DEFAULT 'unknown'
);

CREATE INDEX IF NOT EXISTS idx_access_stream ON access_points(stream_id);

CREATE TABLE IF NOT EXISTS agency_status (
    state TEXT PRIMARY KEY,
    agency_code TEXT NOT NULL,
    agency_name TEXT NOT NULL,
    official_url TEXT NOT NULL,
    scrape_url TEXT NOT NULL,
    status TEXT NOT NULL,
    last_attempt_at TEXT,
    last_success_at TEXT,
    records_found INTEGER DEFAULT 0,
    message TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS stocking_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stream_id TEXT,
    state TEXT NOT NULL,
    water_name TEXT NOT NULL,
    county TEXT DEFAULT '',
    species TEXT DEFAULT 'Trout',
    stocked_date TEXT NOT NULL,
    status_text TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stocking_state ON stocking_events(state);
CREATE INDEX IF NOT EXISTS idx_stocking_stream ON stocking_events(stream_id);

CREATE TABLE IF NOT EXISTS usgs_cache (
    site_id TEXT PRIMARY KEY,
    site_name TEXT DEFAULT '',
    flow_cfs REAL,
    gauge_height_ft REAL,
    observed_at TEXT DEFAULT '',
    status_label TEXT DEFAULT '',
    fetched_at REAL NOT NULL,
    raw_json TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trip_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_date TEXT NOT NULL,
    stream_id TEXT NOT NULL,
    stream_name TEXT NOT NULL,
    state TEXT NOT NULL,
    access_point_id TEXT DEFAULT '',
    access_point_name TEXT DEFAULT '',
    flow_cfs REAL,
    gauge_height_ft REAL,
    tackle TEXT NOT NULL,
    fish_caught TEXT NOT NULL,
    fish_count INTEGER DEFAULT 0,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_logs_date ON trip_logs(trip_date DESC);
CREATE INDEX IF NOT EXISTS idx_logs_stream ON trip_logs(stream_id);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


PA_SCHEDULE_SCHEMA = """
CREATE TABLE IF NOT EXISTS stocking_schedules (
    id TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL REFERENCES streams(id),
    state TEXT NOT NULL,
    water_name TEXT NOT NULL,
    section_number TEXT NOT NULL,
    scheduled_date TEXT NOT NULL,
    date_precision TEXT NOT NULL CHECK(date_precision IN ('day','week')),
    status TEXT NOT NULL CHECK(status='scheduled'),
    species TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL,
    details_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(stream_id,scheduled_date,date_precision,source)
);
CREATE INDEX IF NOT EXISTS idx_schedule_stream_date ON stocking_schedules(stream_id,scheduled_date);

"""


OH_SUMMARY_SCHEMA = """
CREATE TABLE IF NOT EXISTS stocking_summaries (
    id TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL REFERENCES streams(id),
    state TEXT NOT NULL,
    water_name TEXT NOT NULL,
    species TEXT NOT NULL,
    year INTEGER,
    record_type TEXT NOT NULL CHECK(record_type IN ('annual_reported','annual_target','program')),
    fish_count INTEGER CHECK(fish_count IS NULL OR fish_count>=0),
    notes TEXT NOT NULL,
    source_url TEXT NOT NULL,
    CHECK((record_type='program' AND year IS NULL AND fish_count IS NULL) OR
          (record_type IN ('annual_reported','annual_target') AND year IS NOT NULL AND fish_count IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_stocking_summary_stream ON stocking_summaries(stream_id);
"""

def read_stocking_summaries(conn: sqlite3.Connection) -> dict:
    summaries = {}
    for row in conn.execute(
        "SELECT * FROM stocking_summaries WHERE state='OH' ORDER BY year DESC, record_type, id"
    ):
        summaries.setdefault(row['stream_id'], []).append(dict(row))
    return summaries


def migrate_directory(conn: sqlite3.Connection) -> None:
    """Upgrade legacy coordinate constraints without deleting related records."""
    tables = ("streams", "access_points")
    if all(not any(r["name"] in ("lat", "lon") and r["notnull"] for r in conn.execute(f"PRAGMA table_info({t})")) and any(r["name"] == "coordinate_status" for r in conn.execute(f"PRAGMA table_info({t})")) for t in tables):
        return
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for t in reversed(tables):
            conn.execute(f"ALTER TABLE {t} RENAME TO {t}_legacy")
        for t in tables:
            start = SCHEMA_SQL.index(f"CREATE TABLE IF NOT EXISTS {t} (")
            end = SCHEMA_SQL.index(";", start)
            conn.execute(SCHEMA_SQL[start:end])
            old = {r["name"] for r in conn.execute(f"PRAGMA table_info({t}_legacy)")}
            cols = ", ".join(r["name"] for r in conn.execute(f"PRAGMA table_info({t})") if r["name"] in old)
            conn.execute(f"INSERT INTO {t} ({cols}) SELECT {cols} FROM {t}_legacy")
        for t in reversed(tables):
            conn.execute(f"DROP TABLE {t}_legacy")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_access_stream ON access_points(stream_id)")
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Directory migration failed foreign key check")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def init_db(db_path: Path | None = None, load_zips: bool = True) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        migrate_directory(conn)
        conn.executescript(PA_SCHEDULE_SCHEMA)
        conn.executescript(OH_SUMMARY_SCHEMA)

        # Ensure default settings exist
        defaults = {
            "auto_backup_enabled": "true",
            "backup_dir": str(DEFAULT_BACKUP_DIR),
            "gsheets_webhook_url": "",
            "last_backup_at": "",
            "last_gsheets_sync_at": "",
        }
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)",
                (k, v),
            )

        # Migrate only the obsolete Android default, preserving custom settings.
        if DEFAULT_BACKUP_DIR == DATA_DIR / "backups":
            conn.execute("UPDATE app_settings SET value=? WHERE key='backup_dir' AND value=?", (str(DEFAULT_BACKUP_DIR), "/storage/emulated/10/Documents/RegionalTroutFinder-Backup"))

        # Seed agency_status rows if missing
        for state, meta in AGENCIES.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO agency_status
                (state, agency_code, agency_name, official_url, scrape_url, status, message)
                VALUES (?, ?, ?, ?, ?, 'pending', 'Run stocking refresh to pull latest agency updates.')
                """,
                (
                    state,
                    meta["code"],
                    meta["name"],
                    meta["official_url"],
                    meta["scrape_urls"][0],
                ),
            )

        # Ohio reference records are not daily stocking reports.
        oh_count = conn.execute("SELECT COUNT(*) FROM stocking_summaries WHERE state='OH'").fetchone()[0]
        conn.execute(
            """UPDATE agency_status SET status=?, records_found=?, message=?,
               last_attempt_at=NULL, last_success_at=NULL,
               official_url=COALESCE((SELECT source_url FROM stocking_summaries
                   WHERE state='OH' AND record_type='annual_reported'
                   ORDER BY year DESC LIMIT 1), official_url)
               WHERE state='OH' """,
            ("reference" if oh_count else "fallback", oh_count,
             "ODNR annual cohort reports and program notes; targets are not confirmed. "
             "Individual stocking dates and daily updates are unavailable." if oh_count else
             "No reviewed Ohio reference records loaded; individual stocking dates unavailable."),
        )

        # Bulk-load 5-digit U.S. ZIP codes once
        if load_zips and ZIPS_CSV_PATH.exists():
            row = conn.execute("SELECT COUNT(*) AS cnt FROM zip_codes").fetchone()
            if not row or row["cnt"] < 1000:
                with open(ZIPS_CSV_PATH, newline="", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    batch = [
                        (
                            r["zip"].strip().zfill(5),
                            r["city"].strip(),
                            r["state"].strip(),
                            r.get("county", "").strip(),
                            float(r["lat"]),
                            float(r["lon"]),
                        )
                        for r in reader
                    ]
                conn.executemany(
                    "INSERT OR REPLACE INTO zip_codes (zip, city, state, county, lat, lon) VALUES (?, ?, ?, ?, ?, ?)",
                    batch,
                )
        conn.commit()


def get_settings(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def update_settings(conn: sqlite3.Connection, updates: dict[str, Any]) -> dict[str, str]:
    allowed = {"auto_backup_enabled", "backup_dir", "gsheets_webhook_url"}
    for k, v in updates.items():
        if k in allowed and v is not None:
            val_str = str(v).strip()
            if k == "auto_backup_enabled":
                val_str = "true" if str(v).lower() in ("true", "1", "yes", "on") else "false"
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                (k, val_str),
            )
    conn.commit()
    return get_settings(conn)


def export_logs_data(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM trip_logs ORDER BY trip_date DESC, id DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def format_logs_csv(logs: list[dict[str, Any]]) -> str:
    fieldnames = [
        "id",
        "trip_date",
        "stream_id",
        "stream_name",
        "state",
        "access_point_id",
        "access_point_name",
        "flow_cfs",
        "gauge_height_ft",
        "tackle",
        "fish_caught",
        "fish_count",
        "notes",
        "created_at",
        "updated_at",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for log in logs:
        writer.writerow(log)
    return buf.getvalue()


def trigger_backup_and_sync(
    db_path: Path | None = None,
    latest_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically back up SQLite DB + JSON/CSV snapshots to the Drive-synced backup folder,
    and optionally push to a configured Google Sheets webhook."""
    source_db = Path(db_path) if db_path else DB_PATH
    result: dict[str, Any] = {"backed_up": False, "gsheets_synced": False, "errors": []}

    with get_connection(source_db) as conn:
        settings = get_settings(conn)
        logs = export_logs_data(conn)

        if settings.get("auto_backup_enabled", "true") == "true":
            backup_dir = Path(settings.get("backup_dir") or str(DEFAULT_BACKUP_DIR))
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
                dest_db_path = backup_dir / "trout_finder_backup.db"
                dest_conn = sqlite3.connect(str(dest_db_path))
                try:
                    conn.backup(dest_conn)
                finally:
                    dest_conn.close()

                json_path = backup_dir / "trip_logs_latest.json"
                csv_path = backup_dir / "trip_logs_latest.csv"
                now_iso = utc_now_iso()
                json_payload = {
                    "exported_at": now_iso,
                    "count": len(logs),
                    "trip_logs": logs,
                }
                json_path.write_text(json.dumps(json_payload, indent=2), encoding="utf-8")
                csv_path.write_text(format_logs_csv(logs), encoding="utf-8")

                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_backup_at', ?)",
                    (now_iso,),
                )
                conn.commit()
                result["backed_up"] = True
                result["backup_dir"] = str(backup_dir)
                result["last_backup_at"] = now_iso
            except Exception as exc:
                result["errors"].append(f"Backup failed: {exc}")

        webhook_url = (settings.get("gsheets_webhook_url") or "").strip()
        if webhook_url:
            try:
                resp = requests.post(
                    webhook_url,
                    json={
                        "source": "Regional Trout Finder",
                        "synced_at": utc_now_iso(),
                        "latest_entry": latest_entry,
                        "total_logs": len(logs),
                    },
                    timeout=6,
                )
                resp.raise_for_status()
                now_iso = utc_now_iso()
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_gsheets_sync_at', ?)",
                    (now_iso,),
                )
                conn.commit()
                result["gsheets_synced"] = True
                result["last_gsheets_sync_at"] = now_iso
            except Exception as exc:
                result["errors"].append(f"Google Sheets webhook sync error: {exc}")

    return result