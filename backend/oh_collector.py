"""Export reviewed Ohio flowing-water candidates from ODNR references.
Offline snapshot, not a live stocking scraper. Never writes to the database.
Run: python oh_collector.py --output oh_candidates.json
"""
import argparse
import json
from pathlib import Path

TIPS = 'https://ohiodnr.gov/buy-and-apply/hunting-fishing-boating/fishing-resources/fishing-tips'
FORECAST = 'https://ohiodnr.gov/buy-and-apply/hunting-fishing-boating/fishing-resources/fishing-reports-forecasts'
MAPS = 'https://ohiodnr.gov/discover-and-learn/land-water/rivers-streams-wetlands/river-stream-fishing-maps'
REGS = 'https://dam.assets.ohio.gov/image/upload/odnr/documents/wildlife/laws-regs-licenses/OhioFishingRegs_English.pdf'
REVIEWED = '2026-12-21'
# Preserve known seed IDs and exact names. County values on existing records
# match the seed catalog; new records leave unverified counties blank.
WATERS = [
 ('oh-mad-river','Mad River','river','Champaign / Logan','Brown trout',1,'Mad River and tributaries: daily limit 2 trout, minimum 12 inches.',''),
 ('oh-clear-fork-mohican','Clear Fork Mohican River','river','Ashland / Richland','Brown trout',1,'Ashland County: daily limit 2, no minimum size. Richland County: daily limit 2, minimum 12 inches.',''),
 ('oh-clear-creek','Clear Creek','creek','Fairfield / Hocking','Brown trout',1,'Daily limit 2, no minimum size, within designated reach.','From the first CR 69 bridge east of CR 26/69 junction to US 33 bridge in Hocking County.'),
 ('oh-vermilion-river','Vermilion River','river','','Steelhead (rainbow trout)',1,'','Upstream from river mouth toward Wakeman Dam.'),
 ('oh-rocky-river','Rocky River','river','','Steelhead (rainbow trout)',1,'','Metroparks marina to Lagoon Dam.'),
 ('oh-chagrin-river','Chagrin River (Steelhead & Stocked Trout)','river','Lake / Cuyahoga','Steelhead (rainbow trout)',1,'Brook trout possession prohibited in river and tributaries.','River mouth to South Chagrin Reservation.'),
 ('oh-grand-river','Grand River','river','','Steelhead (rainbow trout)',1,'Brook trout possession prohibited in river and tributaries.','River mouth to Harpersfield Dam.'),
 ('oh-ashtabula-river','Ashtabula River','river','','Steelhead (rainbow trout)',1,'Brook trout possession prohibited in river and tributaries.','Lower river toward Smolen-Gulf covered bridge.'),
 ('oh-conneaut-creek','Conneaut Creek','creek','','Steelhead (rainbow trout)',1,'Brook trout possession prohibited in river and tributaries.','Ohio reach upstream toward Pennsylvania boundary.'),
 ('oh-cuyahoga-river','Cuyahoga River','river','','Steelhead (rainbow trout)',None,'','Lower river through Cuyahoga Valley toward Edison Dam.'),
]

def collect():
    records=[]
    for ident,name,kind,county,species,stocked,reg,section in WATERS:
        source=FORECAST if 'Steelhead' in species and stocked else TIPS
        description='ODNR fishing opportunity; public access and parking not verified. Official maps: '+MAPS
        if reg: description+=' Regulation reference (2026–27): '+REGS
        records.append(dict(id=ident,name=name,kind=kind,state='OH',county=county,
            region='Ohio',water_type=kind,species=species,is_stocked=stocked,is_wild=None,
            section_name=section,regulations=reg,description=description,source_url=source,
            last_verified=REVIEWED,lat=None,lon=None,coordinate_status='unknown',access_points=[]))
    return records

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,default=Path('oh_candidates.json'))
    args=p.parse_args()
    rows=collect()
    args.output.write_text(json.dumps(rows,indent=2,ensure_ascii=False),encoding='utf-8')
    print(f'{len(rows)} Ohio candidates exported. Review existing IDs, regulations and access before importing.')

if __name__=='__main__': main()
