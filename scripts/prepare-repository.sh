#!/bin/sh
# Native scan and hierarchy -> validated repository bundle.
set -eu
if [ "$#" -ne 2 ]; then
    printf 'usage: prepare-repository.sh GIT_CHECKOUT NEW_REPOSITORY_BUNDLE\n' >&2
    exit 2
fi
python=${CODE_CRAWL_PYTHON:-python3}
# Worker code is staged once and reused for many independent source bundles.
export PYTHONDONTWRITEBYTECODE=1
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
checkout=$(CDPATH= cd -- "$1" && pwd)
destination=$2
if [ -e "$destination" ]; then printf 'repository destination already exists\n' >&2; exit 2; fi
parent=$(CDPATH= cd -- "$(dirname -- "$destination")" && pwd)
stage=$(mktemp -d "$parent/.code-crawl-repository.XXXXXX")
trap 'chmod -R u+w "$stage" 2>/dev/null || true; rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM
hierarchy=${CODE_CRAWL_HIERARCHY:-"$project/.local/bin/code-crawl-truss-hierarchy"}
if [ ! -x "$hierarchy" ]; then
    printf 'native hierarchy image not found; build the generic projector as documented in hierarchy/README.md or set CODE_CRAWL_HIERARCHY\n' >&2
    exit 2
fi
report_phase() { if [ -n "${CODE_CRAWL_PROGRESS_FILE:-}" ]; then printf '%s\n' "$1" > "$CODE_CRAWL_PROGRESS_FILE"; fi; }
report_phase scanning
"$project/scripts/prepare-snapshot.sh" "$checkout" "$stage/repository"
report_phase projecting
"$python" - "$stage/repository" "$hierarchy" "$stage/hierarchy.ndjson" <<'PY'
from pathlib import Path
import json,subprocess,sys
bundle=Path(sys.argv[1]);meta=json.loads((bundle/'data/meta.json').read_bytes())
coordinate=meta['repo'];identity='repo:'+('local/'+coordinate[len('local:'):] if coordinate.startswith('local:') else coordinate)
with Path(sys.argv[3]).open('wb') as output:
    subprocess.run([sys.argv[2],'project',str(bundle/'data/snapshot.ndjson'),identity,meta['name']],stdout=output,check=True)
PY
"$python" "$project/hierarchy/package-scopes.py" "$stage/hierarchy.ndjson" "$stage/repository/data/architecture"
"$python" "$project/scripts/write-structural-catalog.py" "$stage/repository"
report_phase validating
"$python" "$project/deploy/build-routes.py" "$stage/repository"
"$python" "$project/deploy/build-collection.py" "$stage/repository"
"$python" "$project/deploy/build-collection.py" "$stage/repository" --validate
mv "$stage/repository" "$destination"
printf 'Prepared validated repository bundle in %s\n' "$destination"
