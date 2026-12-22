"""Collect WVDNR stocked stream candidates; never writes to the app database."""
import argparse
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen, Request

SOURCE = 'https://services.wvgis.wvu.edu/arcgis/rest/services/Applications/dnrRec_fishing/MapServer/4'

def query(**params):
    url = SOURCE + '/query?' + urlencode({'f':'json', **params})
    with urlopen(Request(url, headers={'User-Agent':'RegionalTroutFinder/1.0'}), timeout=60) as response:
        data = json.load(response)
    if 'error' in data: raise RuntimeError(data['error'])
    return data

def fetch():
    ids = query(where='Active = 1', returnIdsOnly='true')['objectIds']
    if not ids: raise RuntimeError('No active records returned; check source')
    for start in range(0,len(ids),100):
        batch = ids[start:start+100]
        data = query(objectIds=','.join(map(str,batch)), outFields='*', returnGeometry='true', outSR=4326)
        features = data['features']
        if data.get('exceededTransferLimit') or {f['attributes']['OBJECTID'] for f in features} != set(batch):
            raise RuntimeError('Incomplete source response')
        yield from features

def convert(features):
    groups = {}; skipped=[]
    for f in features:
        a=f['attributes']; name=str(a.get('Name') or '').strip()
        if a.get('Active') != 1 or not name or re.search(r'\b(lake|pond|reservoir|impoundment)\b',name,re.I):
            skipped.append(a); continue
        # Source is a polyline layer, not a lake/pond polygon layer.
        if not (f.get('geometry') or {}).get('paths'):
            skipped.append(a); continue
        counties=', '.join(sorted({str(a[k]).strip() for k in ('County_1','County_2','County_3') if a.get(k)}))
        key=(name.casefold(),counties.casefold(),str(a.get('StockExtent') or '').strip().casefold(),str(a.get('RegType') or '').strip().casefold())
        g=groups.setdefault(key, {'name':name,'county':counties,'extents':set(),'regs':set(),'codes':set(),'cities':set()})
        for field,target in [('StockExtent','extents'),('RegType','regs'),('StockCode','codes'),('NearCity','cities')]:
            if a.get(field): g[target].add(str(a[field]).strip())
    records=[]
    for key,g in sorted(groups.items()):
        name=g['name']; ident=hashlib.sha256('|'.join(key).encode()).hexdigest()[:16]
        records.append(dict(id='wv-gis-'+ident,name=name,state='WV',county=g['county'],kind='stream',water_type='stream',is_stocked=1 if g['codes'] and g['codes'] <= {'BA','BW','BW-F'} and not any('maryland' in r.lower() for r in g['regs']) else None,is_wild=None,lat=None,lon=None,coordinate_status='unknown',source_url=SOURCE,last_verified=date.today().isoformat(),regulations='; '.join(sorted(g['regs'])),default_stocking_schedule='Agency stocking codes: '+', '.join(sorted(g['codes'])) if g['codes'] else '',description='; '.join(sorted(g['extents'])) + (' | Nearby towns: '+', '.join(sorted(g['cities'])) if g['cities'] else ''),access_points=[]))
    return records,skipped

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--output',type=Path,default=Path('wv_candidates.json')); p.add_argument('--fixture',type=Path); args=p.parse_args()
    features=json.loads(args.fixture.read_text())['features'] if args.fixture else list(fetch())
    records,skipped=convert(features)
    if not records: raise RuntimeError('No usable candidates; no output written')
    args.output.write_text(json.dumps(records,indent=2),encoding='utf-8')
    args.output.with_suffix('.skipped.json').write_text(json.dumps(skipped,indent=2),encoding='utf-8')
    print(f'{len(records)} candidates; {len(skipped)} skipped. Review existing IDs, water types and regulations before import.')

if __name__=='__main__': main()
