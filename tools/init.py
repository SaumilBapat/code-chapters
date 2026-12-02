#!/usr/bin/env python3
"""Prepare a first immutable repository from public GitHub source, without executing it."""
import argparse
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from control.github import Limits, fetch_snapshot, resolve_public_repository


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', default='octocat/Spoon-Knife')
    parser.add_argument('--state', type=Path, default=ROOT/'.state')
    args = parser.parse_args()
    state = args.state.resolve()
    if (state/'current').exists() or (state/'current').is_symlink():
        parser.error('This state already has a release. Start the app and use its crawl form.')
    for name in ['code-crawl-service', 'code-crawl-truss-runtime', 'code-crawl-truss-hierarchy', 'code-crawl-truss-semantic']:
        if not (ROOT/'.local/bin'/name).is_file(): parser.error('Run python3 tools/build.py first.')
    if not (ROOT/'web/dist/index.html').is_file(): parser.error('Build the web client first.')
    (state/'releases').mkdir(parents=True, exist_ok=True, mode=0o700)
    repository = resolve_public_repository(args.repository)
    limits = Limits(minFreeDiskBytes=512*1024*1024, maxWorkBytes=512*1024*1024)
    with tempfile.TemporaryDirectory(prefix='bootstrap-', dir=state) as temporary:
        work = Path(temporary)
        source = work/'checkout.git'
        provenance = fetch_snapshot(repository, source, work_root=work, limits=limits)
        commit = provenance['commit']
        release = state/'releases'/'initial'
        subprocess.run([str(ROOT/'scripts/prepare-repository.sh'), str(source), str(release)], check=True, cwd=ROOT)
        metadata = json.loads((release/'data/meta.json').read_bytes())
        # Acquisition returns its resolved identity; the native bundle must agree.
        if metadata['commit'] != commit or metadata['repo'] != repository['repository']:
            raise ValueError('The native bundle differs from the anonymously acquired source.')
        shutil.copytree(ROOT/'web/dist', release/'web/dist', dirs_exist_ok=True)
        shutil.copytree(ROOT/'.local/bin', release/'bin', dirs_exist_ok=True)
        (release/'publication/public-github-repositories.json').write_text(json.dumps({
            'schema':'code-crawl-public-github-provenance-v1', 'repositories':[{
                'repository':repository['repository'], 'githubId':repository['github_id'],
                'visibility':'public', 'sourceCommit':commit,
                'snapshotSha256':metadata['snapshotSha256'], 'checkedAt':repository['checked_at'],
                'acquisition':'anonymous-github-https'}]}, indent=2)+'\n')
        spec = importlib.util.spec_from_file_location('collection', ROOT/'deploy/build-collection.py')
        collection = importlib.util.module_from_spec(spec); spec.loader.exec_module(collection)
        collection.validate(release)
        (state/'current').symlink_to(Path('releases')/'initial')
    print('Prepared '+repository['repository']+' at '+commit+'. Run python3 tools/serve.py.')


if __name__ == '__main__': main()
