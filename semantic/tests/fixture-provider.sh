#!/bin/sh
set -eu
cat >/dev/null
cat <<'JSON'
{"title":"Fixture","summary":"Deterministic provider fixture","responsibilities":[],"dependencies":[],"risks":["Fixture only"],"evidence":[],"useCases":[],"components":[]}
JSON
