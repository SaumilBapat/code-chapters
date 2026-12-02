#!/usr/bin/env python3
"""Run portable checks using owned fixtures and the compiled native images."""
from pathlib import Path
import subprocess
import sys
ROOT = Path(__file__).resolve().parents[1]

def main():
    binary=ROOT/'.local/bin'
    for name in ['code-crawl-truss-runtime','code-crawl-service','code-crawl-truss-hierarchy']:
        if not (binary/name).is_file(): raise SystemExit('Run python3 tools/build.py first.')
    commands=[
        ['-m','unittest','discover','-s','control/tests'],
        ['-m','unittest','discover','-s','book/tests'],
        ['-m','unittest','discover','-s','hierarchy/tests'],
        ['runtime/tests/reference_audit.py',str(binary/'code-crawl-truss-runtime')],
        ['service/test_service.py',str(binary/'code-crawl-service')],
        ['service/test_collection.py',str(binary/'code-crawl-service')],
        ['deploy/test_collection_publication.py'],
        ['deploy/test_routes_publication.py'],
        ['deploy/test_release_validation.py'],
        ['deploy/test_book_release_validation.py'],
    ]
    for command in commands:
        print('Checking '+command[0],flush=True)
        subprocess.run([sys.executable,*command],cwd=ROOT,check=True)
    print('Portable checks passed.')

if __name__ == '__main__': main()
