"""Import reviewed agency directory JSON, independently of stocking refreshes."""
import argparse
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

STATES = {'WV','PA','MD','OH'}
FLOWING = {'stream','river','creek','run','branch','fork','tailwater','tributary'}
FLAGS = {'is_stocked','is_wild','artificial_lures_allowed','fly_fishing_only'}
STREAM_FIELDS = set('id name state county region water_type species regulations usgs_site_id usgs_site_name lat lon road_factor description default_stocking_schedule is_stocked is_wild section_name regulation_type artificial_lures_allowed fly_fishing_only source_url last_verified coordinate_status'.split())
ACCESS_FIELDS = set('id stream_id name lat lon parking_notes amenities access_type directions road_name source_url last_verified coordinate_status'.split())

def validate_water(row, kind):
    if kind not in FLOWING:
        raise ValueError('Only explicitly classified flowing waters allowed')
    water_type = row.get('water_type', kind)
    if not isinstance(water_type, str) or water_type.strip().lower() not in FLOWING:
        raise ValueError('Conflicting or unclassified water type')
    name = row.get('name', '')
    if not isinstance(name, str):
        raise ValueError('Invalid water name')
    # Ambiguous names go to review, rather than silently importing standing water.
    if re.search(r'\b(lake|pond|reservoir|impoundment)\b', name, re.I):
        if not re.search(r'\b(river|creek|run|branch|fork|stream|tributary|tailwater)\b', name, re.I):
            raise ValueError('Standing or ambiguous water name; review required')
        if re.search(r'\b(lake|pond|reservoir|impoundment)\s*$', name, re.I):
            raise ValueError('Standing or ambiguous water name; review required')

def validate(row, fields):
    if set(row)-fields: raise ValueError(f'Unknown fields: {set(row)-fields}')
    for key in ('id','name','source_url'):
        if not isinstance(row.get(key),str) or not row[key].strip(): raise ValueError(f'Missing {key}')
    if urlparse(row['source_url']).scheme != 'https': raise ValueError('HTTPS source required')
    a,b=row.get('lat'),row.get('lon')
    if (a is None)!=(b is None): raise ValueError('Coordinate pair required')
    if a is not None and not (-90<=a<=90 and -180<=b<=180): raise ValueError('Invalid coordinates')
    for k in FLAGS & row.keys():
        if row[k] not in (None,0,1): raise ValueError(f'Invalid flag {k}')

def insert(conn, table, row):
    # Never overwrite existing curated values; fill only missing values.
    keys=list(row)
    updates=', '.join(f'{k}=COALESCE(NULLIF({table}.{k},\'\'), excluded.{k})' for k in keys if k!='id')
    conn.execute(f'INSERT INTO {table} ({", ".join(keys)}) VALUES ({", ".join("?" for _ in keys)}) ON CONFLICT(id) DO UPDATE SET {updates}', [row[k] for k in keys])

# Verified agency-section identities may coexist even when water names and
# counties match. Other inputs retain the original duplicate guard.
SECTION_SOURCES = {
    'PA': {
        'https://apps.pasda.psu.edu/arcgis/rest/services/pasda/PAFishBoat/MapServer/'+n
        for n in ('9','25','26')
    },
    'MD': {
        'https://dnr.geodata.md.gov/dnrdata/rest/services/Biota/FisheriesManagementAreas/FeatureServer/'+n
        for n in ('2','3')
    },
}


def distinct_agency_section(row, matches):
    state = row['state']
    section = row.get('section_name') or ''
    if state not in SECTION_SOURCES or row['source_url'] not in SECTION_SOURCES[state]:
        return False
    if not re.fullmatch(state.lower()+r'-gis-[0-9a-f]{20}', row['id']):
        return False
    if state == 'PA':
        valid = re.fullmatch(r'(?:Section .+ \(PFBC .+\)|Natural reproduction reach \(PFBC .+: .+ to .+\))', section)
    else:
        valid = re.fullmatch(r'(?:Mapped stocked section|Management section) \d+', section)
    if not valid:
        return False
    return all((m[1] or '').strip().casefold() != section.strip().casefold() for m in matches)


def import_directory(conn, records, dry_run=True):
    conn.execute('SAVEPOINT directory_import')
    count=0; access_count=0; seen=set()
    try:
        for record in records:
            row=dict(record); aps=row.pop('access_points',[]); kind=row.pop('kind',None)
            validate_water(row, kind)
            if row.get('state') not in STATES: raise ValueError('Unsupported state')
            validate(row,STREAM_FIELDS)
            if row['id'] in seen: raise ValueError('Duplicate input ID')
            seen.add(row['id'])
            existing=conn.execute('SELECT id,state,name,county,section_name FROM streams WHERE id=?',(row['id'],)).fetchone()
            if existing and (existing[1]!=row['state'] or existing[2].casefold()!=row['name'].casefold()): raise ValueError('Existing ID conflicts with name or state')
            if existing and any(existing[i] and row.get(k) and existing[i].strip().casefold()!=row[k].strip().casefold() for i,k in ((3,"county"),(4,"section_name"))): raise ValueError("Existing ID conflicts with county or section")
            if not existing:
                matches=conn.execute('SELECT id,section_name FROM streams WHERE state=? AND lower(trim(name))=lower(trim(?)) AND lower(trim(county))=lower(trim(?))',(row['state'],row['name'],row.get('county',''))).fetchall()
                if matches and not distinct_agency_section(row,matches): raise ValueError(f'Possible duplicate {row["name"]}; review existing IDs: {[m[0] for m in matches]}')
            for k in ('county','region','species','regulations','description','default_stocking_schedule'): row.setdefault(k,'')
            row.setdefault('water_type',kind)
            insert(conn,'streams',row); count+=1
            for ap in aps:
                ap=dict(ap); ap['stream_id']=row['id']; validate(ap,ACCESS_FIELDS)
                old=conn.execute('SELECT stream_id FROM access_points WHERE id=?',(ap['id'],)).fetchone()
                if old and old[0]!=row['id']: raise ValueError('Access ID belongs to another stream')
                ap.setdefault('parking_notes',''); insert(conn,'access_points',ap); access_count+=1
        if dry_run: conn.execute('ROLLBACK TO directory_import')
        conn.execute('RELEASE directory_import')
    except Exception:
        conn.execute('ROLLBACK TO directory_import'); conn.execute('RELEASE directory_import'); raise
    return {'streams_processed':count,'access_points_processed':access_count,'dry_run':dry_run}

def main():
    from .db import get_connection
    p=argparse.ArgumentParser(); p.add_argument('json_file',type=Path); p.add_argument('--db',type=Path,required=True); p.add_argument('--apply',action='store_true'); a=p.parse_args()
    if not a.db.is_file(): p.error('Existing upgraded database required')
    with get_connection(a.db) as conn: print(json.dumps(import_directory(conn,json.loads(a.json_file.read_text(encoding='utf-8')),not a.apply)))

if __name__=='__main__': main()
