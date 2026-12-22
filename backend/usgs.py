"""USGS measurements with backward-compatible SQLite caching."""
from __future__ import annotations
import json, math, time, sqlite3, os
from urllib.parse import urljoin, urlparse
from datetime import datetime, timezone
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
    return item

def get_usgs_conditions(conn: sqlite3.Connection, site_ids: list[str], force_refresh=False):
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
        for sid in pending:
            item=parsed.get(sid)
            if not item or not any(item[k] is not None for k in PARAMS.values()):
                results[sid]=decorate(cached_item(cache[sid]) if sid in cache else empty(sid),'stale_cache' if sid in cache else 'unavailable')
                continue
            if sid in cache and not item['site_name']: item['site_name']=cache[sid]['site_name']
            conn.execute('INSERT OR REPLACE INTO usgs_cache (site_id,site_name,flow_cfs,gauge_height_ft,observed_at,status_label,fetched_at,raw_json) VALUES (?,?,?,?,?,?,?,?)',(sid,item['site_name'],item['flow_cfs'],item['gauge_height_ft'],item['observed_at'],item['status_label'],time.time(),json.dumps(item)))
            results[sid]=decorate(item,'live')
        conn.commit()
    return results
