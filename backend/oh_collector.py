"""Ohio reviewed river snapshot, not a live stocking scraper.

The December 22, 2026 directory IDs, coordinates and classifications are kept
unchanged. Coordinates identify USGS reference locations, not verified access
points or necessarily active gauges.
"""
import argparse
import json
from pathlib import Path

BROWN_SOURCE = 'https://ohiodnr.gov/discover-and-learn/education-training/wild-ohio-harvest-community/fishing-tips'
STEEL_SOURCE = 'https://dam.assets.ohio.gov/image/upload/ohiodnr.gov/documents/wildlife/fish-management/Ohio_Steelhead_Stockings_2021-2025.pdf'
REVIEWED = '2026-12-22'
LOCATIONS = [
    ('oh-clear-creek','Clear Creek','Fairfield / Hocking',39.588398,-82.578495,'03157000','Brown trout'),
    ('oh-vermilion-river','Vermilion River','Lorain',41.381990,-82.316827,'04199500','Steelhead'),
    ('oh-rocky-river','Rocky River','Cuyahoga',41.437826,-81.845136,'04201550','Steelhead'),
    ('oh-grand-river','Grand River','Lake',41.718934,-81.227879,'04212100','Steelhead'),
    ('oh-ashtabula-river','Ashtabula River','Ashtabula',41.855609,-80.762030,'04212500','Steelhead'),
    ('oh-conneaut-creek','Conneaut Creek','Ashtabula',41.926999,-80.603966,'04213000','Steelhead'),
    ('oh-cuyahoga-river','Cuyahoga River','Cuyahoga',41.395331,-81.629848,'04208000','Steelhead'),
]
EXISTING = [
    ('oh-mad-river','Mad River','Champaign / Logan','Brown trout'),
    ('oh-clear-fork-mohican','Clear Fork Mohican River','Ashland / Richland','Brown trout'),
    ('oh-chagrin-river','Chagrin River (Steelhead & Stocked Trout)','Lake / Cuyahoga','Steelhead'),
]


def source_for(species):
    return BROWN_SOURCE if species=='Brown trout' else STEEL_SOURCE


def collect():
    records = []
    for ident,name,county,lat,lon,site,species in LOCATIONS:
        records.append(dict(id=ident,name=name,state='OH',county=county,kind='stream',
                            water_type='stream',lat=lat,lon=lon,coordinate_status='approximate',
                            is_stocked=1,is_wild=None,species=species,source_url=source_for(species),
                            last_verified=REVIEWED,description='ODNR documented stocking program. Representative river location from USGS: https://waterdata.usgs.gov/monitoring-location/USGS-'+site+'/ . Public access and live gauge availability are not verified.',access_points=[]))
    for ident,name,county,species in EXISTING:
        # Minimal updates leave existing coordinates, gauges, and curated details intact.
        records.append(dict(id=ident,name=name,state='OH',county=county,kind='stream',
                            water_type='stream',is_stocked=1,species=species,
                            source_url=source_for(species),access_points=[]))
    return records


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,default=Path('oh_candidates.json'))
    args=p.parse_args()
    rows=collect()
    args.output.write_text(json.dumps(rows,indent=2,ensure_ascii=False),encoding='utf-8')
    print(f'{len(rows)} Ohio records: 7 new-water records and 3 existing ID updates. Not current stocking dates.')


if __name__=='__main__':
    main()
