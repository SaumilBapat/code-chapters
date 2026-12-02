"""Tests for source-only guide input selection from a native bundle."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repository_evidence import RepositoryEvidence


class RepositoryEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.working = tempfile.TemporaryDirectory()
        self.addCleanup(self.working.cleanup)
        self.bundle = Path(self.working.name)
        code = "const program = new Command();\nexport function validateInput(value) {\n  if (!value) return false;\n  return true;\n}\n"
        files = {
            "README.md": "# Validator\n\nCheck entries before they reach storage. The service runs the app from the command line.\n\n## How it works\n\nThe check in `src/cli.ts` decides when to accept an input and records a useful rejection.\n\n```typescript\nif (validateInput(value)) {\n  return true;\n}\n```\n",
            "package.json": '{\n  "bin": { "validate": "dist/cli.js" }\n}\n',
            "src/cli.ts": code,
        }
        self.write_bundle(self.bundle, files, [
            {
                "kind": "symbol", "id": "symbol:src/cli.ts:30", "file": "src/cli.ts",
                "name": "validateInput", "symbolKind": "function", "line": 2,
                "evidence": "export function validateInput(value) {",
            },
            {
                "kind": "edge", "id": "reference:src/cli.ts", "from": "file:src/cli.ts",
                "to": "module:dependency", "file": "src/cli.ts", "line": 1,
                "method": "declared-reference", "relation": "imports", "resolved": False,
            },
        ])

    @staticmethod
    def write_bundle(bundle, files, additional_records=()):
        data = bundle / "data"
        (data / "architecture").mkdir(parents=True)
        records = []
        for path, content in files.items():
            source = bundle / "source" / path
            source.parent.mkdir(parents=True, exist_ok=True)
            raw = content.encode() if isinstance(content, str) else content
            source.write_bytes(raw)
            records.append({
                "kind": "file", "id": "file:" + path, "path": path,
                "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw),
            })
        records.extend(additional_records)
        records.append({"kind": "summary", "complete": True, "files": len(files)})
        snapshot = "".join(json.dumps(record) + "\n" for record in records).encode()
        snapshot_sha = hashlib.sha256(snapshot).hexdigest()
        (data / "snapshot.ndjson").write_bytes(snapshot)
        (data / "meta.json").write_text(json.dumps({
            "repo": "local:validator", "name": "Validator", "commit": "0" * 40,
            "snapshotSha256": snapshot_sha,
        }))
        (data / "architecture" / "index.json").write_text(json.dumps({
            "rootId": "repo:local/validator", "snapshotSha256": snapshot_sha,
            "lookup": [{"id": "repo:local/validator", "parentId": None}],
        }))

    def test_documentation_directs_selection_to_pinned_implementation(self):
        packet = RepositoryEvidence(self.bundle).context()
        self.assertEqual(packet["manifestEntrypoints"][0]["targets"], ["src/cli.ts"])
        self.assertEqual(packet["manifestEntrypoints"][0]["targetEvidence"][0]["line"], 1)
        self.assertEqual(packet["entrypoints"][0]["name"], "validateInput")
        self.assertEqual(packet["referencedSources"][0]["path"], "src/cli.ts")
        self.assertEqual(packet["documentedExamples"][0]["language"], "typescript")
        self.assertEqual(packet["relationships"][0]["classification"], "declared-reference")
        self.assertIs(packet["relationships"][0]["resolved"], False)
        self.assertIs(packet["provenance"]["runtimeTrace"], False)

    def test_source_anchors_reject_changed_files_and_symlinks(self):
        scanner = RepositoryEvidence(self.bundle)
        path = self.bundle / "source" / "src" / "cli.ts"
        self.assertIsNone(scanner.anchor("../package.json", 1, 1))
        path.write_text("different file")
        self.assertIsNone(RepositoryEvidence(self.bundle).anchor("src/cli.ts", 1, 1))
        path.unlink()
        path.symlink_to(self.bundle / "source" / "README.md")
        self.assertIsNone(RepositoryEvidence(self.bundle).anchor("src/cli.ts", 1, 1))

    def test_snapshot_and_hierarchy_are_bound_to_same_bytes(self):
        path = self.bundle / "data" / "architecture" / "index.json"
        hierarchy = json.loads(path.read_bytes())
        hierarchy["snapshotSha256"] = "incorrect"
        path.write_text(json.dumps(hierarchy))
        with self.assertRaisesRegex(ValueError, "Mixed snapshot"):
            RepositoryEvidence(self.bundle)

    def test_operation_query_returns_only_supported_candidate_or_none(self):
        scanner = RepositoryEvidence(self.bundle)
        self.assertEqual([item["name"] for item in scanner.operations(query="validate input")], ["validateInput"])
        self.assertEqual(scanner.operations(query="serialize"), [])

    def test_exports_keep_public_operations_in_a_small_library(self):
        library = self.bundle / "library"
        self.write_bundle(library, {
            "package.json": '{"exports": {"types": "./index.d.ts", "default": "./index.js"}}\n',
            "index.js": "export function readValue() { return 7; }\nexport function validateValue() { return true; }\n",
            "index.d.ts": "export function readValue(): number;\n",
        }, [
            {
                "kind": "symbol", "id": f"symbol:index.js:{i}", "file": "index.js",
                "name": name, "symbolKind": "function", "line": i,
                "evidence": f"function {name}() {{",
            }
            for i, name in enumerate(("readValue", "validateValue"), 1)
        ])
        packet = RepositoryEvidence(library).context()
        self.assertEqual(packet["manifestEntrypoints"][0]["exportTargets"], ["index.d.ts", "index.js"])
        self.assertEqual(packet["roles"][0]["kind"], "library")
        self.assertEqual({item["name"] for item in packet["operations"]}, {"readValue", "validateValue"})

    def test_docs_and_binary_coverage_have_no_inferred_runtime_behavior(self):
        documentation = self.bundle / "docs-only"
        binary = self.bundle / "binary-only"
        self.write_bundle(documentation, {
            "README.md": "# A reference\n\nA reference describing which stage consumes the data and how it interprets input.\n",
        })
        self.write_bundle(binary, {"release.dat": b"\x00\xff\xaf"})
        docs_packet = RepositoryEvidence(documentation).context()
        binary_packet = RepositoryEvidence(binary).context()
        self.assertEqual(docs_packet["roles"][0]["kind"], "documentation")
        self.assertEqual(docs_packet["entrypoints"], [])
        self.assertTrue(docs_packet["documentation"])
        self.assertEqual(binary_packet["documentation"], [])
        self.assertEqual(binary_packet["operations"], [])


if __name__ == "__main__":
    unittest.main()
