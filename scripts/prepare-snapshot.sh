#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    printf 'usage: prepare-snapshot.sh GIT_CHECKOUT NEW_SNAPSHOT_DIRECTORY\n' >&2
    exit 2
fi
python=${CODE_CRAWL_PYTHON:-python3}
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
checkout=$(CDPATH= cd -- "$1" && pwd)
destination=$2
runtime=${CODE_CRAWL_RUNTIME:-"$project/.local/bin/code-crawl-truss-runtime"}
if [ -e "$destination" ]; then
    printf 'snapshot destination already exists\n' >&2
    exit 2
fi
parent=$(CDPATH= cd -- "$(dirname -- "$destination")" && pwd)
stage=$(mktemp -d "$parent/.code-crawl-snapshot.XXXXXX")
trap 'chmod -R u+w "$stage" 2>/dev/null || true; rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM
commit=$(git -C "$checkout" rev-parse --verify HEAD^{commit})
mkdir -p "$stage/source" "$stage/data"
git -C "$checkout" ls-tree -rz --full-tree "$commit" > "$stage/data/inventory.git-tree"
"$python" "$project/scripts/materialize-source.py" "$checkout" "$stage/data/inventory.git-tree" "$stage/source"
chmod -R a-w "$stage/source"
"$runtime" crawl "$stage/source" "$stage/data/inventory.git-tree" > "$stage/data/snapshot.ndjson"

# Independent publication audit. It validates native output; it does not supply analysis.
"$python" - "$stage" "$commit" "$checkout" <<'PY'
from pathlib import Path
from datetime import datetime, timezone
import hashlib,json,re,subprocess,sys
from urllib.parse import urlparse
stage=Path(sys.argv[1]); commit=sys.argv[2]
records=[json.loads(line) for line in (stage/'data/snapshot.ndjson').read_text().splitlines() if line.strip()]
assert records[0]['kind']=='header' and records[0]['schema']=='code-crawl-truss-ndjson-v1'
summary=records[-1]
assert summary['kind']=='summary' and summary['complete'] is True
files=[r for r in records if r['kind']=='file']
symbols=[r for r in records if r['kind']=='symbol']
edges=[r for r in records if r['kind']=='edge']
assert len(files)==summary['files'] and len(symbols)==summary['symbols'] and len(edges)==summary['edges']
assert len({r['id'] for r in files})==len(files)
assert sum(r['analysis']=='analyzed' for r in files)==summary['analyzed']
assert sum(r['analysis']=='unsupported' for r in files)==summary['unsupported']
assert sum(r['analysis']=='excluded' for r in files)==summary['excluded']
allow=[]
for record in files:
    path=record['path']
    assert not path.startswith('/') and '..' not in path.split('/') and '\n' not in path and '\r' not in path
    full=stage/'source'/path
    if record.get('sha256'):
        assert full.is_file() and not full.is_symlink()
        assert hashlib.sha256(full.read_bytes()).hexdigest()==record['sha256'], path
        allow.append(path)
source_paths={r['path'] for r in files}
for symbol in symbols:
    assert symbol['file'] in source_paths
    assert symbol['line']>=1 and symbol['start']<=symbol['end']
    data=(stage/'source'/symbol['file']).read_bytes()
    assert symbol['end']<=len(data)
(stage/'data/source-allowlist.txt').write_text(''.join(path+'\n' for path in sorted(allow)))
try:
    origin=subprocess.check_output(['git','-C',sys.argv[3],'remote','get-url','origin'],text=True,stderr=subprocess.DEVNULL).strip()
except subprocess.CalledProcessError:
    origin=''
if origin.startswith('git@github.com:'):
    coordinate=origin.split(':',1)[1]
else:
    parsed=urlparse(origin)
    coordinate=parsed.path.lstrip('/') if parsed.hostname=='github.com' else ''
coordinate=coordinate.removesuffix('.git').rstrip('/')
if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',coordinate):
    coordinate='local:'+Path(sys.argv[3]).name
meta={'repo':coordinate,'name':coordinate.split('/')[-1].removeprefix('local:').capitalize(),'commit':commit,
      'createdAt':datetime.now(timezone.utc).isoformat(),'engine':'truss-native','coverage':summary,
      'snapshotSha256':hashlib.sha256((stage/'data/snapshot.ndjson').read_bytes()).hexdigest()}
if not coordinate.startswith('local:'):
    meta['sourceUrl']='https://github.com/'+coordinate
(stage/'data/meta.json').write_text(json.dumps(meta,indent=2)+'\n')
(stage/'data/run-state.json').write_text(json.dumps({'status':'complete','phase':'deterministic','commit':commit,'coverage':summary},indent=2)+'\n')
(stage/'data/analysis.json').write_text(json.dumps({'status':'pending','summary':None,'provider':None})+'\n')
print(json.dumps({'commit':commit,'files':len(files),'symbols':len(symbols),'edges':len(edges),'sourceHashesVerified':len(allow),'snapshotBytes':(stage/'data/snapshot.ndjson').stat().st_size}))
PY
"$python" "$project/deploy/build-routes.py" "$stage"
"$python" "$project/deploy/build-collection.py" "$stage"
mv "$stage" "$destination"
trap - EXIT
printf 'Published immutable snapshot in %s\n' "$destination"
