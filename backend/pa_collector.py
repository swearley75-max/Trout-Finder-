"""PFBC flowing-water candidate collector. Run with --help. Never writes to SQLite."""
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

def clean(v):
    return str(v).strip() if v is not None else ''


def convert(datasets):
    # IDs and section labels deliberately match the initial December 22 import.
    groups = {}
    review = []
    for layer, features in datasets.items():
        layer = str(layer)
        if int(layer) not in LAYERS:
            raise ValueError('Unexpected PFBC layer')
        for f in features:
            a = f['attributes']
            name = clean(a.get('WtrName'))
            counties = {clean(a.get(k)) for k in ('County','SecCnt1Nam','SecCnt2Nam','SecCnt3Nam')}
            counties.discard('')
            still = re.search(r'\b(lake|pond|reservoir|impoundment)\b', name, re.I)
            flowing = re.search(r'\b(creek|river|run|fork|branch|brook|stream|tributary|unt)\b',name,re.I)
            ending = re.search(r'\b(lake|pond|reservoir|impoundment)$',name,re.I)
            reason = ''
            if still and (not flowing or ending):
                reason = 'Possible still water'
            point = representative_point(f, (-81, 39, -74, 43))
            if not reason and (not name or not counties or not point):
                reason = 'Missing identity or valid geometry'
            if reason:
                review.append({'layer':layer,'attributes':a,'reason':reason})
                continue
            section = clean(a.get('SecNum'))
            upper, lower = clean(a.get('SecUpperLi')), clean(a.get('SecLowerLi'))
            if layer == '25':
                water = clean(a.get('RFP_WaterI')) or clean(a.get('WtrLatLon'))
                if not water or not upper or not lower:
                    review.append({'layer':layer,'attributes':a,'reason':'Missing natural reach identity'})
                    continue
                key = ('natural',water,upper,lower,name.casefold())
                label = f'Natural reproduction reach (PFBC {water}: {lower} to {upper})'
            else:
                gis = clean(a.get('GIS_Key'))
                if not gis or not section:
                    review.append({'layer':layer,'attributes':a,'reason':'Missing management section identity'})
                    continue
                key = ('managed',gis,name.casefold())
                label = f'Section {section} (PFBC {gis})'
            ident = 'pa-gis-'+hashlib.sha256('|'.join(key).encode()).hexdigest()[:20]
            row = dict(id=ident,name=name,state='PA',kind='stream',water_type='stream',
                       section_name=label,lat=point[1],lon=point[0],coordinate_status='approximate',access_points=[])
            try:
                validate_water(row, 'stream')
            except ValueError as exc:
                review.append({'layer':layer,'attributes':a,'reason':str(exc)})
                continue
            g = groups.setdefault(ident,dict(row,counties=set(),species_set=set(),notes=set(),layers=set(),regs=set()))
            g['section_name'] = label
            g['counties'].update(counties)
            g['layers'].add(layer)
            if clean(a.get('Fishery')):
                g['species_set'].add(clean(a['Fishery']))
            if clean(a.get('Reg_Name')):
                g['regs'].add(clean(a['Reg_Name']))
            for field in ('Limits','SecUpper_1','SecLower_1'):
                if clean(a.get(field)):
                    g['notes'].add(field+': '+clean(a[field]))
            if clean(a.get('StockingYe')):
                g['notes'].add('Stocking program year: '+clean(a['StockingYe']))
    records = []
    types = {'9':'Class A','25':'Natural reproduction','26':'Stocked trout'}
    for g in groups.values():
        layers = g.pop('layers')
        g['county'] = ', '.join(sorted(g.pop('counties')))
        g['species'] = '; '.join(sorted(g.pop('species_set')))
        g['regulations'] = '; '.join(sorted(g.pop('regs')))
        g['is_wild'] = 1 if layers & {'9','25'} else None
        g['is_stocked'] = 1 if '26' in layers else None
        sources = [BASE+'/'+k for k in sorted(layers)]
        g['source_url'] = sources[0]
        g['last_verified'] = date.today().isoformat()
        g['description'] = g['section_name']+' | '+', '.join(types[k] for k in sorted(layers))+' | '+'; '.join(sorted(g.pop('notes')))+' | Sources: '+', '.join(sources)+' | Representative location; public access not verified.'
        records.append(g)
    return records,review

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--output',type=Path,default=Path('pa_candidates.json')); p.add_argument('--fixture',type=Path,help='JSON mapping layer IDs to feature arrays'); args=p.parse_args()
    datasets={int(k):v for k,v in json.loads(args.fixture.read_text()).items()} if args.fixture else {k:list(fetch(k)) for k in LAYERS}
    records,review=convert(datasets)
    if not records: raise RuntimeError('No usable candidates; inspect source schema')
    args.output.write_text(json.dumps(records,indent=2),encoding='utf-8'); args.output.with_suffix('.review.json').write_text(json.dumps(review,indent=2),encoding='utf-8')
    print(f'{len(records)} candidates; {len(review)} review items. Reconcile existing IDs and sections before import.')
if __name__=='__main__': main()
