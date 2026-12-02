"""Native CLI identity regressions. Fixtures remain in temporary local directories."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HIERARCHY = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('identity_reference_audit', HIERARCHY / 'audit-projection.py')
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)


def snapshot_bytes(paths):
    records = [{'kind': 'header', 'schema': 'code-crawl-truss-ndjson-v1'}]
    for index, path in enumerate(paths):
        content = ('function item_' + str(index) + '() -> UInt8 { 0 }\n').encode()
        records += [
            {'kind': 'file', 'id': 'file:' + path, 'path': path,
             'sha256': hashlib.sha256(content).hexdigest(), 'analysis': 'analyzed'},
            {'kind': 'symbol', 'id': 'symbol:' + path + ':0', 'file': path,
             'name': 'item_' + str(index), 'line': 1, 'start': 0, 'end': len(content) - 1},
            {'kind': 'package', 'id': 'package:fixture-' + str(index), 'file': path},
        ]
    records += [
        {'kind': 'edge', 'id': 'fixture:requires', 'from': 'file:' + paths[0],
         'to': 'package:fixture-1', 'file': paths[0], 'line': 1,
         'relation': 'requires', 'resolved': False},
        {'kind': 'summary', 'files': len(paths), 'symbols': len(paths), 'edges': 1, 'complete': True},
    ]
    return ''.join(json.dumps(record, separators=(',', ':')) + '\n' for record in records).encode()


class RepositoryIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configured = os.environ.get('HIERARCHY_IDENTITY_BINARIES')
        cls.binaries = [Path(path).resolve() for path in json.loads(configured)] if configured else [
            HIERARCHY.parent / '.local/bin/code-crawl-truss-hierarchy'
        ]
        if not cls.binaries or any(not path.is_file() for path in cls.binaries):
            raise unittest.SkipTest('build the native hierarchy before CLI qualification')

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.snapshot = self.directory / 'snapshot.ndjson'
        self.snapshot.write_bytes(snapshot_bytes(['src/widgets/widget.truss', 'README.truss']))

    def invoke(self, binary, *args):
        return subprocess.run([str(binary), *args], capture_output=True, timeout=45)

    def test_two_distinct_repositories_preserve_tree_source_and_relations(self):
        cases = [
            ('repo:example.org/team/widgets-v2', 'Café "Widgets"', ['src/widgets/widget.truss', 'README.truss']),
            ('repo:other/store', 'Store \\ tools', ['cli/main.truss', 'core/store.truss']),
        ]
        for root_id, label, paths in cases:
            self.snapshot.write_bytes(snapshot_bytes(paths))
            outputs = []
            for binary in self.binaries:
                with self.subTest(binary=binary.name, root=root_id):
                    result = self.invoke(binary, 'project', str(self.snapshot), root_id, label)
                    self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
                    stream = self.directory / (binary.name + '.ndjson')
                    stream.write_bytes(result.stdout)
                    audit = reference.audit(self.snapshot, stream, root_id, label)
                    self.assertEqual((audit['files'], audit['symbols']), (2, 2))
                    self.assertGreater(audit['aggregateRelations'], 0)
                    records = [json.loads(line) for line in result.stdout.splitlines()]
                    scopes = {r['scope']['node']['id']: r['scope'] for r in records if r['kind'] == 'scope'}
                    self.assertNotIn('repo:truss', scopes)
                    self.assertEqual(scopes[root_id]['node']['label'], label)
                    self.assertEqual(scopes[root_id]['node']['parentId'], None)
                    self.assertEqual(records[0]['manifest']['rootId'], root_id)
                    self.assertEqual(records[0]['manifest']['rootKey'], root_id.encode().hex())
                    for scope in scopes.values():
                        if scope['node']['id'] != root_id:
                            self.assertEqual(scope['ancestors'][0]['id'], root_id)
                    outputs.append(result.stdout)
            self.assertTrue(all(output == outputs[0] for output in outputs))

    def test_legacy_defaults_equal_explicit_truss_identity(self):
        outputs = []
        for binary in self.binaries:
            implicit = self.invoke(binary, 'project', str(self.snapshot))
            explicit = self.invoke(binary, 'project', str(self.snapshot), 'repo:truss', 'Truss')
            self.assertEqual(implicit.returncode, 0, implicit.stderr)
            self.assertEqual(explicit.returncode, 0, explicit.stderr)
            self.assertEqual(implicit.stdout, explicit.stdout)
            outputs.append(implicit.stdout)
        self.assertTrue(all(output == outputs[0] for output in outputs))

    def test_identity_boundaries_accept_1024_bytes(self):
        root_id = 'repo:' + 'x' * 1019
        label = 'é' * 512
        for binary in self.binaries:
            result = self.invoke(binary, 'project', str(self.snapshot), root_id, label)
            self.assertEqual(result.returncode, 0, result.stderr)
            root = next(json.loads(line)['scope']['node'] for line in result.stdout.splitlines()
                        if json.loads(line).get('kind') == 'scope')
            self.assertEqual(root['id'], root_id)
            self.assertEqual(root['label'], label)

    def test_invalid_identity_fails_before_emitting_or_reading_snapshot(self):
        cases = [
            ('', 'Widgets'), ('repo:', 'Widgets'), ('file:widgets', 'Widgets'),
            ('repo:widgets bad', 'Widgets'), ('repo:widgets\n', 'Widgets'),
            ('repo:é', 'Widgets'), ('repo:' + 'x' * 1020, 'Widgets'),
            ('repo:widgets', ''), ('repo:widgets', '   '), ('repo:widgets', 'x' * 1025),
            ('repo:widgets', 'Widget\n'), ('repo:widgets', 'Widget\t'),
            ('repo:widgets', 'Widget\x7f'), ('repo:widgets', 'Widget\u0085'),
            ('repo:widgets', b'Widget\xff'),
        ]
        missing = str(self.directory / 'does-not-exist.ndjson')
        for binary in self.binaries:
            for root_id, label in cases:
                with self.subTest(binary=binary.name, root=root_id, label=label):
                    result = self.invoke(binary, 'project', missing, root_id, label)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(result.stdout, b'')
                    self.assertIn(b'invalid repository', result.stderr)

    def test_argument_shape_and_command_errors(self):
        for binary in self.binaries:
            for args in [[], ['project'], ['project', str(self.snapshot), 'repo:widgets'],
                         ['project', str(self.snapshot), 'repo:widgets', 'Widgets', 'extra'],
                         ['other', str(self.snapshot)], ['project', '']]:
                with self.subTest(binary=binary.name, args=args):
                    result = self.invoke(binary, *args)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, b'')
                    self.assertTrue(result.stderr)


if __name__ == '__main__':
    unittest.main()
