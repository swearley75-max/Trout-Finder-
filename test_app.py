"""End-to-end automated unit & HTTP integration tests for Regional Trout Finder."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from backend.db import get_connection, init_db
from backend.scraper import parse_agency_html, refresh_all_agencies
from backend.seed_data import seed_streams
from backend.server import build_streams_search_response, create_app_server
from backend.usgs import parse_usgs_iv_payload


class RegionalTroutFinderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.tmp_path = Path(cls._tmpdir.name)
        cls.db_path = cls.tmp_path / "test_trout.db"
        cls.backup_dir = cls.tmp_path / "backups"

        init_db(cls.db_path, load_zips=True)
        with get_connection(cls.db_path) as conn:
            seed_streams(conn)
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('backup_dir', ?)",
                (str(cls.backup_dir),),
            )
            conn.commit()

        cls.server = create_app_server(host="127.0.0.1", port=0, db_path=cls.db_path)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls._tmpdir.cleanup()

    def _http_json(self, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_01_zip_26101_returns_all_four_states_sorted_by_distance(self) -> None:
        status, payload = build_streams_search_response(
            db_path=self.db_path,
            zip_code="26101",
            radius_miles=200.0,
            state_filter="ALL",
            include_usgs=False,
            allow_remote_zip=False,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["origin"]["zip"], "26101")
        self.assertEqual(payload["origin"]["city"], "Parkersburg")
        self.assertEqual(payload["origin"]["state"], "WV")

        streams = payload["streams"]
        self.assertGreaterEqual(len(streams), 16)

        states_present = {s["state"] for s in streams}
        self.assertEqual(states_present, {"WV", "OH", "PA", "MD"})

        distances = [s["distance_miles"] for s in streams]
        self.assertEqual(distances, sorted(distances))
        self.assertTrue(all(d <= 200.0 for d in distances))

        # Verify every stream has public access points with Google Maps directions links
        for s in streams:
            self.assertGreaterEqual(len(s["access_points"]), 2)
            for ap in s["access_points"]:
                self.assertIn("https://www.google.com/maps/dir/?", ap["google_maps_url"])
                self.assertIn("travelmode=driving", ap["google_maps_url"])

    def test_02_usgs_parser_extracts_cfs_and_gauge_height(self) -> None:
        sample_usgs = {
            "value": {
                "timeSeries": [
                    {
                        "sourceInfo": {
                            "siteName": "ELK RIVER AT SUTTON, WV",
                            "siteCode": [{"value": "03195500"}],
                        },
                        "variable": {
                            "variableCode": [{"value": "00060"}],
                            "noDataValue": -999999.0,
                        },
                        "values": [
                            {
                                "value": [
                                    {
                                        "value": "245.0",
                                        "dateTime": "2026-12-15T12:00:00.000-05:00",
                                    }
                                ]
                            }
                        ],
                    },
                    {
                        "sourceInfo": {
                            "siteName": "ELK RIVER AT SUTTON, WV",
                            "siteCode": [{"value": "03195500"}],
                        },
                        "variable": {
                            "variableCode": [{"value": "00065"}],
                            "noDataValue": -999999.0,
                        },
                        "values": [
                            {
                                "value": [
                                    {
                                        "value": "3.82",
                                        "dateTime": "2026-12-15T12:00:00.000-05:00",
                                    }
                                ]
                            }
                        ],
                    },
                ]
            }
        }
        parsed = parse_usgs_iv_payload(sample_usgs)
        self.assertIn("03195500", parsed)
        self.assertEqual(parsed["03195500"]["flow_cfs"], 245.0)
        self.assertEqual(parsed["03195500"]["gauge_height_ft"], 3.82)
        self.assertEqual(parsed["03195500"]["status_label"], "Prime Wading Flow")

    def test_03_scraper_parsing_and_graceful_fallback(self) -> None:
        sample_html = """
        <html><head><title>WVDNR Trout Stocking Report</title></head>
        <body>
          <table>
            <tr><td>Cranberry River</td><td>Nicholas</td><td>Dec 12, 2026</td><td>Stocked Rainbow &amp; Brown Trout</td></tr>
            <tr><td>Elk River</td><td>Braxton</td><td>Dec 10, 2026</td><td>Tailwater Trout Release Completed</td></tr>
          </table>
        </body></html>
        """
        events, title = parse_agency_html(
            "WV", "WVDNR", sample_html, "https://wvdnr.gov/fishing/fish-stocking/", "2026-12-15T17:00:00Z"
        )
        self.assertEqual(title, "WVDNR Trout Stocking Report")
        self.assertGreaterEqual(len(events), 2)
        matched_ids = {e["stream_id"] for e in events}
        self.assertIn("wv-cranberry", matched_ids)
        self.assertIn("wv-elk-sutton", matched_ids)

        # Simulate network unreachable to confirm graceful fallback
        with patch("backend.scraper.requests.Session.get", side_effect=ConnectionError("Simulated timeout")):
            cache_json = self.tmp_path / "stocking_cache.json"
            report = refresh_all_agencies(db_path=self.db_path, json_cache_path=cache_json)
            self.assertTrue(cache_json.exists())
            for st in ("WV", "PA", "MD", "OH"):
                self.assertEqual(report["agencies"][st]["status"], "fallback")
                self.assertTrue(report["agencies"][st]["official_url"].startswith("https://"))

    def test_04_trip_logbook_crud_filter_export_and_drive_backup(self) -> None:
        status, created = self._http_json(
            "/api/logs",
            method="POST",
            body={
                "trip_date": "2026-12-15",
                "stream_id": "wv-elk-sutton",
                "access_point_id": "wv-elk-sutton-tailwater",
                "flow_cfs": 218.5,
                "gauge_height_ft": 3.64,
                "tackle": "#4 Gold Panther Martin Spinner",
                "fish_caught": "5 Rainbow Trout (12-15 in)",
                "notes": "Prime green water below USACE pier; easy gravel bar wading.",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["log"]["stream_name"], "Elk River (Sutton Dam Tailwater)")
        self.assertTrue(created["sync"]["backed_up"])
        self.assertTrue((self.backup_dir / "trout_finder_backup.db").exists())
        self.assertTrue((self.backup_dir / "trip_logs_latest.json").exists())

        # Filter by tackle
        st_q, filtered = self._http_json("/api/logs?q=Panther")
        self.assertEqual(st_q, 200)
        self.assertEqual(filtered["count"], 1)

        st_empty, empty = self._http_json("/api/logs?q=NonExistentFlyPattern")
        self.assertEqual(st_empty, 200)
        self.assertEqual(empty["count"], 0)

        # Verify JSON and CSV export endpoints
        with urlopen(f"{self.base_url}/api/logs/export?format=json", timeout=10) as r_json:
            exported_json = json.loads(r_json.read().decode("utf-8"))
            self.assertEqual(exported_json["count"], 1)

        with urlopen(f"{self.base_url}/api/logs/export?format=csv", timeout=10) as r_csv:
            csv_text = r_csv.read().decode("utf-8")
            rows = list(csv.DictReader(io.StringIO(csv_text)))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["tackle"], "#4 Gold Panther Martin Spinner")


if __name__ == "__main__":
    unittest.main()
