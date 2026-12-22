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
from .directory_geo import representative_point
from .directory_import import validate_water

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

def clean(v):
    return str(v).strip() if v is not None else ''


def convert(datasets, field_map=None):
    """Verified field names; IDs match the initial December 22 import.

    Legacy field-map argument is retained only for CLI compatibility.
    """
    groups = {}
    review = []
    known_types = {'PT','CRALO','YB','DH','CRAFFO','U16-65-BL','PTCR','TTALFO','TTAFO','ZC'}
    for layer, features in datasets.items():
        layer = str(layer)
        if int(layer) not in LAYERS:
            raise ValueError('Unexpected Maryland layer')
        for f in features:
            a = f['attributes']
            name = clean(a.get('LOCATION'))
            county = clean(a.get('County') or a.get('COUNTY'))
            regulation = clean(a.get('TYPE'))
            extent = clean(a.get('FGText'))
            oid = clean(a.get('OBJECTID'))
            point = representative_point(f, (-80, 37, -74, 41))
            reason = ''
            if 'bass' in regulation.lower():
                reason = 'Bass management'
            elif layer=='3' and clean(a.get('TYPECODE')) not in known_types:
                reason = 'Unconfirmed trout management type'
            elif not name or not county or not oid or not point:
                reason = 'Missing identity or valid geometry'
            elif not re.search(r'\b(creek|river|run|branch|fork|falls|brook|stream|tailwater)\b',name,re.I):
                reason = 'Possible non-stream'
            if reason:
                review.append({'layer':layer,'attributes':a,'reason':reason})
                continue
            if layer=='2':
                key = '|'.join((layer,name.casefold(),county.casefold(),oid))
                section = 'Mapped stocked section '+oid
            else:
                key = '|'.join((layer,name.casefold(),county.casefold(),extent.casefold() or oid))
                section = 'Management section '+oid
            ident = 'md-gis-'+hashlib.sha256(key.encode()).hexdigest()[:20]
            row = dict(id=ident,name=name,state='MD',county=county,kind='stream',water_type='stream',
                       section_name=section,lat=point[1],lon=point[0],coordinate_status='approximate',
                       is_stocked=1 if layer=='2' else None,is_wild=None,source_url=BASE+'/'+layer,
                       last_verified=date.today().isoformat(),description=extent or 'Agency mapped stocking location; date not established.',access_points=[])
            try:
                validate_water(row,'stream')
            except ValueError as exc:
                review.append({'layer':layer,'attributes':a,'reason':str(exc)})
                continue
            g = groups.setdefault(ident,row)
            g.setdefault('categories',set())
            if regulation:
                g['categories'].add(regulation)
    records = []
    for g in groups.values():
        cats = sorted(g.pop('categories'))
        g['regulations'] = '; '.join(cats)
        if len(cats)>1:
            g['regulations'] = 'Multiple mapped classifications; verify current regulations: '+g['regulations']
        g['description'] += ' | Public fishing access not verified.'
        records.append(g)
    return records,review

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,default=Path('md_candidates.json'))
    p.add_argument('--fixture',type=Path,help='JSON mapping layer IDs to feature arrays')
    p.add_argument('--field-map',type=Path,help='Deprecated compatibility option; verified agency fields are now built in')
    p.add_argument('--inspect',action='store_true',help='Print official layer field names and aliases')
    args=p.parse_args()
    if args.inspect:
        for k in LAYERS:
            meta=request(f'{BASE}/{k}'); print(k,meta.get('name'),json.dumps(meta.get('fields',[]),indent=2))
        return
    datasets={int(k):v for k,v in json.loads(args.fixture.read_text()).items()} if args.fixture else {k:list(fetch(k)) for k in LAYERS}
    records,review=convert(datasets)
    args.output.with_suffix('.review.json').write_text(json.dumps(review,indent=2),encoding='utf-8')
    if not records: raise RuntimeError('No usable candidates; inspect schema and review file')
    args.output.write_text(json.dumps(records,indent=2),encoding='utf-8')
    print(f'{len(records)} candidates; {len(review)} review items. Reconcile existing IDs before import.')

if __name__=='__main__': main()
