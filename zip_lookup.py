"""5-digit U.S. ZIP code lookup, Haversine distance, drive-time estimation, and Google Maps URLs."""

from __future__ import annotations

import math
import re
import sqlite3
from typing import Any
from urllib.parse import urlencode

import requests

ZIP_RE = re.compile(r"^\d{5}$")
EARTH_RADIUS_MILES = 3958.7613


def lookup_zip(conn: sqlite3.Connection, zip_code: str, allow_remote_fallback: bool = True) -> dict[str, Any] | None:
    """Resolve any 5-digit U.S. ZIP code to {zip, city, state, county, lat, lon}."""
    cleaned = (zip_code or "").strip()
    if "-" in cleaned:
        cleaned = cleaned.split("-", 1)[0].strip()
    if not ZIP_RE.match(cleaned):
        return None

    row = conn.execute(
        "SELECT zip, city, state, county, lat, lon FROM zip_codes WHERE zip = ?",
        (cleaned,),
    ).fetchone()
    if row:
        return dict(row)

    # Fallback for PO-Box-only or newly assigned USPS ZIP codes not in Census ZCTAs
    if allow_remote_fallback:
        try:
            resp = requests.get(f"https://api.zippopotam.us/us/{cleaned}", timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                places = data.get("places") or []
                if places:
                    p = places[0]
                    record = {
                        "zip": cleaned,
                        "city": p.get("place name", "Unknown"),
                        "state": p.get("state abbreviation", ""),
                        "county": "",
                        "lat": float(p["latitude"]),
                        "lon": float(p["longitude"]),
                    }
                    conn.execute(
                        "INSERT OR REPLACE INTO zip_codes (zip, city, state, county, lat, lon) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            record["zip"],
                            record["city"],
                            record["state"],
                            record["county"],
                            record["lat"],
                            record["lon"],
                        ),
                    )
                    conn.commit()
                    return record
        except Exception:
            pass
    return None


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in miles between two WGS84 coordinates."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def estimate_drive(straight_miles: float, road_factor: float = 1.32) -> dict[str, Any]:
    """Estimate road driving miles and travel duration from straight-line radius distance."""
    road_miles = round(straight_miles * max(1.12, road_factor), 1)
    # Short local drives average slower speeds; interstate/regional approaches average ~48 mph
    avg_mph = 38.0 if road_miles < 25 else (44.0 if road_miles < 75 else 49.0)
    minutes = max(3, int(round((road_miles / avg_mph) * 60.0)))
    hours, rem = divmod(minutes, 60)
    if hours > 0:
        formatted = f"{hours} hr {rem} min" if rem else f"{hours} hr"
    else:
        formatted = f"{rem} min"
    return {
        "straight_miles": round(straight_miles, 1),
        "drive_miles": road_miles,
        "drive_minutes": minutes,
        "drive_time_text": formatted,
    }


def google_maps_directions_url(
    dest_lat: float,
    dest_lon: float,
    origin_zip: str | None = None,
    origin_lat: float | None = None,
    origin_lon: float | None = None,
) -> str:
    """Build universal one-tap Google Maps turn-by-turn directions URL."""
    params: dict[str, str] = {
        "api": "1",
        "destination": f"{dest_lat:.5f},{dest_lon:.5f}",
        "travelmode": "driving",
    }
    if origin_lat is not None and origin_lon is not None:
        params["origin"] = f"{origin_lat:.5f},{origin_lon:.5f}"
    elif origin_zip:
        params["origin"] = origin_zip
    return f"https://www.google.com/maps/dir/?{urlencode(params)}"
