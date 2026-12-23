"""Multi-state DNR trout stocking fetcher/scraper (WVDNR, PFBC, MDDNR, ODNR) with SQLite & JSON caching and graceful fallback."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import os
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import requests

from .config import AGENCIES, DB_PATH, STOCKING_CACHE_JSON
from .db import get_connection, init_db, utc_now_iso
from .seed_data import STREAMS_CATALOG, seed_streams
from .wv_stocking import fetch_wv_stocking
from .md_stocking import fetch_md_stocking, exclude_conflicts

_REFRESH_LOCK = threading.Lock()

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 RegionalTroutFinder/1.0"
)

DATE_PATTERNS = [
    re.compile(
        r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
        r"\.?\s+\d{1,2}(?:,\s*\d{4})?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"),
    re.compile(r"\b202\d-\d{2}-\d{2}\b"),
]


class StructuredTextExtractor(HTMLParser):
    """Extract clean table rows, list items, headings, and paragraphs from agency HTML pages."""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self.title = ""
        self._in_title = False
        self._in_cell = False
        self._current_cell: list[str] = []
        self._current_row: list[str] = []
        self.rows: list[list[str]] = []
        self._block_tag: str | None = None
        self._current_block: list[str] = []
        self.blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if t == "title":
            self._in_title = True
        elif t == "tr":
            self._current_row = []
        elif t in ("td", "th"):
            self._in_cell = True
            self._current_cell = []
        elif t in ("li", "p", "h1", "h2", "h3", "h4"):
            self._block_tag = t
            self._current_block = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if t == "title":
            self._in_title = False
        elif t in ("td", "th") and self._in_cell:
            cell_text = " ".join("".join(self._current_cell).split())
            if cell_text:
                self._current_row.append(cell_text)
            self._in_cell = False
        elif t == "tr":
            if self._current_row:
                self.rows.append(self._current_row)
            self._current_row = []
        elif t == self._block_tag:
            text = " ".join("".join(self._current_block).split())
            if len(text) >= 12:
                self.blocks.append(text)
            self._block_tag = None
            self._current_block = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self.title += data
        if self._in_cell:
            self._current_cell.append(data)
        elif self._block_tag:
            self._current_block.append(data)


def _extract_date(text: str) -> str:
    for pat in DATE_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(0)
    return ""


STREAM_ALIASES: dict[str, list[str]] = {
    "wv-elk-sutton": ["elk river", "sutton"],
    "wv-cranberry": ["cranberry river", "cranberry"],
    "wv-williams": ["williams river"],
    "wv-shavers-fork": ["shavers fork"],
    "wv-nf-potomac": ["north fork south branch", "north fork of south branch"],
    "wv-tygart-tailwater": ["tygart valley", "tygart tailwater", "tygart"],
    "oh-licking-dillon": ["licking river", "dillon"],
    "oh-clear-fork-mohican": ["clear fork", "mohican"],
    "oh-apple-creek": ["apple creek", "grosjean"],
    "oh-mad-river": ["mad river"],
    "oh-chagrin-river": ["chagrin river"],
    "pa-dunbar-creek": ["dunbar creek"],
    "pa-yough-confluence": ["youghiogheny river", "confluence"],
    "pa-laurel-hill": ["laurel hill creek"],
    "pa-neshannock": ["neshannock creek"],
    "pa-oil-creek": ["oil creek"],
    "pa-spring-creek": ["spring creek"],
    "md-yough-friendsville": ["youghiogheny", "friendsville", "hoyes"],
    "md-bear-creek": ["bear creek"],
    "md-savage-tailwater": ["savage river", "savage"],
    "md-nb-potomac": ["north branch potomac", "n. br. potomac", "jennings randolph", "barnum"],
    "md-casselman": ["casselman"],
    "md-gunpowder-tailwater": ["gunpowder"],
}


def _build_stream_keywords(state: str, catalog=None) -> list[tuple[str, str, list[str]]]:
    """Return [(stream_id, canonical_name, match_phrases)] for streams in the given state."""
    items = []
    for s in (STREAMS_CATALOG if catalog is None else catalog):
        if s["state"] != state:
            continue
        base_name = s["name"].split("(")[0].strip()
        phrases = []  # Avoid ambiguous town and partial-name aliases.
        if base_name.lower() not in phrases:
            phrases.insert(0, base_name.lower())
        items.append((s["id"], s["name"], phrases))
    return items


def parse_agency_html(
    state: str,
    agency_code: str,
    html: str,
    source_url: str,
    fetched_at: str,
    catalog=None,
) -> tuple[list[dict[str, Any]], str]:
    """Parse agency HTML into structured stocking events and an agency summary message."""
    parser = StructuredTextExtractor()
    parser.feed(html)

    keywords = _build_stream_keywords(state, catalog)
    events: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    candidates: list[str] = []
    for row in parser.rows:
        joined = " | ".join(row)
        if len(joined) >= 6:
            candidates.append(joined)
    candidates.extend(parser.blocks)

    trout_terms = (
        "trout",
        "stock",
        "release",
        "rainbow",
        "brown",
        "brook",
        "golden",
        "tailwater",
        "river",
        "creek",
        " fork",
        "falls",
        " rb",
        "bn",
        "ct",
    )

    for line in candidates:
        low = line.lower()
        matched_stream_id = None
        matched_water_name = ""
        if re.search(r"\b(lake|pond|reservoir)\b", low):
            continue
        matches = [(sid, name) for sid, name, phrases in keywords
                   if any(re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", low) for p in phrases)]
        if len(matches) == 1:
            matched_stream_id, matched_water_name = matches[0]

        if not matched_stream_id and not any(term in low for term in trout_terms):
            continue

        found_date = _extract_date(line)
        if found_date and (matched_stream_id or ("stock" in low or "trout" in low or "release" in low)):
            water_label = matched_water_name or f"{agency_code} Statewide Update"
            snippet = line[:210] + ("..." if len(line) > 210 else "")
            dedup_key = (water_label, found_date, line)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            events.append(
                {
                    "stream_id": matched_stream_id,
                    "state": state,
                    "water_name": water_label,
                    "county": "",
                    "species": "Trout",
                    "stocked_date": found_date,
                    "status_text": snippet,
                    "source": agency_code,
                    "source_url": source_url,
                    "fetched_at": fetched_at,
                }
            )

    page_title = " ".join(parser.title.split())[:100] or f"{agency_code} Stocking Portal"
    return events, page_title


def fetch_single_agency(state: str, meta: dict[str, Any], timeout: int = 12, catalog=None) -> dict[str, Any]:
    """Fetch & parse a single state wildlife agency's stocking page with graceful fallback."""
    fetched_at = utc_now_iso()
    agency_code = meta["code"]
    official_url = meta["official_url"]
    last_error = ""
    if state == "WV":
        return fetch_wv_stocking(meta, catalog if catalog is not None else STREAMS_CATALOG, fetched_at, timeout)

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
    )

    for url in meta["scrape_urls"]:
        try:
            resp = session.get(url, timeout=timeout, allow_redirects=True)
            if resp.status_code >= 400:
                last_error = f"HTTP {resp.status_code} from {url}"
                continue

            events, page_title = parse_agency_html(
                state=state,
                agency_code=agency_code,
                html=resp.text,
                source_url=resp.url or url,
                fetched_at=fetched_at,
                catalog=catalog,
            )

            if events:
                return {
                    "state": state,
                    "agency_code": agency_code,
                    "agency_name": meta["name"],
                    "official_url": official_url,
                    "scrape_url": resp.url or url,
                    "status": "live",
                    "last_attempt_at": fetched_at,
                    "last_success_at": fetched_at,
                    "records_found": len(events),
                    "message": f"Parsed {page_title} ({len(events)} dated notices; completion not verified).",
                    "events": events,
                }
            else:
                last_error = "Page reached but no dated notices parsed"
                continue
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"

    return {
        "state": state,
        "agency_code": agency_code,
        "agency_name": meta["name"],
        "official_url": official_url,
        "scrape_url": meta["scrape_urls"][0],
        "status": "fallback",
        "last_attempt_at": fetched_at,
        "last_success_at": None,
        "records_found": 0,
        "message": (
            f"Source temporarily unreachable or blocked ({last_error[:110]}). "
            f"Using cached schedule notes with direct fallback link to {agency_code}."
        ),
        "events": [],
    }


def refresh_all_agencies(
    db_path: Path | None = None,
    json_cache_path: Path | None = None,
    *, states=None,
) -> dict[str, Any]:
    with _REFRESH_LOCK:
        return _refresh_impl(db_path, json_cache_path, states)

def _refresh_impl(db_path, json_cache_path, states):
    """Refresh WV and MD completed stocking reports; preserve PA schedules and OH references."""
    init_db(db_path)
    refreshed_at = utc_now_iso()
    summary_by_state: dict[str, Any] = {}

    with closing(get_connection(db_path)) as conn, conn:
        seed_streams(conn)
        catalog = [dict(r) for r in conn.execute("SELECT id, name, state, county, water_type, is_stocked FROM streams")]

        for state, meta in AGENCIES.items():
            if states is not None and state not in states:
                continue
            if state in ("PA", "OH"):
                # PA has a dedicated scheduler; OH uses reviewed annual references only.
                continue
            if state == "MD":
                mapping_path = Path(db_path or DB_PATH).parent / "md_stocking_locations.json"
                res = fetch_md_stocking(meta, catalog, refreshed_at, mapping_path)
                if res["events"]:
                    prior = [dict(r) for r in conn.execute("SELECT stream_id,stocked_date,status_text FROM stocking_events WHERE state='MD' AND source='MDDNR'")]
                    res["events"], held = exclude_conflicts(res["events"], prior)
                    res["records_found"] = len(res["events"])
                    if held:
                        res["message"] += f" {held} revised or ambiguous same-day reports held."
            else:
                res = fetch_single_agency(state, meta, catalog=catalog)
            prev = conn.execute(
                "SELECT last_success_at, records_found FROM agency_status WHERE state = ?",
                (state,),
            ).fetchone()

            last_success = res["last_success_at"] or (prev["last_success_at"] if prev else None)

            if res["events"]:
                conn.executemany(
                    """
                    INSERT INTO stocking_events
                    (stream_id, state, water_name, county, species, stocked_date, status_text, source, source_url, fetched_at)
                    SELECT :stream_id, :state, :water_name, :county, :species, :stocked_date, :status_text, :source, :source_url, :fetched_at
                    WHERE NOT EXISTS (SELECT 1 FROM stocking_events WHERE state=:state
                    AND stocked_date=:stocked_date AND source=:source AND
                    ((:state='WV' AND :stream_id IS NOT NULL AND stream_id=:stream_id)
                    OR (:state='MD' AND stream_id=:stream_id AND status_text=:status_text)
                    OR (:state NOT IN ('WV','MD') AND water_name=:water_name AND status_text=:status_text)))
                    """,
                    res["events"],
                )
                records_count = conn.execute("SELECT COUNT(*) FROM stocking_events WHERE state=?", (state,)).fetchone()[0]
            else:
                existing_cnt = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM stocking_events WHERE state = ?",
                    (state,),
                ).fetchone()
                records_count = existing_cnt["cnt"] if existing_cnt else 0

            conn.execute(
                """
                INSERT OR REPLACE INTO agency_status
                (state, agency_code, agency_name, official_url, scrape_url, status,
                 last_attempt_at, last_success_at, records_found, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    state,
                    res["agency_code"],
                    res["agency_name"],
                    res["official_url"],
                    res["scrape_url"],
                    res["status"],
                    res["last_attempt_at"],
                    last_success,
                    records_count,
                    res["message"],
                ),
            )
            summary_by_state[state] = {
                k: v for k, v in res.items() if k != "events"
            }
            summary_by_state[state]["cached_records"] = records_count
            conn.commit()

        conn.commit()

        for old in conn.execute("SELECT * FROM agency_status"):
            if old["state"] not in summary_by_state:
                data = dict(old)
                data["cached_records"] = data["records_found"]
                summary_by_state[old["state"]] = data

        all_events = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM stocking_events ORDER BY state, id"
            ).fetchall()
        ]

    payload = {
        "refreshed_at": refreshed_at,
        "agencies": summary_by_state,
        "events_count": len(all_events),
        "events": all_events,
    }
    target_json = Path(json_cache_path) if json_cache_path else STOCKING_CACHE_JSON
    target_json.parent.mkdir(parents=True, exist_ok=True)
    temp = target_json.with_name(target_json.name + ".tmp")
    temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(temp, target_json)
    return payload


if __name__ == "__main__":
    report = refresh_all_agencies(DB_PATH)
    print(f"Refreshed stocking cache at {report['refreshed_at']}:")
    for st, info in report["agencies"].items():
        print(
            f"  [{st}] {info['agency_code']} -> status={info['status']} | "
            f"records={info['cached_records']} | fallback={info['official_url']}"
        )
        print(f"       {info['message']}")