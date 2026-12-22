"""Collect WVDNR stocked stream candidates; never writes to the app database."""
import argparse
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen, Request
from .directory_geo import representative_point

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

# Official coded domain verified during the December 22, 2026 import.
# Fixture mode uses this snapshot; live mode reads the agency domain.
STOCK_LABELS = {
    'BA': 'Once in January and once in March.',
    'BW': 'Twice each month February through April and once in May.',
    'BW-F': 'Twice each month February through April, once in May, and twice in October.',
    'BW-Q': 'Twice each month February through April, once in May, and once in March as Children and Class Q.',
    'CR': 'Varies',
    'M': 'Once each month February through May.',
    'M-F': 'Once each month February through May, and twice in October.',
    'MJ': 'Once each month January through April.',
    'NS': 'This waterbody is not stocked with trout.',
    'Q': 'Once in March as Children and Class Q.',
    'RR': 'Twice each spring by Railroad.',
    'W': 'Once in January, twice in February, and once each week March through May.',
    'XBW-F': 'After April (or after area opens to the public), twice a month February through April, once in May, and twice in October',
    'Y': 'Once in April.',
    'W-F': 'Once in January, twice in February, once each week March through May, and twice in October.',
    'MD': 'This waterbody is under Maryland regulations and stocking schedule(s).',
}
STOCKED_CODES = set('BA BW BW-F BW-Q M M-F MJ Q RR W XBW-F Y W-F'.split())


def fetch_labels():
    with urlopen(Request(SOURCE+'?f=json', headers={'User-Agent':'RegionalTroutFinder/1.0'}), timeout=60) as response:
        meta = json.load(response)
    if meta.get('geometryType') != 'esriGeometryPolyline':
        raise RuntimeError('Unexpected WV geometry type')
    domain = next(f['domain'] for f in meta['fields'] if f['name']=='StockCode')
    if domain.get('type') != 'codedValue':
        raise RuntimeError('Unexpected stocking code domain')
    return {v['code']:v['name'] for v in domain['codedValues']}


def convert(features, labels=None):
    labels = STOCK_LABELS if labels is None else labels
    confirmed = {c for c in STOCK_LABELS if c in labels and ' '.join(str(labels[c]).split()) == ' '.join(STOCK_LABELS[c].split())}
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
        point = representative_point(f, (-83, 37, -77, 41))
        if point and (not g.get('point') or point[2] > g['point'][2]):
            g['point'] = point
        for field,target in [('StockExtent','extents'),('RegType','regs'),('StockCode','codes'),('NearCity','cities')]:
            if a.get(field): g[target].add(str(a[field]).strip())
    records=[]
    for key,g in sorted(groups.items()):
        name=g['name']; ident=hashlib.sha256('|'.join(key).encode()).hexdigest()[:16]
        codes=g['codes']
        stocked = 1 if codes and codes <= STOCKED_CODES and codes <= confirmed and not any('maryland' in r.lower() for r in g['regs']) else 0 if codes == {'NS'} and 'NS' in confirmed else None
        point=g.get('point')
        records.append(dict(id='wv-gis-'+ident,name=name,state='WV',county=g['county'],kind='stream',water_type='stream',is_stocked=stocked,is_wild=None,lat=point[1] if point else None,lon=point[0] if point else None,coordinate_status='approximate' if point else 'unknown',source_url=SOURCE,last_verified=date.today().isoformat(),regulations='; '.join(sorted(g['regs'])),default_stocking_schedule=' | '.join(labels.get(c, 'Unconfirmed agency code: '+c) for c in sorted(codes)),description='; '.join(sorted(g['extents'])) + (' | Nearby towns: '+', '.join(sorted(g['cities'])) if g['cities'] else ''),access_points=[]))
    return records,skipped

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--output',type=Path,default=Path('wv_candidates.json')); p.add_argument('--fixture',type=Path); args=p.parse_args()
    features=json.loads(args.fixture.read_text())['features'] if args.fixture else list(fetch())
    records,skipped=convert(features, STOCK_LABELS if args.fixture else fetch_labels())
    if not records: raise RuntimeError('No usable candidates; no output written')
    args.output.write_text(json.dumps(records,indent=2),encoding='utf-8')
    args.output.with_suffix('.skipped.json').write_text(json.dumps(skipped,indent=2),encoding='utf-8')
    print(f'{len(records)} candidates; {len(skipped)} skipped. Review existing IDs, water types and regulations before import.')

if __name__=='__main__': main()
