"""Threaded HTTP & REST API server for Regional Trout Finder."""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import DB_PATH, DEFAULT_RADIUS_MILES, FRONTEND_DIR
from .db import (
    export_logs_data,
    format_logs_csv,
    get_connection,
    get_settings,
    init_db,
    trigger_backup_and_sync,
    update_settings,
    utc_now_iso,
)
from .scraper import refresh_all_agencies
from .seed_data import seed_streams
from .usgs import get_usgs_conditions
from .zip_lookup import (
    estimate_drive,
    google_maps_directions_url,
    haversine_miles,
    lookup_zip,
)


def build_streams_search_response(
    db_path: Path,
    zip_code: str,
    radius_miles: float = DEFAULT_RADIUS_MILES,
    state_filter: str = "ALL",
    include_usgs: bool = True,
    allow_remote_zip: bool = True,
) -> tuple[int, dict[str, Any]]:
    with get_connection(db_path) as conn:
        origin = lookup_zip(conn, zip_code, allow_remote_fallback=allow_remote_zip)
        if not origin:
            return (
                HTTPStatus.BAD_REQUEST,
                {
                    "error": f"Could not resolve 5-digit U.S. ZIP code '{zip_code}'. Please enter a valid 5-digit U.S. ZIP code."
                },
            )

        streams_rows = conn.execute("SELECT * FROM streams").fetchall()
        ap_rows = conn.execute("SELECT * FROM access_points").fetchall()
        agency_rows = conn.execute("SELECT * FROM agency_status").fetchall()
        event_rows = conn.execute(
            "SELECT * FROM stocking_events ORDER BY id ASC"
        ).fetchall()
        log_counts_rows = conn.execute(
            "SELECT stream_id, COUNT(*) AS cnt FROM trip_logs GROUP BY stream_id"
        ).fetchall()

        ap_by_stream: dict[str, list[dict[str, Any]]] = {}
        for r in ap_rows:
            ap_by_stream.setdefault(r["stream_id"], []).append(dict(r))

        agencies_by_state = {r["state"]: dict(r) for r in agency_rows}
        events_by_stream: dict[str, list[dict[str, Any]]] = {}
        state_wide_events: dict[str, list[dict[str, Any]]] = {}
        for ev in event_rows:
            d = dict(ev)
            if d.get("stream_id"):
                events_by_stream.setdefault(d["stream_id"], []).append(d)
            else:
                state_wide_events.setdefault(d["state"], []).append(d)

        log_counts = {r["stream_id"]: r["cnt"] for r in log_counts_rows}

        matched_streams: list[dict[str, Any]] = []
        state_counts = {"WV": 0, "OH": 0, "PA": 0, "MD": 0}

        for s_row in streams_rows:
            s = dict(s_row)
            road_factor = float(s.get("road_factor") or 1.30)
            raw_aps = ap_by_stream.get(s["id"], [])

            enriched_aps: list[dict[str, Any]] = []
            for ap in raw_aps:
                dist = haversine_miles(
                    origin["lat"], origin["lon"], ap["lat"], ap["lon"]
                )
                drive = estimate_drive(dist, road_factor=road_factor)
                enriched_aps.append(
                    {
                        **ap,
                        "distance_miles": drive["straight_miles"],
                        "drive_miles": drive["drive_miles"],
                        "drive_minutes": drive["drive_minutes"],
                        "drive_time_text": drive["drive_time_text"],
                        "coordinates_text": f"{ap['lat']:.5f}, {ap['lon']:.5f}",
                        "google_maps_url": google_maps_directions_url(
                            dest_lat=ap["lat"],
                            dest_lon=ap["lon"],
                            origin_zip=origin["zip"],
                            origin_lat=origin["lat"],
                            origin_lon=origin["lon"],
                        ),
                    }
                )

            enriched_aps.sort(key=lambda a: a["distance_miles"])
            if enriched_aps:
                nearest_dist = enriched_aps[0]["distance_miles"]
                nearest_drive = {
                    "drive_miles": enriched_aps[0]["drive_miles"],
                    "drive_minutes": enriched_aps[0]["drive_minutes"],
                    "drive_time_text": enriched_aps[0]["drive_time_text"],
                }
            else:
                raw_d = haversine_miles(
                    origin["lat"], origin["lon"], s["lat"], s["lon"]
                )
                d_est = estimate_drive(raw_d, road_factor=road_factor)
                nearest_dist = d_est["straight_miles"]
                nearest_drive = d_est

            if nearest_dist <= radius_miles:
                st = s["state"]
                state_counts[st] = state_counts.get(st, 0) + 1
                if state_filter != "ALL" and st != state_filter:
                    continue

                agency = agencies_by_state.get(st, {})
                s_events = events_by_stream.get(s["id"], [])
                st_events = state_wide_events.get(st, [])[:2]

                matched_streams.append(
                    {
                        **s,
                        "distance_miles": nearest_dist,
                        "drive_miles": nearest_drive["drive_miles"],
                        "drive_minutes": nearest_drive["drive_minutes"],
                        "drive_time_text": nearest_drive["drive_time_text"],
                        "access_points": enriched_aps,
                        "trip_log_count": log_counts.get(s["id"], 0),
                        "stocking": {
                            "agency_code": agency.get("agency_code", st),
                            "agency_name": agency.get("agency_name", st),
                            "agency_status": agency.get("status", "pending"),
                            "last_refreshed_at": agency.get("last_attempt_at") or "",
                            "last_success_at": agency.get("last_success_at") or "",
                            "official_url": agency.get("official_url", ""),
                            "agency_message": agency.get("message", ""),
                            "default_schedule": s["default_stocking_schedule"],
                            "stream_events": s_events[:3],
                            "state_notices": st_events,
                        },
                    }
                )

        # Strictly sort ascending by distance across all state lines
        matched_streams.sort(key=lambda item: (item["distance_miles"], item["name"]))

        # Batch live USGS gauge fetch for visible streams
        site_ids = [
            s["usgs_site_id"] for s in matched_streams if s.get("usgs_site_id")
        ]
        usgs_map = (
            get_usgs_conditions(conn, site_ids) if (include_usgs and site_ids) else {}
        )

        for item in matched_streams:
            sid = item.get("usgs_site_id") or ""
            if sid and sid in usgs_map:
                item["usgs"] = {
                    "has_gauge": True,
                    **usgs_map[sid],
                }
            elif sid:
                item["usgs"] = {
                    "has_gauge": True,
                    "site_id": sid,
                    "site_name": item.get("usgs_site_name", ""),
                    "flow_cfs": None,
                    "gauge_height_ft": None,
                    "observed_at": "",
                    "status_label": "Loading / Check USGS Link",
                    "usgs_url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{sid}/",
                    "source": "pending",
                }
            else:
                item["usgs"] = {
                    "has_gauge": False,
                    "site_id": "",
                    "site_name": "",
                    "flow_cfs": None,
                    "gauge_height_ft": None,
                    "observed_at": "",
                    "status_label": "Ungauged Headwater / Small Creek",
                    "usgs_url": "",
                    "source": "ungauged",
                }

        total_in_radius = sum(state_counts.values())
        return (
            HTTPStatus.OK,
            {
                "origin": origin,
                "radius_miles": radius_miles,
                "state_filter": state_filter,
                "total_in_radius": total_in_radius,
                "returned_count": len(matched_streams),
                "state_counts": state_counts,
                "streams": matched_streams,
            },
        )


class TroutFinderRequestHandler(BaseHTTPRequestHandler):
    db_path: Path = DB_PATH

    def log_message(self, fmt: str, *args: Any) -> None:
        # Concise server logging
        pass

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_download(self, filename: str, content_type: str, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw.strip() else {}

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (FRONTEND_DIR / clean).resolve()
        if not str(target).startswith(str(FRONTEND_DIR.resolve())) or not target.is_file():
            target = (FRONTEND_DIR / "index.html").resolve()
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{ctype or 'text/html'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        try:
            if path == "/api/health":
                with get_connection(self.db_path) as conn:
                    s_cnt = conn.execute("SELECT COUNT(*) AS c FROM streams").fetchone()["c"]
                    z_cnt = conn.execute("SELECT COUNT(*) AS c FROM zip_codes").fetchone()["c"]
                    l_cnt = conn.execute("SELECT COUNT(*) AS c FROM trip_logs").fetchone()["c"]
                    settings = get_settings(conn)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "streams_count": s_cnt,
                        "zip_codes_count": z_cnt,
                        "trip_logs_count": l_cnt,
                        "settings": settings,
                    },
                )
                return

            if path == "/api/streams":
                zip_code = (qs.get("zip") or ["26101"])[0].strip()
                radius = float((qs.get("radius") or [str(DEFAULT_RADIUS_MILES)])[0])
                state_filter = (qs.get("state") or ["ALL"])[0].strip().upper()
                live_usgs = (qs.get("live_usgs") or ["1"])[0] != "0"
                status, payload = build_streams_search_response(
                    db_path=self.db_path,
                    zip_code=zip_code,
                    radius_miles=radius,
                    state_filter=state_filter,
                    include_usgs=live_usgs,
                )
                self._send_json(status, payload)
                return

            if path == "/api/streams/catalog":
                with get_connection(self.db_path) as conn:
                    s_rows = conn.execute(
                        "SELECT id, name, state, county, usgs_site_id, usgs_site_name FROM streams ORDER BY state, name"
                    ).fetchall()
                    ap_rows = conn.execute(
                        "SELECT id, stream_id, name, lat, lon FROM access_points ORDER BY name"
                    ).fetchall()
                ap_map: dict[str, list[dict[str, Any]]] = {}
                for ap in ap_rows:
                    ap_map.setdefault(ap["stream_id"], []).append(dict(ap))
                catalog = [
                    {**dict(s), "access_points": ap_map.get(s["id"], [])}
                    for s in s_rows
                ]
                self._send_json(HTTPStatus.OK, {"streams": catalog})
                return

            if path.startswith("/api/usgs/"):
                site_id = path.split("/api/usgs/", 1)[1].strip("/")
                if not site_id:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing USGS site_id"})
                    return
                force = (qs.get("refresh") or ["0"])[0] == "1"
                with get_connection(self.db_path) as conn:
                    cond = get_usgs_conditions(conn, [site_id], force_refresh=force)
                self._send_json(HTTPStatus.OK, {"usgs": cond.get(site_id)})
                return

            if path == "/api/agencies":
                with get_connection(self.db_path) as conn:
                    agencies = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM agency_status ORDER BY state"
                        ).fetchall()
                    ]
                    events = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM stocking_events ORDER BY state, id LIMIT 60"
                        ).fetchall()
                    ]
                self._send_json(
                    HTTPStatus.OK, {"agencies": agencies, "recent_events": events}
                )
                return

            if path == "/api/logs":
                q = (qs.get("q") or [""])[0].strip().lower()
                stream_id = (qs.get("stream_id") or [""])[0].strip()
                state_f = (qs.get("state") or [""])[0].strip().upper()
                with get_connection(self.db_path) as conn:
                    sql = "SELECT * FROM trip_logs WHERE 1=1"
                    params: list[Any] = []
                    if stream_id:
                        sql += " AND stream_id = ?"
                        params.append(stream_id)
                    if state_f and state_f != "ALL":
                        sql += " AND state = ?"
                        params.append(state_f)
                    if q:
                        like = f"%{q}%"
                        sql += (
                            " AND (LOWER(stream_name) LIKE ? OR LOWER(tackle) LIKE ? "
                            "OR LOWER(access_point_name) LIKE ? OR LOWER(fish_caught) LIKE ? "
                            "OR LOWER(notes) LIKE ?)"
                        )
                        params.extend([like, like, like, like, like])
                    sql += " ORDER BY trip_date DESC, id DESC"
                    logs = [dict(r) for r in conn.execute(sql, params).fetchall()]
                    settings = get_settings(conn)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "count": len(logs),
                        "logs": logs,
                        "last_backup_at": settings.get("last_backup_at", ""),
                        "backup_dir": settings.get("backup_dir", ""),
                    },
                )
                return

            if path == "/api/logs/export":
                fmt = (qs.get("format") or ["json"])[0].strip().lower()
                with get_connection(self.db_path) as conn:
                    logs = export_logs_data(conn)
                if fmt == "csv":
                    csv_text = format_logs_csv(logs)
                    self._send_download(
                        "regional_trout_logbook.csv",
                        "text/csv; charset=utf-8",
                        csv_text,
                    )
                else:
                    payload = {
                        "app": "Regional Trout Finder",
                        "exported_at": utc_now_iso(),
                        "count": len(logs),
                        "trip_logs": logs,
                    }
                    self._send_download(
                        "regional_trout_logbook.json",
                        "application/json; charset=utf-8",
                        json.dumps(payload, indent=2),
                    )
                return

            if path == "/api/settings":
                with get_connection(self.db_path) as conn:
                    settings = get_settings(conn)
                self._send_json(HTTPStatus.OK, {"settings": settings})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {path}"})
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)}
            )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/agencies/refresh":
                report = refresh_all_agencies(self.db_path)
                self._send_json(HTTPStatus.OK, report)
                return

            if path == "/api/logs":
                data = self._read_json_body()
                stream_id = (data.get("stream_id") or "").strip()
                trip_date = (data.get("trip_date") or "").strip()
                tackle = (data.get("tackle") or "").strip()
                fish_caught = (data.get("fish_caught") or "").strip()

                if not stream_id or not trip_date or not tackle or not fish_caught:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {
                            "error": "Date, stream, lure/spinner or fly pattern, and fish caught are required."
                        },
                    )
                    return

                access_point_id = (data.get("access_point_id") or "").strip()
                notes = (data.get("notes") or "").strip()

                def _opt_float(val: Any) -> float | None:
                    if val in (None, ""):
                        return None
                    try:
                        return round(float(val), 2)
                    except (TypeError, ValueError):
                        return None

                flow_cfs = _opt_float(data.get("flow_cfs"))
                gauge_height_ft = _opt_float(data.get("gauge_height_ft"))

                fish_count = 0
                raw_cnt = data.get("fish_count")
                if raw_cnt not in (None, ""):
                    try:
                        fish_count = max(0, int(raw_cnt))
                    except (TypeError, ValueError):
                        fish_count = 0
                else:
                    m = re.search(r"\b(\d+)\b", fish_caught)
                    if m:
                        fish_count = int(m.group(1))

                now_iso = utc_now_iso()

                with get_connection(self.db_path) as conn:
                    s_row = conn.execute(
                        "SELECT id, name, state, usgs_site_id FROM streams WHERE id = ?",
                        (stream_id,),
                    ).fetchone()
                    if not s_row:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"error": f"Unknown stream_id '{stream_id}'."},
                        )
                        return

                    ap_name = (data.get("access_point_name") or "").strip()
                    if access_point_id:
                        ap_row = conn.execute(
                            "SELECT name FROM access_points WHERE id = ?",
                            (access_point_id,),
                        ).fetchone()
                        if ap_row:
                            ap_name = ap_row["name"]

                    # Auto-populate live USGS flow & gauge height if omitted and stream has a gauge
                    if (
                        flow_cfs is None
                        and gauge_height_ft is None
                        and s_row["usgs_site_id"]
                    ):
                        cond = get_usgs_conditions(conn, [s_row["usgs_site_id"]]).get(
                            s_row["usgs_site_id"]
                        )
                        if cond:
                            flow_cfs = cond.get("flow_cfs")
                            gauge_height_ft = cond.get("gauge_height_ft")

                    cur = conn.execute(
                        """
                        INSERT INTO trip_logs
                        (trip_date, stream_id, stream_name, state, access_point_id, access_point_name,
                         flow_cfs, gauge_height_ft, tackle, fish_caught, fish_count, notes, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            trip_date,
                            s_row["id"],
                            s_row["name"],
                            s_row["state"],
                            access_point_id,
                            ap_name,
                            flow_cfs,
                            gauge_height_ft,
                            tackle,
                            fish_caught,
                            fish_count,
                            notes,
                            now_iso,
                            now_iso,
                        ),
                    )
                    log_id = cur.lastrowid
                    conn.commit()
                    created = dict(
                        conn.execute(
                            "SELECT * FROM trip_logs WHERE id = ?", (log_id,)
                        ).fetchone()
                    )

                sync_res = trigger_backup_and_sync(self.db_path, latest_entry=created)
                self._send_json(
                    HTTPStatus.CREATED,
                    {"log": created, "sync": sync_res},
                )
                return

            if path == "/api/logs/import":
                data = self._read_json_body()
                entries = data.get("trip_logs") if isinstance(data, dict) else data
                if not isinstance(entries, list):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Expected JSON object with 'trip_logs' array."},
                    )
                    return

                imported = 0
                now_iso = utc_now_iso()
                with get_connection(self.db_path) as conn:
                    for item in entries:
                        if not isinstance(item, dict):
                            continue
                        t_date = str(item.get("trip_date") or "").strip()
                        s_id = str(item.get("stream_id") or "").strip()
                        tackle = str(item.get("tackle") or "").strip()
                        fish = str(item.get("fish_caught") or "").strip()
                        if not (t_date and s_id and tackle and fish):
                            continue
                        dup = conn.execute(
                            """
                            SELECT id FROM trip_logs
                            WHERE trip_date = ? AND stream_id = ? AND tackle = ? AND fish_caught = ?
                            """,
                            (t_date, s_id, tackle, fish),
                        ).fetchone()
                        if dup:
                            continue
                        conn.execute(
                            """
                            INSERT INTO trip_logs
                            (trip_date, stream_id, stream_name, state, access_point_id, access_point_name,
                             flow_cfs, gauge_height_ft, tackle, fish_caught, fish_count, notes, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                t_date,
                                s_id,
                                item.get("stream_name") or s_id,
                                item.get("state") or "",
                                item.get("access_point_id") or "",
                                item.get("access_point_name") or "",
                                item.get("flow_cfs"),
                                item.get("gauge_height_ft"),
                                tackle,
                                fish,
                                int(item.get("fish_count") or 0),
                                item.get("notes") or "",
                                item.get("created_at") or now_iso,
                                now_iso,
                            ),
                        )
                        imported += 1
                    conn.commit()
                sync_res = trigger_backup_and_sync(self.db_path)
                self._send_json(
                    HTTPStatus.OK,
                    {"imported": imported, "sync": sync_res},
                )
                return

            if path == "/api/settings":
                data = self._read_json_body()
                with get_connection(self.db_path) as conn:
                    updated = update_settings(conn, data)
                sync_res = trigger_backup_and_sync(self.db_path)
                self._send_json(
                    HTTPStatus.OK, {"settings": updated, "sync": sync_res}
                )
                return

            if path == "/api/backup/run":
                sync_res = trigger_backup_and_sync(self.db_path)
                self._send_json(HTTPStatus.OK, {"sync": sync_res})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {path}"})
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)}
            )

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/logs/"):
            raw_id = path.split("/api/logs/", 1)[1].strip("/")
            if not raw_id.isdigit():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid log ID"})
                return
            with get_connection(self.db_path) as conn:
                cur = conn.execute(
                    "DELETE FROM trip_logs WHERE id = ?", (int(raw_id),)
                )
                conn.commit()
                deleted = cur.rowcount
            sync_res = trigger_backup_and_sync(self.db_path)
            self._send_json(
                HTTPStatus.OK, {"deleted": deleted, "sync": sync_res}
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})


def create_app_server(
    host: str = "0.0.0.0",
    port: int = 8080,
    db_path: Path = DB_PATH,
) -> ThreadingHTTPServer:
    init_db(db_path)
    with get_connection(db_path) as conn:
        seed_streams(conn)
    TroutFinderRequestHandler.db_path = db_path
    return ThreadingHTTPServer((host, port), TroutFinderRequestHandler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Regional Trout Finder Web Server")
    parser.add_argument("--host", default="0.0.0.0", help="Host interface to bind")
    parser.add_argument("--port", type=int, default=8080, help="TCP port to listen on")
    parser.add_argument(
        "--refresh-stocking",
        action="store_true",
        help="Refresh state DNR stocking statuses on startup",
    )
    args = parser.parse_args()

    init_db(DB_PATH)
    with get_connection(DB_PATH) as conn:
        seed_streams(conn)

    if args.refresh_stocking:
        refresh_all_agencies(DB_PATH)

    server = create_app_server(host=args.host, port=args.port, db_path=DB_PATH)
    print(f"Regional Trout Finder listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
