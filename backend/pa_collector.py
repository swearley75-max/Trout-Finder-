"""PFBC flowing-water candidate collector. Run with --help. Never writes to SQLite."""
import argparse
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = 'https://apps.pasda.psu.edu/arcgis/rest/services/pasda/PAFishBoat/MapServer'
LAYERS = {9: ('Class A Streams', 'class_a'), 25: ('Trout Natural Reproduction', 'wild'), 26: ('Trout Stocked Sections', 'stocked')}

def request(url, **params):
    with urlopen(Request(url+'?'+urlencode(dict(f='json', **params)), headers={'User-Agent':'RegionalTroutFinder/1.0'}), timeout=90) as r:
        data=json.load(r)
    if 'error' in data: raise RuntimeError(data['error'])
    return data

def fetch(layer):
    url=f'{BASE}/{layer}'
    meta=request(url)
    if not meta['name'].startswith(LAYERS[layer][0]) or meta.get('geometryType')!='esriGeometryPolyline':
        raise RuntimeError(f'Unexpected layer {layer}; review source')
    ids=request(url+'/query',where='1=1',returnIdsOnly='true')
    oid=ids['objectIdFieldName']; values=ids['objectIds']
    if not values: raise RuntimeError(f'Empty layer {layer}')
    for i in range(0,len(values),100):
        batch=values[i:i+100]
        result=request(url+'/query',objectIds=','.join(map(str,batch)),outFields='*',returnGeometry='true',outSR=4326)
        rows=result['features']
        if result.get('exceededTransferLimit') or {f['attributes'][oid] for f in rows}!=set(batch): raise RuntimeError('Incomplete batch')
        yield from rows

def convert(datasets):
    groups={}; review=[]
    for layer, features in datasets.items():
        category=LAYERS[layer][1]
        for feature in features:
            a=feature['attributes']; name=str(a.get('WtrName') or '').strip()
            counties=', '.join(sorted({str(a[k]).strip() for k in ('SecCnt1Nam','SecCnt2Nam','SecCnt3Nam') if a.get(k)}))
            section=str(a.get('SecNum') if a.get('SecNum') is not None else '').strip()
            water=str(a.get('WRDS') or '').strip()
            if not name or not counties or not section or not water or not (feature.get('geometry') or {}).get('paths') or re.search(r'\b(lake|pond|reservoir|impoundment)\b',name,re.I):
                review.append({'layer':layer,'attributes':a,'reason':'Missing identity/geometry or possible still water'}); continue
            key=(water,section,name.casefold(),counties.casefold())
            g=groups.setdefault(key,{'name':name,'county':counties,'categories':set(),'sources':set(),'limits':set(),'species':set()})
            g['categories'].add(category); g['sources'].add(f'{BASE}/{layer}')
            for field in ('SecUpper_1','SecLower_1'):
                if a.get(field): g['limits'].add(('Upper: ' if field=='SecUpper_1' else 'Lower: ')+str(a[field]))
            if a.get('Fishery'): g['species'].add(str(a['Fishery']))
    records=[]
    for key,g in sorted(groups.items()):
        cats=g['categories']; sources=sorted(g['sources'])
        records.append(dict(id='pa-gis-'+hashlib.sha256('|'.join(key).encode()).hexdigest()[:20],name=g['name'],state='PA',county=g['county'],kind='stream',water_type='stream',section_name='Section '+key[1],is_stocked=1 if 'stocked' in cats else None,is_wild=1 if cats & {'wild','class_a'} else None,lat=None,lon=None,coordinate_status='unknown',source_url=sources[0],last_verified=date.today().isoformat(),species='; '.join(sorted(g['species'])),description='; '.join(sorted(g['limits']))+' | PFBC classifications: '+', '.join(sorted(cats))+' | Sources: '+', '.join(sources),access_points=[]))
    return records,review

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--output',type=Path,default=Path('pa_candidates.json')); p.add_argument('--fixture',type=Path,help='JSON mapping layer IDs to feature arrays'); args=p.parse_args()
    datasets={int(k):v for k,v in json.loads(args.fixture.read_text()).items()} if args.fixture else {k:list(fetch(k)) for k in LAYERS}
    records,review=convert(datasets)
    if not records: raise RuntimeError('No usable candidates; inspect source schema')
    args.output.write_text(json.dumps(records,indent=2),encoding='utf-8'); args.output.with_suffix('.review.json').write_text(json.dumps(review,indent=2),encoding='utf-8')
    print(f'{len(records)} candidates; {len(review)} review items. Reconcile existing IDs and sections before import.')
if __name__=='__main__': main()
