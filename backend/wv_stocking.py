"""WVDNR completed stocking reports; exact stream names and reviewed aliases only."""
from __future__ import annotations

import re
from collections import defaultdict, Counter
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

import requests

SOURCE = 'https://wvdnr.gov/fishing/fish-stocking/'
LOADER = 'https://wvdnr.gov/remote-table.js?x=1'
ALIASES = {
    'North Fork South Branch':'wv-gis-4e5a873f3ef33e68',
    'South Branch (Franklin)':'wv-gis-e43c82c8fd44e9b2',
    'Elk River (Randolph, Webster)':'wv-gis-0e1aa8173f45d03d',
    'South Branch (Smoke Hole)':'wv-gis-222b4cebf1629191',
    'Cranberry River':'wv-gis-851362c48126a011',
    'Williams River':'wv-gis-2ba24e5bcec2e193',
    'West Fork Greenbrier River':'wv-gis-d8d94f59fa81a5ab',
    'Sutton Tailwaters':'wv-elk-sutton',
    'East River':'wv-gis-686a80c7225d0d97',
    'Middle Creek (Berkeley)':'wv-gis-04d471095d757bb5',
    'Left Fork Right Fork Buckhannon River':'wv-gis-b0117aca594a416a',
    'North Fork Cherry River':'wv-gis-716c4d5040c79d8e',
    'North Fork Patterson Creek':'wv-gis-95dbe12fe07e7ac2',
    'South Fork Cherry River':'wv-gis-c023a4dc0546d0b3',
    'Greenbrier River (Durbin)':'wv-gis-52ec521b9c1706de',
    'South Branch (C&R)':'wv-gis-f20587035c486682',
    'Tygart Lake Tailwaters':'wv-tygart-tailwater',
    'North Fork Lunice':'wv-gis-c94d0abccbdb643e',
    'Left Fork Holly River':'wv-gis-bfd8e34521c570ac',
    'South Branch (Petersburg)':'wv-gis-eba1641354c1a843',
    'Middle Fork River':'wv-gis-b7ff4b0fb0ca5482',
    'Right Fork Buckhannon River':'wv-gis-afedc9cf45116212',
}
FLOWING = {'stream','creek','river','run','branch','fork','tributary','tailwater'}
CURATED_WV = {'wv-elk-sutton','wv-cranberry','wv-williams','wv-nf-potomac','wv-tygart-tailwater','wv-shavers-fork'}

def norm(value):
    return ' '.join(re.findall(r'[a-z0-9]+', str(value).lower().replace("'",'')))


def parse_sheet(payload, catalog, fetched_at, today=None):
    """Pure parser. Only dated completed events with a verified directory match."""
    today = today or datetime.now(ZoneInfo('America/New_York')).date()
    rows = payload.get('values')
    if not isinstance(rows, list) or not rows or [norm(x) for x in rows[0][:2]] != ['date','location']:
        raise ValueError('Unexpected WVDNR spreadsheet header')
    index = defaultdict(list)
    by_id = {}
    for record in catalog:
        r = dict(record)
        if r.get('state') != 'WV' or (r.get('water_type','').lower() not in FLOWING and r.get('id') not in CURATED_WV):
            continue
        by_id[r['id']] = r
        index[norm(r['name'])].append(r)
    aliases = {norm(k):v for k,v in ALIASES.items()}
    events = {}
    counts = Counter()
    for row in rows[1:]:
        if not isinstance(row,list) or len(row)<2 or not all(isinstance(v,str) for v in row[:2]):
            counts['invalid_rows'] += 1
            continue
        try:
            dt = datetime.strptime(row[0].strip(),'%m/%d/%Y').date()
        except ValueError:
            counts['invalid_rows'] += 1
            continue
        if dt > today:
            counts['future_rows'] += 1
            continue
        for name in row[1].splitlines():
            name = name.strip()
            if not name:
                continue
            key = norm(name)
            if key in aliases:
                # An absent reviewed ID must not fall back to a different reach.
                target = by_id.get(aliases[key])
            else:
                matches = index.get(key,[])
                target = matches[0] if len(matches)==1 else None
            if target is None or target.get('is_stocked') == 0:
                counts['unmatched_or_held'] += 1
                continue
            # Only mapped flowing waters, even for names such as Pond Fork.
            events[(target['id'],dt.isoformat())] = dict(
                stream_id=target['id'], state='WV', water_name=target['name'],
                county=target.get('county',''), species='Trout', stocked_date=dt.isoformat(),
                status_text='Completed stocking reported by WVDNR: '+name,
                source='WVDNR', source_url=SOURCE, fetched_at=fetched_at)
    return list(events.values()), dict(counts)


def fetch_wv_stocking(meta: dict[str,Any], catalog, fetched_at, timeout=12):
    """Read the publicly served spreadsheet configuration without storing its API key."""
    result = dict(state='WV', agency_code=meta['code'], agency_name=meta['name'],
                  official_url=SOURCE, scrape_url=SOURCE, status='fallback',
                  last_attempt_at=fetched_at, last_success_at=None,
                  records_found=0, events=[])
    try:
        with requests.Session() as session:
            session.headers.update({'User-Agent':'RegionalTroutFinder/1.0'})
            response = session.get(LOADER,timeout=timeout)
            response.raise_for_status()
            sheet = re.search(r'''["']?sheet["']?\s*:\s*["']([A-Za-z0-9_-]+)["']''',response.text)
            key = re.search(r'key=([A-Za-z0-9_-]+)',response.text)
            if not sheet or not key:
                raise ValueError('Unrecognized public sheet configuration')
            url = 'https://sheets.googleapis.com/v4/spreadsheets/'+sheet.group(1)+'/values/Sheet1'
            response = session.get(url,params={'key':key.group(1)},timeout=timeout)
            response.raise_for_status()
            events, counts = parse_sheet(response.json(),catalog,fetched_at)
        if not events:
            raise ValueError('No matched completed stockings')
        result.update(status='live',last_success_at=fetched_at,records_found=len(events),events=events,
                      message=f"WVDNR completed stocking report: {len(events)} matched events; {counts.get('unmatched_or_held',0)} unmatched or held entries.")
    except Exception as exc:
        # Never expose the request URL or key via exception text, UI, logs or stored metadata.
        result['message'] = f'WVDNR source unavailable ({type(exc).__name__}); existing history retained.'
    return result
