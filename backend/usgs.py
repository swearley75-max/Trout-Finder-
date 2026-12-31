"""USGS measurements with backward-compatible SQLite caching."""
from __future__ import annotations
import json, math, time, sqlite3, os
from urllib.parse import urljoin, urlparse
from datetime import datetime, timezone, timedelta
from typing import Any
import requests
from .config import USGS_CACHE_TTL_SECONDS

USGS_IV_URL = 'https://api.waterdata.usgs.gov/ogcapi/v1/collections/latest-continuous/items'
PARAMS = {'00060':'flow_cfs','00065':'gauge_height_ft','00010':'water_temp_f'}

def classify_flow_condition(flow_cfs):
    if flow_cfs is None: return 'Discharge unavailable / check gauge'
    if flow_cfs <= 0: return 'Zero or negative discharge / check gauge'
    return 'Check site-specific flow and wading conditions'

def timestamp(value):
    try:
        dt = datetime.fromisoformat(value.replace('Z','+00:00'))
        return dt.timestamp() if dt.tzinfo else float('-inf')
    except (ValueError, TypeError, AttributeError, OverflowError):
        return float('-inf')

def empty(sid):
    return {'site_id':sid,'site_name':'','observed_at':'', **{k:None for k in PARAMS.values()}, **{k+'_observed_at':'' for k in PARAMS.values()}}

def parse_usgs_iv_payload(payload):
    result = {}
    for ts in (payload.get('value') or {}).get('timeSeries') or []:
        info = ts.get('sourceInfo') or {}
        codes = info.get('siteCode') or []
        var = ts.get('variable') or {}
        vc = var.get('variableCode') or []
        if not codes or not vc: continue
        sid = str(codes[0].get('value','')).strip()
        key = PARAMS.get(str(vc[0].get('value','')))
        if not sid or not key: continue
        item = result.setdefault(sid, empty(sid))
        item['site_name'] = info.get('siteName','')
        for block in ts.get('values') or []:
            for pt in block.get('value') or []:
                dt = pt.get('dateTime','')
                try:
                    num = float(pt.get('value'))
                    sentinel = float(var.get('noDataValue',-999999))
                except (ValueError, TypeError): continue
                if not math.isfinite(num) or num == sentinel or num <= -99990: continue
                if timestamp(dt) <= timestamp(item[key+'_observed_at']): continue
                if key == 'water_temp_f':
                    unit = (var.get('unit') or {}).get('unitCode','').lower()
                    if unit in ('deg c','degc','°c','c','celsius'): num = num*9/5+32
                    elif unit not in ('deg f','degf','°f','f','fahrenheit'): continue
                item[key] = round(num,2 if key=='gauge_height_ft' else 1)
                item[key+'_observed_at'] = dt
        item['observed_at'] = max((item[k+'_observed_at'] for k in PARAMS.values()),key=timestamp)
        item['status_label'] = classify_flow_condition(item['flow_cfs'])
    return result

def parse_latest_payload(payload):
    result = {}
    for feature in payload['features']:
        p = feature.get('properties') or {}
        sid = str(p.get('monitoring_location_id','')).removeprefix('USGS-')
        key = PARAMS.get(p.get('parameter_code'))
        if not sid.isdigit() or not key: continue
        dt = p.get('time','')
        try: num = float(p.get('value'))
        except (TypeError, ValueError): continue
        if not math.isfinite(num) or num <= -99990 or not math.isfinite(timestamp(dt)): continue
        unit = str(p.get('unit_of_measure','')).lower()
        if key == 'water_temp_f':
            if unit == 'degc': num = num*9/5+32
            elif unit != 'degf': continue
        elif key == 'flow_cfs' and unit not in ('ft^3/s','ft3/s','cfs'): continue
        elif key == 'gauge_height_ft' and unit != 'ft': continue
        item = result.setdefault(sid, empty(sid))
        if timestamp(dt) <= timestamp(item[key+'_observed_at']): continue
        item[key] = round(num, 2 if key == 'gauge_height_ft' else 1)
        item[key+'_observed_at'] = dt
        item[key+'_time_series_id'] = p.get('time_series_id')
        item[key+'_approval_status'] = p.get('approval_status')
        item[key+'_qualifier'] = p.get('qualifier')
        item['observed_at'] = max((item[k+'_observed_at'] for k in PARAMS.values()),key=timestamp)
        item['status_label'] = classify_flow_condition(item['flow_cfs'])
    return result

def fetch_latest(ids):
    params = {'f':'json','monitoring_location_id':','.join('USGS-'+s for s in ids),'parameter_code':','.join(PARAMS),'limit':1000,'skipGeometry':'true'}
    headers = {'Accept':'application/json','User-Agent':'RegionalTroutFinder/2.0'}
    if os.getenv('USGS_API_KEY'): headers['X-Api-Key'] = os.environ['USGS_API_KEY']
    url = USGS_IV_URL
    features = []
    for _ in range(20):
        response = requests.get(url,params=params,headers=headers,timeout=9)
        response.raise_for_status()
        payload = response.json()
        features.extend(payload['features'])
        next_url = next((x['href'] for x in payload.get('links',[]) if x.get('rel')=='next'),None)
        if not next_url: return parse_latest_payload({'features':features})
        url = urljoin(url,next_url)
        if urlparse(url).scheme != 'https' or urlparse(url).netloc != 'api.waterdata.usgs.gov': raise ValueError('Unexpected pagination host')
        params = None
    raise ValueError('USGS pagination limit exceeded')


def flow_trend(item, features):
    sid = item.get('site_id')
    series = item.get('flow_cfs_time_series_id')
    latest = item.get('flow_cfs')
    end = timestamp(item.get('flow_cfs_observed_at',''))

    if not series or latest is None or latest < 0:
        return None

    if not math.isfinite(end):
        return None

    if item.get('flow_cfs_qualifier'):
        return None

    target = end-10800
    candidates = []

    for feature in features:
        p = feature.get('properties') or {}

        if p.get('monitoring_location_id') != 'USGS-'+sid:
            continue
        if p.get('time_series_id') != series:
            continue
        if p.get('parameter_code') != '00060':
            continue
        if p.get('qualifier'):
            continue
        if p.get('unit_of_measure') not in ('ft^3/s','ft3/s','cfs'):
            continue

        t = timestamp(p.get('time',''))

        if abs(t-target)>1800:
            continue

        try:
            v = float(p['value'])
        except (ValueError,TypeError,KeyError):
            continue

        if not math.isfinite(v) or v<=0:
            continue

        candidates.append((abs(t-target),t,v,p['time']))

    if not candidates:
        return None

    _,t,baseline,baseline_time = min(candidates)
    pct = 100*(latest-baseline)/baseline

    if not math.isfinite(pct):
        return None

    label = (
        'rising' if pct>=5 else
        'falling' if pct<=-5 else
        'steady'
    )

    return {
        'direction':label,
        'change_pct':round(pct,1),
        'hours':round((end-t)/3600,2),
        'baseline_cfs':baseline,
        'baseline_time':baseline_time,
        'observed_at':item['flow_cfs_observed_at']
    }


def fetch_flow_trends(items):
    now = datetime.now(timezone.utc)
    eligible = {}

    for sid,item in items.items():
        age = now.timestamp()-timestamp(
            item.get('flow_cfs_observed_at','')
        )

        if -300<=age<=7200 and item.get('flow_cfs_time_series_id'):
            eligible[sid]=item

    if not eligible:
        return {}

    params = {
        'f':'json',
        'monitoring_location_id':','.join(
            'USGS-'+sid for sid in eligible
        ),
        'parameter_code':'00060',
        'datetime':(
            (now-timedelta(hours=6)).isoformat()
            +'/'+(now-timedelta(hours=2)).isoformat()
        ),
        'limit':1000,
        'skipGeometry':'true'
    }

    headers = {
        'Accept':'application/json',
        'User-Agent':'RegionalTroutFinder/2.0'
    }

    if os.getenv('USGS_API_KEY'):
        headers['X-Api-Key']=os.environ['USGS_API_KEY']

    url = USGS_IV_URL.replace(
        'latest-continuous','continuous'
    )

    features = []

    for _ in range(3):
        response = requests.get(
            url,params=params,headers=headers,
            timeout=5,allow_redirects=False
        )
        response.raise_for_status()
        payload=response.json()
        features.extend(payload['features'])

        next_url=next((
            x['href'] for x in payload.get('links',[])
            if x.get('rel')=='next'
        ),None)

        if not next_url:
            return {
                sid:flow_trend(item,features)
                for sid,item in eligible.items()
            }

        url=urljoin(url,next_url)

        if (
            urlparse(url).scheme!='https'
            or urlparse(url).netloc!='api.waterdata.usgs.gov'
        ):
            raise ValueError('Invalid USGS pagination host')

        params=None

    return {}


def cached_item(row):
    item = empty(row['site_id'])
    try:
        raw = json.loads(row['raw_json'] or '{}')
        if isinstance(raw,dict): item.update(raw)
    except (ValueError,TypeError): pass
    for k in ('site_name','flow_cfs','gauge_height_ft','observed_at'): item[k]=row[k]
    return item

def decorate(item, source):
    item = dict(item)
    item['source']=source
    item['usgs_url']=f"https://waterdata.usgs.gov/monitoring-location/USGS-{item['site_id']}/"
    item['status_label']=classify_flow_condition(item['flow_cfs'])
    for k in PARAMS.values():
        age=time.time()-timestamp(item.get(k+'_observed_at',''))
        item[k+'_status']='unavailable' if item.get(k) is None else ('timestamp_unknown' if not math.isfinite(age) else ('outdated' if age>7200 or age< -300 else 'recent'))
    if item.get('flow_cfs_status') != 'recent':
        item['flow_trend'] = None
    return item

def _get_live_usgs_conditions(conn: sqlite3.Connection, site_ids: list[str], force_refresh=False):
    ids=sorted({s.strip() for s in site_ids if s and s.strip()})
    results={}
    for start in range(0,len(ids),50):
        batch=ids[start:start+50]
        rows=conn.execute('SELECT * FROM usgs_cache WHERE site_id IN ('+','.join('?' for _ in batch)+')',batch).fetchall()
        cache={r['site_id']:dict(r) for r in rows}
        pending=[]
        for sid in batch:
            row=cache.get(sid)
            if row and not force_refresh and time.time()-float(row['fetched_at'] or 0)<USGS_CACHE_TTL_SECONDS and 'water_temp_f' in (row['raw_json'] or ''):
                results[sid]=decorate(cached_item(row),'cache')
            else: pending.append(sid)
        if not pending: continue
        try:
            parsed=fetch_latest(pending)
        except (requests.RequestException,ValueError,TypeError,AttributeError,KeyError):
            for sid in pending: results[sid]=decorate(cached_item(cache[sid]) if sid in cache else empty(sid),'fallback_cache' if sid in cache else 'error_fallback')
            continue
        try:
            trends=fetch_flow_trends(parsed)
        except (requests.RequestException,ValueError,TypeError,AttributeError,KeyError):
            trends={}
        for sid in pending:
            item=parsed.get(sid)
            if not item or not any(item[k] is not None for k in PARAMS.values()):
                results[sid]=decorate(cached_item(cache[sid]) if sid in cache else empty(sid),'stale_cache' if sid in cache else 'unavailable')
                continue
            item['flow_trend']=trends.get(sid)
            if sid in cache and not item['site_name']: item['site_name']=cache[sid]['site_name']
            conn.execute('INSERT OR REPLACE INTO usgs_cache (site_id,site_name,flow_cfs,gauge_height_ft,observed_at,status_label,fetched_at,raw_json) VALUES (?,?,?,?,?,?,?,?)',(sid,item['site_name'],item['flow_cfs'],item['gauge_height_ft'],item['observed_at'],item['status_label'],time.time(),json.dumps(item)))
            results[sid]=decorate(item,'live')
        conn.commit()
    return results


import math

MIN_SAMPLES = 10

def valid_flow(value):
    try:
        value = float(value)
        if math.isfinite(value) and value >= 0:
            return value
    except (TypeError, ValueError):
        pass
    return None

def classify_seasonal(value, p25, p75):
    if value < p25:
        return "below_typical"
    if value > p75:
        return "above_typical"
    return "within_typical"

def compare_seasonal(daily, normals, day):
    results = {}
    observations = {}

    for feature in daily.get("features", []):
        p = feature.get("properties", {})
        if (
            p.get("parameter_code") == "00060"
            and p.get("statistic_id") == "00003"
            and p.get("time") == day
            and p.get("unit_of_measure") == "ft^3/s"
            and p.get("time_series_id")
            and p.get("monitoring_location_id")
            and str(p.get("approval_status")).lower()
                in ("approved", "provisional")
            and valid_flow(p.get("value")) is not None
        ):
            observations.setdefault(
                p["monitoring_location_id"], []
            ).append(p)

    for feature in normals.get("features", []):
        p = feature.get("properties", {})
        location = p.get("monitoring_location_id", "")
        matches = observations.get(location, [])

        if not location.startswith("USGS-") or len(matches) != 1:
            continue

        obs = matches[0]
        value = valid_flow(obs["value"])
        candidates = []

        for series in p.get("data", []):
            if (
                series.get("parameter_code") != "00060"
                or series.get("parent_statistic_id") != "00003"
                or series.get("parent_time_series_id")
                    != obs["time_series_id"]
                or series.get("unit_of_measure") != "ft^3/s"
            ):
                continue

            for record in series.get("values", []):
                if (
                    record.get("time_of_year") != day[5:]
                    or record.get("time_of_year_type") != "day_of_year"
                    or record.get("computation") != "percentile"
                    or record.get("approval_status") != "approved"
                ):
                    continue

                try:
                    count = int(record["sample_count"])
                    pct = dict(zip(
                        map(float, record["percentiles"]),
                        map(valid_flow, record["values"])
                    ))
                    p25, median, p75 = (
                        pct[25], pct[50], pct[75]
                    )

                    if count < MIN_SAMPLES:
                        continue

                    if None in (p25, median, p75):
                        continue

                    if not p25 <= median <= p75:
                        continue

                except (KeyError, TypeError, ValueError):
                    continue

                candidates.append({
                    "date": day,
                    "daily_mean_cfs": value,
                    "p25_cfs": p25,
                    "median_cfs": median,
                    "p75_cfs": p75,
                    "sample_count": count,
                    "approval_status": obs["approval_status"],
                    "category": classify_seasonal(
                        value, p25, p75
                    )
                })

        if len(candidates) == 1:
            results[location[5:]] = candidates[0]

    return results


from datetime import timedelta
from zoneinfo import ZoneInfo
from threading import Lock

SEASONAL_CACHE = {}
SEASONAL_LOCK = Lock()

def seasonal_day():
    return (
        datetime.now(ZoneInfo('America/New_York')).date()
        - timedelta(days=1)
    ).isoformat()

def fetch_seasonal(ids, day):
    sites = ['USGS-' + sid for sid in ids]

    headers = {
        'Accept': 'application/json',
        'User-Agent': 'RegionalTroutFinder/2.0'
    }

    if os.getenv('USGS_API_KEY'):
        headers['X-Api-Key'] = os.environ['USGS_API_KEY']

    r = requests.get(
        'https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items',
        params={
            'f': 'json',
            'monitoring_location_id': ','.join(sites),
            'parameter_code': '00060',
            'statistic_id': '00003',
            'time': day,
            'limit': 1000,
            'skipGeometry': 'true'
        },
        headers=headers,
        timeout=(5, 8)
    )
    r.raise_for_status()
    daily = r.json()

    if any(link.get('rel') == 'next'
           for link in daily.get('links', [])):
        raise ValueError('Incomplete daily response')

    if not daily.get('features'):
        return {}

    r = requests.get(
        'https://api.waterdata.usgs.gov/statistics/v0/observationNormals',
        params={
            'monitoring_location_id': sites,
            'parameter_code': '00060',
            'computation_type': 'percentile',
            'normal_type': 'DOY',
            'start_date': day[5:],
            'end_date': day[5:]
        },
        headers=headers,
        timeout=(5, 8)
    )
    r.raise_for_status()
    normals = r.json()

    if normals.get('next'):
        raise ValueError('Incomplete historical response')

    return compare_seasonal(daily, normals, day)

def get_seasonal_comparisons(ids):
    day = seasonal_day()
    now = time.monotonic()
    ids = sorted({sid for sid in ids if sid.isdigit()})
    results = {}
    pending = []

    with SEASONAL_LOCK:
        for key in list(SEASONAL_CACHE):
            if key[0] != day or SEASONAL_CACHE[key][0] <= now:
                del SEASONAL_CACHE[key]

        for sid in ids:
            key = (day, sid)
            if key in SEASONAL_CACHE:
                results[sid] = SEASONAL_CACHE[key][1]
            else:
                pending.append(sid)

    for start in range(0, len(pending), 25):
        batch = pending[start:start+25]

        try:
            comparisons = fetch_seasonal(batch, day)
            ttl = 1800
        except (requests.RequestException, ValueError,
                TypeError, AttributeError, KeyError):
            comparisons = {}
            ttl = 300

        with SEASONAL_LOCK:
            for sid in batch:
                result = comparisons.get(sid)
                expiry = time.monotonic() + (
                    21600 if result else ttl
                )
                SEASONAL_CACHE[(day, sid)] = (
                    expiry, result
                )
                results[sid] = result

            while len(SEASONAL_CACHE) > 512:
                SEASONAL_CACHE.pop(next(iter(SEASONAL_CACHE)))

    return results

def get_usgs_conditions(conn, site_ids, force_refresh=False):
    results = _get_live_usgs_conditions(
        conn, site_ids, force_refresh
    )

    comparisons = get_seasonal_comparisons(list(results))

    for sid, item in results.items():
        result = comparisons.get(sid)
        item['seasonal_flow'] = (
            result if result and result['date'] == seasonal_day()
            else None
        )

    return results
