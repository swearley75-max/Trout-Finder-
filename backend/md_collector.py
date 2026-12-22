"""Maryland DNR flowing-water candidate collector; never modifies SQLite.
Run with --help. Inspect review output and reconcile IDs before import.
"""
import argparse
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = 'https://dnr.geodata.md.gov/dnrdata/rest/services/Biota/FisheriesManagementAreas/FeatureServer'
LAYERS = {2: 'Stocked Locations (Lines)', 3: 'Management Areas (Lines)'}

def request(url, **params):
    with urlopen(Request(url+'?'+urlencode(dict(f='json', **params)), headers={'User-Agent':'RegionalTroutFinder/1.0'}), timeout=90) as r:
        data = json.load(r)
    if 'error' in data:
        raise RuntimeError(data['error'])
    return data

def fetch(layer):
    url = f'{BASE}/{layer}'
    meta = request(url)
    if meta.get('name') != LAYERS[layer] or meta.get('geometryType') != 'esriGeometryPolyline':
        raise RuntimeError(f'Unexpected layer {layer}')
    ids = request(url+'/query', where='1=1', returnIdsOnly='true')
    oid = ids['objectIdFieldName']; values = ids['objectIds']
    if not values: raise RuntimeError(f'Empty layer {layer}')
    for i in range(0,len(values),100):
        batch = values[i:i+100]
        result = request(url+'/query', objectIds=','.join(map(str,batch)), outFields='*', returnGeometry='true', outSR=4326)
        rows = result['features']
        if result.get('exceededTransferLimit') or {f['attributes'][oid] for f in rows} != set(batch):
            raise RuntimeError('Incomplete batch')
        yield from rows

def normalize(s): return re.sub(r'[^a-z0-9]','',str(s).lower())

def convert(datasets, field_map):
    records = {}; review = []
    for layer, features in datasets.items():
        mapping = field_map[str(layer)]
        for f in features:
            a = f['attributes']
            def get(key): return str(a.get(mapping.get(key,'')) or '').strip()
            name, county, section, regulation = (get(k) for k in ('name','county','section','regulation'))
            # Require positive flowing-water name evidence; ambiguous names go to review.
            flowing = re.search(r'\b(creek|river|run|branch|fork|falls|brook|stream|tailwater)\b',name,re.I)
            still = re.search(r'\b(lake|pond|reservoir|impoundment)\b',name,re.I)
            if not name or not county or not flowing or (still and not re.search(r'\btailwater\b',name,re.I)) or not (f.get('geometry') or {}).get('paths') or (layer==3 and not re.search(r'\btrout\b',regulation,re.I)):
                review.append({'layer':layer,'attributes':a,'reason':'Ambiguous water type, identity, geometry or trout designation'}); continue
            key = '|'.join(normalize(x) for x in (name,county,section,regulation))
            ident = 'md-gis-'+hashlib.sha256(key.encode()).hexdigest()[:20]
            row = records.setdefault(ident,dict(id=ident,name=name,state='MD',county=county,kind='stream',water_type='stream',section_name=section,regulations=regulation,is_stocked=None,is_wild=None,lat=None,lon=None,coordinate_status='unknown',source_url=f'{BASE}/{layer}',last_verified=date.today().isoformat(),description='Agency mapped section; public access not verified.',access_points=[]))
            if layer==2: row['is_stocked']=1
            source=f'{BASE}/{layer}'
            if source not in row['description']: row['description']+=' Source: '+source
    return list(records.values()),review

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,default=Path('md_candidates.json'))
    p.add_argument('--fixture',type=Path,help='JSON mapping layer IDs to feature arrays')
    p.add_argument('--field-map',type=Path,help='JSON mapping layer IDs to name, county, section, regulation attribute names')
    p.add_argument('--inspect',action='store_true',help='Print official layer field names and aliases')
    args=p.parse_args()
    if args.inspect:
        for k in LAYERS:
            meta=request(f'{BASE}/{k}'); print(k,meta.get('name'),json.dumps(meta.get('fields',[]),indent=2))
        return
    if not args.field_map: p.error('--field-map required; run --inspect first to confirm agency schema')
    mapping=json.loads(args.field_map.read_text())
    datasets={int(k):v for k,v in json.loads(args.fixture.read_text()).items()} if args.fixture else {k:list(fetch(k)) for k in LAYERS}
    records,review=convert(datasets,mapping)
    args.output.with_suffix('.review.json').write_text(json.dumps(review,indent=2),encoding='utf-8')
    if not records: raise RuntimeError('No usable candidates; inspect schema and review file')
    args.output.write_text(json.dumps(records,indent=2),encoding='utf-8')
    print(f'{len(records)} candidates; {len(review)} review items. Reconcile existing IDs before import.')

if __name__=='__main__': main()
