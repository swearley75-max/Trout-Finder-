"""Stage fishing access records against a reviewed regional directory; never write the DB.
python -m backend.access_collector --catalog data/regional/regional_preview_accepted.json --output-dir data/access --fetch-pa
Other states: --reviewed PATH (JSON list of documented access records with stream_id).
"""
import argparse
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

PA_LAYER = 'https://apps.pasda.psu.edu/arcgis/rest/services/pasda/PAFishBoat/MapServer/0'
FLOWING = {'stream','river','creek','run','branch','fork','tailwater','tributary'}

def norm(value):
    return ' '.join(re.findall(r'\w+', str(value or '').casefold()))

def fetch_pa():
    import requests
    def query(**params):
        r = requests.get(PA_LAYER+'/query', params={'f':'json', **params}, timeout=60)
        r.raise_for_status(); data=r.json()
        if 'error' in data: raise RuntimeError(str(data['error']))
        return data
    ids=query(where='1=1',returnIdsOnly='true').get('objectIds')
    if not ids: raise RuntimeError('No access IDs returned')
    rows=[]
    for start in range(0,len(ids),200):
        batch=ids[start:start+200]
        data=query(objectIds=','.join(map(str,batch)),outFields='*',returnGeometry='true',outSR=4326)
        features=data['features']
        if len(features)!=len(batch) or data.get('exceededTransferLimit'): raise RuntimeError('Incomplete access batch')
        rows.extend(features)
    return rows

def stage(catalog, features, reviewed=()):
    from copy import deepcopy
    records=deepcopy(catalog); by_id={r['id']:r for r in records}; review=[]; added=0
    if len(by_id)!=len(records): raise ValueError('Duplicate stream IDs')
    def add(row, ap):
        nonlocal added
        if row.get('kind') not in FLOWING: raise ValueError('Not a classified flowing water')
        if urlparse(ap.get('source_url','')).scheme!='https' or not ap.get('name'): raise ValueError('Source and name required')
        lat,lon=ap.get('lat'),ap.get('lon')
        if (lat is None)!=(lon is None) or (lat is not None and not (35<=lat<=43 and -85<=lon<=-74)): raise ValueError('Invalid regional coordinates')
        aps=row.setdefault('access_points',[])
        if any(a['id']==ap['id'] or norm(a['name'])==norm(ap['name']) for a in aps): raise ValueError('Possible duplicate access; review')
        aps.append(ap); added+=1
    for feature in features:
        a=feature.get('attributes',{}); g=feature.get('geometry') or {}
        try:
            name=norm(a.get('WATERBODY')); county=norm(a.get('COUNTY'))
            if not name or not county or not a.get('ACC_NAME'): raise ValueError('Missing name or county')
            if set(name.split()) & {'lake','pond','reservoir'}: raise ValueError('Standing water')
            matches=[r for r in records if r.get('state')=='PA' and r.get('kind') in FLOWING and norm(r.get('name'))==name and norm(r.get('county'))==county]
            if len(matches)!=1: raise ValueError('No unique stream section match')
            row=matches[0]; lat,lon=g.get('y'),g.get('x')
            if lat is None or lon is None: lat=lon=None
            key=hashlib.sha256(f"PA|{a.get('ID_NO')}|{name}|{county}|{norm(a['ACC_NAME'])}".encode()).hexdigest()[:20]
            notes='; '.join(f'{label}: {a[k]}' for k,label in [('OWNER','Owner'),('OWNERSHIP','Ownership'),('SHORE_FISH','Shore fishing code'),('FEE','Fee code'),('PFBC_Verif','Agency verification code')] if a.get(k) not in (None,''))
            add(row,{'id':'pa-access-'+key,'name':a['ACC_NAME'],'lat':lat,'lon':lon,'parking_notes':str(a.get('Parking_Fu') or a.get('PARKING') or ''),'amenities':notes,'access_type':'agency-listed; confirm restrictions','directions':str(a.get('MUNICPAL') or ''),'source_url':PA_LAYER,'last_verified':'','coordinate_status':'agency-reported' if lat is not None else 'unknown'})
        except (ValueError,TypeError,KeyError) as e: review.append({'reason':str(e),'feature':feature})
    for item in reviewed:
        try:
            ap=dict(item); sid=ap.pop('stream_id'); row=by_id[sid]
            if row.get('state') not in {'WV','PA','MD','OH'}: raise ValueError('Unsupported state')
            ap.setdefault('lat',None); ap.setdefault('lon',None); ap.setdefault('parking_notes',''); ap.setdefault('access_type','unknown'); ap.setdefault('coordinate_status','unknown')
            if not ap.get('id'): raise ValueError('Stable access ID required')
            add(row,ap)
        except (ValueError,TypeError,KeyError) as e: review.append({'reason':str(e),'record':item})
    return records,review,added

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--catalog',type=Path,required=True); p.add_argument('--output-dir',type=Path,required=True); p.add_argument('--fetch-pa',action='store_true'); p.add_argument('--pa-fixture',type=Path); p.add_argument('--reviewed',type=Path); a=p.parse_args()
    if a.fetch_pa and a.pa_fixture: p.error('Choose live or fixture')
    read=lambda path: json.loads(path.read_text(encoding='utf-8'))
    features=fetch_pa() if a.fetch_pa else read(a.pa_fixture) if a.pa_fixture else []
    records,review,added=stage(read(a.catalog),features,read(a.reviewed) if a.reviewed else [])
    a.output_dir.mkdir(parents=True,exist_ok=True)
    report={'added':added,'review_count':len(review),'pa_features':len(features),'fixture_mode':bool(a.pa_fixture),'database_modified':False,'collection_date':date.today().isoformat()}
    for name,obj in [('access_candidates.json',records),('access_review.json',review),('access_report.json',report)]:
        (a.output_dir/name).write_text(json.dumps(obj,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(report))

if __name__=='__main__': main()
