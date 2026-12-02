"""Publication boundary regressions; these never construct production hierarchy."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('publication', Path(__file__).resolve().parents[1] / 'package-scopes.py')
publication = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publication)


class PublicationTests(unittest.TestCase):
    def records(self, id_='repo:truss'):
        key = id_.encode().hex()
        manifest = {'snapshotSha256': 'a' * 64, 'rootKey': key, 'summary': {'nodes': 1}}
        scope = {'snapshotSha256': 'a' * 64, 'node': {'id': id_, 'key': key}, 'originalEvidence': {'resolved': False, 'line': 12}}
        return [{'kind': 'manifest', 'manifest': manifest}, {'kind': 'scope', 'key': key, 'scope': scope}, {'kind': 'complete', 'scopes': 1}]

    def run_records(self, directory, records):
        stream = directory / 'native.ndjson'
        stream.write_text(''.join(json.dumps(r) + '\n' for r in records))
        destination = directory / 'published'
        publication.publish(stream, destination)
        return destination

    def test_routes_exact_native_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            records = self.records()
            destination = self.run_records(Path(temporary), records)
            payload = json.loads((destination / 'scopes' / (records[1]['key'] + '.json')).read_text())
            self.assertEqual(payload, records[1]['scope'])

    def test_rejects_missing_completion(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                self.run_records(directory, self.records()[:-1])
            self.assertFalse((directory / 'published').exists())

    def test_rejects_duplicate_canonical_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            records = self.records()
            records.insert(2, records[1])
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                self.run_records(Path(temporary), records)

    def test_full_protocol_key_uses_safe_components(self):
        with tempfile.TemporaryDirectory() as temporary:
            key = '61' * 1024
            root = os.open(temporary, os.O_RDONLY | os.O_DIRECTORY)
            try:
                publication.write_scope(root, key, b'{"native":true}\n')
                parts = [key[i:i + 240] for i in range(0, len(key), 240)]
                directory = os.dup(root)
                try:
                    for part in parts[:-1]:
                        child = os.open(part, os.O_RDONLY | os.O_DIRECTORY, dir_fd=directory)
                        os.close(directory)
                        directory = child
                    descriptor = os.open(parts[-1] + '.json', os.O_RDONLY, dir_fd=directory)
                    with os.fdopen(descriptor, 'rb') as handle:
                        self.assertEqual(handle.read(), b'{"native":true}\n')
                finally:
                    os.close(directory)
            finally:
                os.close(root)


if __name__ == '__main__':
    unittest.main()
