"""Maryland's published stocking reports; exact reviewed agency-location mapping."""
from collections import defaultdict
from datetime import datetime, date, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import re

import requests

SOURCE='https://dnrweb.dnr.state.md.us/fisheries/stocking/stockingtable.html'
API='https://webapps02.dnr.state.md.us/DNRTroutStockingAPI/api/RecentStockings'
SPECIES={'Rainbow':'Rainbow trout','Golden':'Golden rainbow trout','Brown':'Brown trout'}
REQUIRED={'FKintLocationID','LOCATION','County','NumOfFish','Species','RegulationDetails','ActivityDate'}

def parse_reports(payload, mapping, catalog, fetched_at, now=None):
    """Retain only published, positive-quantity reports with reviewed signatures."""
    if not isinstance(payload,list) or not payload or not isinstance(mapping,dict) or not mapping:
        raise ValueError('Empty or invalid report or location manifest')
    now=now or datetime.now(ZoneInfo('America/New_York'))
    if now.tzinfo is None:
        raise ValueError('Timezone required')
    now=now.astimezone(ZoneInfo('America/New_York'))
    ids={r['id'] for r in catalog if r.get('state')=='MD'}
    counts=dict(held=0,excluded=0,unpublished=0,invalid=0)
    out={}
    for r in payload:
        if not isinstance(r,dict) or not REQUIRED.issubset(r):
            raise ValueError('Unexpected Maryland report schema')
        if any(not isinstance(r[k],str) for k in ('LOCATION','County','Species','RegulationDetails','ActivityDate')):
            counts['invalid']+=1
            continue
        location=str(r['FKintLocationID'])
        water=r['LOCATION'].strip()
        if re.search(r'\b(lakes?|ponds?|reservoirs?)\b',water,re.I) and not re.search(r'tailwater',water,re.I):
            counts['excluded']+=1
            continue
        try:
            day=date.fromisoformat(r['ActivityDate'][:10])
            if day>now.date() or (day==now.date() and now.hour<15):
                counts['unpublished']+=1
                continue
            if day<=date(2018,12,17):
                counts['unpublished']+=1
                continue
            if isinstance(r['NumOfFish'],bool) or not re.fullmatch(r'\d+',str(r['NumOfFish']).strip()):
                raise ValueError('Invalid quantity')
            quantity=int(r['NumOfFish'])
            if quantity<=0:
                raise ValueError('Invalid quantity')
            species='; '.join(SPECIES[x] for x in r['Species'].split('/'))
        except (ValueError,KeyError,TypeError):
            counts['invalid']+=1
            continue
        entry=mapping.get(location)
        signature=[water,r['County'].strip(),r['RegulationDetails'].strip()]
        if not entry or entry.get('stream_id') not in ids or signature not in entry.get('source_signatures',[]):
            counts['held']+=1
            continue
        sid=entry['stream_id']
        text=(f'MDDNR reported {quantity:,} trout stocked. Species: {species}. '
              f'Location: {water}. Reported classification: {r["RegulationDetails"]}. '
              f'Agency location ID: {location}.')
        key=(sid,location,day.isoformat(),quantity,species,text)
        out[key]=dict(stream_id=sid,state='MD',water_name=water,county=r['County'],
            species=species,stocked_date=day.isoformat(),status_text=text,source='MDDNR',
            source_url=SOURCE,fetched_at=fetched_at)
    if not out:
        raise ValueError('No reviewed, published Maryland stocking reports')
    return sorted(out.values(),key=lambda r:r['stocked_date']),counts

def identity(event):
    m=re.search(r'Agency location ID: (\d+)\.$',event['status_text'])
    return (m.group(1),event['stocked_date']) if m else None

def exclude_conflicts(events, existing):
    """No report identifier beyond location/date: retain previous versions, hold revisions."""
    old=defaultdict(set)
    new=defaultdict(list)
    for event in existing:
        k=identity(event)
        if k:
            old[k].add((event['stream_id'],event['status_text']))
    for event in events:
        new[identity(event)].append(event)
    accepted=[]
    held=0
    for k,group in new.items():
        signatures={(e['stream_id'],e['status_text']) for e in group}
        if k is None:
            held+=len(group)
            continue
        if k in old:
            for event in group:
                if (event['stream_id'],event['status_text']) in old[k]:
                    accepted.append(event)
                else:
                    held+=1
        elif len(signatures)!=1:
            held+=len(group)
        else:
            accepted.extend(group)
    return accepted,held

def fetch_md_stocking(meta,catalog,fetched_at,mapping_path,timeout=30):
    result=dict(state='MD',agency_code=meta['code'],agency_name=meta['name'],
                official_url=SOURCE,scrape_url=API,last_attempt_at=fetched_at)
    try:
        mapping=json.loads(Path(mapping_path).read_text(encoding='utf-8'))
        with requests.Session() as session:
            session.headers.update({'User-Agent':'RegionalTroutFinder/1.0 (public stocking report viewer)'})
            response=session.get(API,timeout=timeout)
            response.raise_for_status()
            events,counts=parse_reports(response.json(),mapping,catalog,fetched_at)
        return dict(result,status='live',last_success_at=fetched_at,records_found=len(events),events=events,
                    message=f'MDDNR completed stocking report: {len(events)} reviewed reports; {counts["held"]} unmatched or changed locations; {counts["excluded"]} standing-water reports excluded; {counts["unpublished"]} unpublished; {counts["invalid"]} invalid.')
    except Exception as exc:
        return dict(result,status='fallback',last_success_at=None,records_found=0,events=[],
                    message=f'MDDNR completed stocking refresh unavailable ({type(exc).__name__}); retaining previous reports.')
