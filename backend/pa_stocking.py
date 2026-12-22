"""PFBC public schedule collector. Scheduled reports never become completed events."""
from contextlib import closing
from collections import defaultdict
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
import re
import time
import threading

import requests

from .db import get_connection, init_db, utc_now_iso
from .config import AGENCIES, DB_PATH

SOURCE = 'https://fbweb.pa.gov/TroutStocking/'
LOCK = threading.Lock()
SPECIES = [(7,'Brook trout'),(8,'Brown trout'),(9,'Rainbow trout'),(10,'Golden rainbow trout')]

class ScheduleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.records = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if 'stocksDiv' in (a.get('class') or '').split():
            row = (a.get('data-mapatt') or '').split('|')
            if len(row) != 17:
                raise ValueError('Unexpected PFBC schedule record format')
            self.records.append(row)

def fetch_statewide():
    results = {}
    with requests.Session() as session:
        session.headers.update({'User-Agent':'RegionalTroutFinder/1.0 (public stocking schedule viewer)'})
        session.get(SOURCE, timeout=30).raise_for_status()
        response = session.get(SOURCE+'Home/GetCountyBySeason',
                               params={'intputSelectedSeasons':''}, timeout=30)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data,list) or len(data)!=67 or len({x['County'] for x in data})!=67:
            raise ValueError('Incomplete county listing')
        enabled = [x['County'] for x in data if x.get('IsEnable') is True]
        if not enabled:
            raise ValueError('No enabled counties')
        for county in enabled:
            response = session.post(SOURCE+'Home/Secondpage', json={
                'County':county,'StartDate':'','EndDate':'','PageNumber':'','Water':'','Season':''
            }, timeout=30)
            response.raise_for_status()
            parser = ScheduleParser()
            parser.feed(response.text)
            if not parser.records:
                raise ValueError('Empty county schedule: '+county)
            results[county] = parser.records
            time.sleep(1)
    return results

def norm(value):
    return ' '.join(re.findall(r'[a-z0-9]+',str(value or '').lower()))

def compact(value):
    return norm(value).replace(' ','')

def boundary(text, key):
    m = re.search(key+r':\s*([^;|]+)',text or '',re.I)
    return m.group(1).strip() if m else ''

def parse_date(value):
    for fmt in ('%Y-%m-%d','%m-%d-%Y','%m/%d/%Y'):
        try:
            return datetime.strptime(value.strip(),fmt).date().isoformat()
        except ValueError:
            pass
    return None

def build_records(raw, catalog):
    index = defaultdict(list)
    for s in catalog:
        if s['state']!='PA':
            continue
        m = re.match(r'^Section\s+(\d+)\b',s.get('section_name') or '',re.I)
        if m:
            index[(norm(s['name']),int(m.group(1)))].append(s)
    groups = defaultdict(list)
    counts = dict(total=0,excluded=0,held=0,validated=0)
    years=set()
    for records in raw.values():
        for r in records:
            counts['total']+=1
            if len(r)!=17:
                raise ValueError('Unexpected record fields')
            name,county,section = r[:3]
            day=parse_date(r[5] or r[6])
            if day:
                years.add(day[:4])
            if re.search(r'\b(lakes?|ponds?|reservoirs?)\b',name,re.I):
                counts['excluded']+=1
                continue
            matches=[]
            if section.isdigit() and int(section)>0 and norm(county):
                matches=[s for s in index[(norm(name),int(section))]
                         if re.search(r'\b'+re.escape(norm(county))+r'\b',norm(s['county']))]
            if len(matches)!=1 or matches[0].get('is_stocked')!=1 or not day:
                counts['held']+=1
                continue
            s=matches[0]
            upper=boundary(s.get('description'),'SecUpper_1')
            lower=boundary(s.get('description'),'SecLower_1')
            if not all((upper,lower,r[3],r[4])) or compact(upper)!=compact(r[3]) or compact(lower)!=compact(r[4]):
                counts['held']+=1
                continue
            if any(r[i].strip().upper() not in ('','X') for i,_ in SPECIES):
                counts['held']+=1
                continue
            groups[(s['id'],day,'day' if r[5] else 'week')].append(tuple(r))
            counts['validated']+=1
    out=[]
    for (sid,day,precision),items in groups.items():
        rows=sorted(set(items))
        first=rows[0]
        out.append(dict(
            id='pa-schedule-'+hashlib.sha256(f'{sid}|{day}|{precision}'.encode()).hexdigest()[:24],
            stream_id=sid,state='PA',water_name=first[0],section_number=first[2],
            counties=sorted({r[1] for r in rows}),scheduled_date=day,date_precision=precision,status='scheduled',
            species=sorted({name for r in rows for i,name in SPECIES if r[i].strip().upper()=='X'}),
            meeting_details=[dict(zip(('place','time','hatchery'),v)) for v in sorted({(r[11],r[12],r[13]) for r in rows})],
            upper_limit=first[3],lower_limit=first[4],season_codes=sorted({r[16] for r in rows}),
            source='PFBC',source_url=SOURCE,source_records=rows))
    return out, counts, years

def read_schedules(conn):
    """Public fields only; raw PFBC rows remain in SQLite for audit."""
    by_stream = defaultdict(list)
    for row in conn.execute("SELECT * FROM stocking_schedules ORDER BY scheduled_date DESC,id"):
        try:
            details=json.loads(row['details_json'])
        except (ValueError,TypeError):
            details={}
        item={k:row[k] for k in ('scheduled_date','date_precision','status','species','source_url','fetched_at','section_number')}
        for k in ('meeting_details','upper_limit','lower_limit','counties'):
            item[k]=details.get(k,[] if k in ('meeting_details','counties') else '')
        by_stream[row['stream_id']].append(item)
    return by_stream

def write_status(conn,now,status,count,message):
    meta=AGENCIES['PA']
    prev=conn.execute("SELECT last_success_at FROM agency_status WHERE state='PA'").fetchone()
    success=now if status=='live' else (prev[0] if prev else None)
    conn.execute("""INSERT OR REPLACE INTO agency_status
       (state,agency_code,agency_name,official_url,scrape_url,status,last_attempt_at,last_success_at,records_found,message)
       VALUES (?,?,?,?,?,?,?,?,?,?)""",('PA',meta['code'],meta['name'],SOURCE,SOURCE,status,now,success,count,message))

def count_records(conn):
    return conn.execute("SELECT COUNT(*) FROM stocking_schedules WHERE state='PA'").fetchone()[0]

def refresh_pa(db_path=DB_PATH):
    """Fetch without database locks; replace represented years only after a complete, validated pull."""
    with LOCK:
        init_db(db_path)
        now=utc_now_iso()
        # Record attempt before the network crawl to throttle restarts.
        with closing(get_connection(db_path)) as conn, conn:
            write_status(conn,now,'fallback',count_records(conn),'PFBC schedule check in progress; retaining cached schedules.')
            catalog=[dict(r) for r in conn.execute("SELECT id,name,state,county,section_name,description,is_stocked FROM streams WHERE state='PA'")]
        try:
            raw=fetch_statewide()
            records,counts,years=build_records(raw,catalog)
            if not records or counts['validated'] < .5*(counts['total']-counts['excluded']):
                raise ValueError('Insufficient validated schedule coverage')
            per_year=defaultdict(int)
            for r in records:
                per_year[r['scheduled_date'][:4]]+=1
            if set(per_year)!=years:
                raise ValueError('Some source years have no validated records')
            with closing(get_connection(db_path)) as conn, conn:
                conn.execute('BEGIN IMMEDIATE')
                for year in years:
                    old=conn.execute("SELECT COUNT(*) FROM stocking_schedules WHERE state='PA' AND source='PFBC' AND substr(scheduled_date,1,4)=?",(year,)).fetchone()[0]
                    if old and per_year[year]<.6*old:
                        raise ValueError('Large schedule coverage decrease; review required')
                    conn.execute("DELETE FROM stocking_schedules WHERE state='PA' AND source='PFBC' AND substr(scheduled_date,1,4)=?",(year,))
                now=utc_now_iso()
                for r in records:
                    conn.execute("""INSERT INTO stocking_schedules
                     (id,stream_id,state,water_name,section_number,scheduled_date,date_precision,status,species,source,source_url,details_json,fetched_at)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (r['id'],r['stream_id'],r['state'],r['water_name'],r['section_number'],r['scheduled_date'],r['date_precision'],r['status'],'; '.join(r['species']),r['source'],r['source_url'],json.dumps(r,ensure_ascii=False),now))
                count=count_records(conn)
                message=f"PFBC scheduled stockings (completion unverified): {len(records)} validated entries; {counts['held']} held; {counts['excluded']} standing-water reports excluded."
                write_status(conn,now,'live',count,message)
                return {'status':'live','records':count,'message':message}
        except Exception as exc:
            with closing(get_connection(db_path)) as conn, conn:
                count=count_records(conn)
                message=f'PFBC refresh incomplete ({type(exc).__name__}); previous schedules retained. Completion unverified.'
                write_status(conn,utc_now_iso(),'fallback',count,message)
                return {'status':'fallback','records':count,'message':message}

if __name__=='__main__':
    print(json.dumps(refresh_pa(),indent=2))
