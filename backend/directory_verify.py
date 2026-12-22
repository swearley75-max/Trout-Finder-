"""Verify the saved expansion against a read-only copy of the live database."""
import argparse
import json
import sqlite3
from pathlib import Path

from .directory_import import import_directory

SNAPSHOTS = {
    'WV': 'wv_streams_corrected.json',
    'PA': 'pa_streams_sectioned.json',
    'MD': 'md_streams_corrected.json',
    'OH': 'oh_streams_corrected.json',
}


def verify(db, snapshot_dir):
    # Never write to the actual database; even the dry runs run in RAM.
    with sqlite3.connect(db.resolve().as_uri()+'?mode=ro', uri=True) as source:
        with sqlite3.connect(':memory:') as copy:
            source.backup(copy)
            copy.execute('PRAGMA foreign_keys=ON')
            before = dict(copy.execute('SELECT state,COUNT(*) FROM streams GROUP BY state'))
            result = {'stream_counts':before,'snapshots':{},'integrity':copy.execute('PRAGMA quick_check').fetchone()[0]}
            for state, filename in SNAPSHOTS.items():
                records = json.loads((snapshot_dir/filename).read_text(encoding='utf-8'))
                if not records or any(r['state'] != state for r in records):
                    raise ValueError(f'Invalid {state} snapshot')
                ids = {r[0] for r in copy.execute('SELECT id FROM streams WHERE state=?',(state,))}
                missing = sorted({r['id'] for r in records}-ids)
                r = import_directory(copy,records,dry_run=True)
                result['snapshots'][state] = {**r,'missing_ids':len(missing),'missing_examples':missing[:5]}
            result['counts_unchanged'] = before == dict(copy.execute('SELECT state,COUNT(*) FROM streams GROUP BY state'))
            result['verified'] = result['integrity']=='ok' and result['counts_unchanged'] and not any(v['missing_ids'] for v in result['snapshots'].values())
            return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,required=True)
    p.add_argument('--snapshot-dir',type=Path,required=True)
    a=p.parse_args()
    result=verify(a.db,a.snapshot_dir)
    print(json.dumps(result,indent=2))
    return 0 if result['verified'] else 2


if __name__=='__main__':
    raise SystemExit(main())
