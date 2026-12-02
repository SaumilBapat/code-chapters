#!/usr/bin/env python3
"""Initialize the public atlas from a pinned native source inventory."""

import json
from pathlib import Path
import sys


def main(bundle):
    data = Path(bundle) / "data"
    meta = json.loads((data / "meta.json").read_bytes())
    catalog = {
        "schema": "code-crawl-architecture-catalog-v1",
        "sourceRepository": meta["repo"],
        "sourceCommit": meta["commit"],
        "snapshotSha256": meta["snapshotSha256"],
        "reviewStatus": "inventory-only",
        "purpose": {"title": meta["name"] + " source inventory",
                    "summary": "Browse the pinned source, directory ownership, and declared relationships.",
                    "outcomes": [], "evidenceIds": []},
        "areas": [], "flows": [], "observations": [], "guarantees": [],
        "evidence": [], "drillPaths": [], "changeImpact": [],
    }
    (data / "architecture" / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
