"""Live USGS Water Services API client (00060 Discharge CFS, 00065 Gauge Height ft) with SQLite cache."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

import requests

from .config import USGS_CACHE_TTL_SECONDS

USGS_IV_URL = "https://waterservices.usgs.gov/nwis/iv/"


def classify_flow_condition(flow_cfs: float | None) -> str:
    """Return an angler-friendly condition summary based on discharge."""
    if flow_cfs is None:
        return "Stage Only / Check Gauge"
    if flow_cfs <= 0:
        return "Unavailable"
    if flow_cfs < 45:
        return "Low & Clear (Stealth Tackle)"
    if flow_cfs <= 450:
        return "Prime Wading Flow"
    if flow_cfs <= 950:
        return "Elevated / Bank & Heavy Spinners"
    return "High Water — Use Caution"


def parse_usgs_iv_payload(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Parse USGS WaterML JSON payload into {site_id: {flow_cfs, gauge_height_ft, observed_at, site_name}}."""
    parsed: dict[str, dict[str, Any]] = {}
    ts_list = (payload.get("value") or {}).get("timeSeries") or []
    for ts in ts_list:
        source_info = ts.get("sourceInfo") or {}
        site_codes = source_info.get("siteCode") or []
        if not site_codes:
            continue
        site_id = str(site_codes[0].get("value", "")).strip()
        if not site_id:
            continue

        entry = parsed.setdefault(
            site_id,
            {
                "site_id": site_id,
                "site_name": source_info.get("siteName", ""),
                "flow_cfs": None,
                "gauge_height_ft": None,
                "observed_at": "",
            },
        )

        var_codes = (ts.get("variable") or {}).get("variableCode") or []
        param_cd = str(var_codes[0].get("value", "")) if var_codes else ""
        no_data = (ts.get("variable") or {}).get("noDataValue", -999999.0)

        values_blocks = ts.get("values") or []
        latest_val = None
        latest_dt = ""
        for block in values_blocks:
            pts = block.get("value") or []
            if pts:
                pt = pts[-1]
                raw_v = pt.get("value")
                try:
                    num = float(raw_v)
                    if num != no_data and num > -99990:
                        latest_val = num
                        latest_dt = pt.get("dateTime", "")
                except (TypeError, ValueError):
                    continue

        if latest_val is not None:
            if param_cd == "00060":
                entry["flow_cfs"] = round(latest_val, 1)
            elif param_cd == "00065":
                entry["gauge_height_ft"] = round(latest_val, 2)
            if latest_dt and latest_dt > entry["observed_at"]:
                entry["observed_at"] = latest_dt

    for site_id, item in parsed.items():
        item["status_label"] = classify_flow_condition(item["flow_cfs"])
    return parsed


def get_usgs_conditions(
    conn: sqlite3.Connection,
    site_ids: list[str],
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetch live USGS discharge (CFS) & gauge height (ft) for given site IDs, utilizing a short SQLite TTL cache."""
    clean_ids = sorted({s.strip() for s in site_ids if s and s.strip()})
    if not clean_ids:
        return {}

    now = time.time()
    results: dict[str, dict[str, Any]] = {}
    to_fetch: list[str] = []

    placeholders = ",".join("?" for _ in clean_ids)
    cached_rows = conn.execute(
        f"SELECT * FROM usgs_cache WHERE site_id IN ({placeholders})",
        clean_ids,
    ).fetchall()
    cached_map = {r["site_id"]: dict(r) for r in cached_rows}

    for sid in clean_ids:
        cached = cached_map.get(sid)
        if (
            not force_refresh
            and cached
            and (now - float(cached.get("fetched_at") or 0)) < USGS_CACHE_TTL_SECONDS
        ):
            results[sid] = {
                "site_id": sid,
                "site_name": cached["site_name"],
                "flow_cfs": cached["flow_cfs"],
                "gauge_height_ft": cached["gauge_height_ft"],
                "observed_at": cached["observed_at"],
                "status_label": cached["status_label"],
                "usgs_url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{sid}/",
                "source": "cache",
            }
        else:
            to_fetch.append(sid)

    if to_fetch:
        try:
            resp = requests.get(
                USGS_IV_URL,
                params={
                    "format": "json",
                    "sites": ",".join(to_fetch),
                    "parameterCd": "00060,00065",
                    "siteStatus": "all",
                },
                headers={"Accept": "application/json", "User-Agent": "RegionalTroutFinder/1.0"},
                timeout=9,
            )
            resp.raise_for_status()
            parsed = parse_usgs_iv_payload(resp.json())
            fetch_ts = time.time()

            for sid in to_fetch:
                item = parsed.get(sid)
                if item:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO usgs_cache
                        (site_id, site_name, flow_cfs, gauge_height_ft, observed_at, status_label, fetched_at, raw_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sid,
                            item["site_name"],
                            item["flow_cfs"],
                            item["gauge_height_ft"],
                            item["observed_at"],
                            item["status_label"],
                            fetch_ts,
                            json.dumps(item),
                        ),
                    )
                    results[sid] = {
                        **item,
                        "usgs_url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{sid}/",
                        "source": "live",
                    }
                elif sid in cached_map:
                    c = cached_map[sid]
                    results[sid] = {
                        "site_id": sid,
                        "site_name": c["site_name"],
                        "flow_cfs": c["flow_cfs"],
                        "gauge_height_ft": c["gauge_height_ft"],
                        "observed_at": c["observed_at"],
                        "status_label": c["status_label"] or "Cached Reading",
                        "usgs_url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{sid}/",
                        "source": "stale_cache",
                    }
                else:
                    results[sid] = {
                        "site_id": sid,
                        "site_name": "",
                        "flow_cfs": None,
                        "gauge_height_ft": None,
                        "observed_at": "",
                        "status_label": "Gauge Offline / Seasonal",
                        "usgs_url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{sid}/",
                        "source": "unavailable",
                    }
            conn.commit()
        except Exception as exc:
            # Graceful fallback to last cached reading or clear direct USGS gauge link
            for sid in to_fetch:
                if sid in cached_map:
                    c = cached_map[sid]
                    results[sid] = {
                        "site_id": sid,
                        "site_name": c["site_name"],
                        "flow_cfs": c["flow_cfs"],
                        "gauge_height_ft": c["gauge_height_ft"],
                        "observed_at": c["observed_at"],
                        "status_label": f"{c['status_label']} (Cached)",
                        "usgs_url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{sid}/",
                        "source": "fallback_cache",
                    }
                else:
                    results[sid] = {
                        "site_id": sid,
                        "site_name": "",
                        "flow_cfs": None,
                        "gauge_height_ft": None,
                        "observed_at": "",
                        "status_label": f"USGS API Unreachable ({type(exc).__name__})",
                        "usgs_url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{sid}/",
                        "source": "error_fallback",
                    }

    return results
