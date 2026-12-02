#!/usr/bin/env python3
"""Independent acceptance oracle; never used by the deployed crawler/server.

Compares native NDJSON with git's tree inventory, Python's SHA-256, and direct
byte positions. Exercises adversarial filename/string/inventory boundaries.
"""
from __future__ import annotations
import argparse
import collections
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile


def audit(binary: Path, root: Path, inventory: Path, output: Path) -> dict:
    with output.open('wb') as stream:
        subprocess.run([str(binary), 'crawl', str(root), str(inventory)], stdout=stream, check=True)
    records = [json.loads(line) for line in output.read_bytes().splitlines()]
    assert records[0]['schema'] == 'code-crawl-truss-ndjson-v1'
    assert records[-1]['kind'] == 'summary' and records[-1]['complete'] is True
    expected = {}
    for raw in inventory.read_bytes().split(b'\0'):
        if not raw:
            continue
        header, path = raw.split(b'\t', 1)
        mode = header.split(b' ', 1)[0]
        expected[path.decode('utf-8')] = mode in (b'100644', b'100755')
    files = {r['path']: r for r in records if r['kind'] == 'file'}
    assert len(files) == sum(r['kind'] == 'file' for r in records), 'duplicate file records'
    assert files.keys() == expected.keys(), 'inventory coverage differs'
    source = {}
    for path, regular in expected.items():
        record = files[path]
        if not regular:
            assert record['analysis'] == 'excluded'
            continue
        data = (root / path).read_bytes()
        source[path] = data
        assert record['sha256'] == hashlib.sha256(data).hexdigest(), path
        assert record['size'] == len(data), path
    nodes = {r['id'] for r in records if r['kind'] in ('file', 'symbol', 'package')}
    symbols = [r for r in records if r['kind'] == 'symbol']
    for symbol in symbols:
        data = source[symbol['file']]
        start, end = symbol['start'], symbol['end']
        assert data[start:end].decode('utf-8') == symbol['name'], symbol
        assert symbol['line'] == data[:start].count(b'\n') + 1, symbol
        assert symbol['column'] == start - data.rfind(b'\n', 0, start), symbol
    edges = [r for r in records if r['kind'] == 'edge']
    for edge in edges:
        assert edge['from'] in nodes, edge
        if edge['resolved']:
            assert edge['to'] in nodes, edge
    summary = records[-1]
    counts = collections.Counter(r['analysis'] for r in files.values())
    assert summary['files'] == len(files)
    assert summary['analyzed'] == counts['analyzed']
    assert summary['unsupported'] == counts['unsupported']
    assert summary['excluded'] == counts['excluded']
    assert summary['symbols'] == len(symbols)
    assert summary['edges'] == len(edges)
    assert summary['bytes'] == sum(len(b) for b in source.values())
    return summary


def boundary_cases(binary: Path) -> None:
    with tempfile.TemporaryDirectory(prefix='code-crawl-truss-boundaries-') as name:
        base = Path(name)
        root = base / 'source'
        root.mkdir()
        (root / 'package.truss').write_text('package "fixture" {}\n')
        odd_path = 'odd"line\nname.truss'
        (root / odd_path).write_text('// contract Fake {}\ncontract Real {}\n')
        (root / 'invalid.truss').write_bytes(b'function broken() {\xff}\n')
        (root / 'raw.rs').write_text('const TEXT: &str = r#"\nfn fake() {}\n"#;\nfn real() {}\n')
        (root / 'link').symlink_to('/etc/passwd')
        inventory = base / 'tree.bin'
        inventory.write_bytes(b''.join(
            (b'120000 blob ' if path == 'link' else b'100644 blob ') + b'0' * 40 + b'\t' + path.encode() + b'\0'
            for path in ['invalid.truss', 'link', odd_path, 'package.truss', 'raw.rs']
        ))
        output = base / 'one.ndjson'
        audit(binary, root, inventory, output)
        records = [json.loads(s) for s in output.read_bytes().splitlines()]
        assert [r['name'] for r in records if r['kind'] == 'symbol'] == ['Real', 'TEXT', 'real']
        invalid = next(r for r in records if r.get('path') == 'invalid.truss')
        assert invalid['analysis'] == 'unsupported' and invalid['reason'] == 'binary-or-invalid-utf8-content'
        two = subprocess.check_output([str(binary), 'crawl', str(root), str(inventory)])
        assert output.read_bytes() == two, 'native output is not deterministic'
        for bad in [b'100644 blob ' + b'0' * 40 + b'\t../escape\0', b'nope\tfile\0', b'100644 blob ' + b'z' * 40 + b'\tfile\0']:
            inventory.write_bytes(bad)
            result = subprocess.run([str(binary), 'crawl', str(root), str(inventory)], capture_output=True)
            assert result.returncode != 0
            assert b'"kind":"summary"' not in result.stdout


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--inventory', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    boundary_cases(args.binary.resolve())
    result = {'boundaries': 'passed'}
    if args.root:
        assert args.inventory and args.output
        result['snapshot'] = audit(args.binary.resolve(), args.root.resolve(), args.inventory.resolve(), args.output.resolve())
    print(json.dumps(result, indent=2))

if __name__ == '__main__':
    main()
