"""Coordinate state collectors; stage candidates and preview imports safely.
Run from project root: python -m backend.regional_collector --output-dir data/regional
Add --md-field-map PATH when verified; --db PATH previews against upgraded DB.
No production database writes are performed.
"""
import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

STATES = ('wv', 'pa', 'md', 'oh')

def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding='utf-8')

def run(output, field_map=None, db=None, fixtures=None):
    from .directory_import import import_directory
    output.mkdir(parents=True, exist_ok=True)
    report = {}; candidates = []; seen = set()
    with tempfile.TemporaryDirectory() as tmp:
        for state in STATES:
            if state == 'md' and not field_map:
                report[state] = {'status':'blocked', 'reason':'Verified Maryland field map required'}
                continue
            target = Path(tmp) / (state + '_candidates.json')
            cmd = [sys.executable, '-m', 'backend.'+state+'_collector', '--output', str(target)]
            if state == 'md': cmd += ['--field-map', str(field_map)]
            if fixtures and state != 'oh': cmd += ['--fixture', str(fixtures / (state+'.json'))]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900, check=True)
                rows = json.loads(target.read_text(encoding='utf-8'))
                if not isinstance(rows,list) or not rows: raise ValueError('Empty or invalid candidate list')
                ids = [r['id'] for r in rows]
                if len(set(ids)) != len(ids) or seen.intersection(ids): raise ValueError('Duplicate candidate IDs')
                if any(r.get('state') != state.upper() for r in rows): raise ValueError('Wrong state in candidate list')
                seen.update(ids); candidates.extend(rows)
                report[state] = {'status':'collected', 'count':len(rows), 'message':proc.stdout.strip()}
                for file in Path(tmp).glob(state+'_candidates*.json'):
                    (output/file.name).write_bytes(file.read_bytes())
            except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as exc:
                report[state] = {'status':'failed','reason':str(exc), 'stderr':str(getattr(exc,'stderr','') or '')[-4000:]}
    save(output/'regional_candidates.json', candidates)
    complete = all(report[s]['status']=='collected' for s in STATES)
    result = {'states':report,'all_states_collected':complete,'candidate_count':len(candidates),'fixture_mode':bool(fixtures),'preview':'not requested'}
    if db:
        if not db.is_file(): raise FileNotFoundError(db)
        # Copy via SQLite backup; never modify the source database.
        with sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True) as source, sqlite3.connect(':memory:') as copy:
            source.backup(copy); copy.execute('PRAGMA foreign_keys=ON')
            accepted=[]; review=[]
            for row in candidates:
                try:
                    import_directory(copy,[row],dry_run=False); accepted.append(row)
                except (ValueError, sqlite3.Error, KeyError, TypeError) as exc:
                    review.append({'record':row,'reason':str(exc)})
            save(output/'regional_preview_accepted.json',accepted)
            save(output/'regional_review.json',review)
            result['preview']={'accepted':len(accepted),'review':len(review),'foreign_key_errors':len(copy.execute('PRAGMA foreign_key_check').fetchall())}
    save(output/'regional_report.json',result)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-dir',type=Path,required=True)
    p.add_argument('--md-field-map',type=Path)
    p.add_argument('--db',type=Path)
    p.add_argument('--fixtures',type=Path)
    a=p.parse_args()
    result=run(a.output_dir,a.md_field_map,a.db,a.fixtures)
    print(json.dumps(result,indent=2))
    return 0 if result['all_states_collected'] else 2

if __name__=='__main__': sys.exit(main())
