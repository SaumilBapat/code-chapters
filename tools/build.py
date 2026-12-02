#!/usr/bin/env python3
"""Build the native components from a pinned public Truss toolchain."""
import argparse
import os
from pathlib import Path
import platform
import subprocess

ROOT = Path(__file__).resolve().parents[1]
TRUSS_COMMIT = 'c27fce4136056b6c9467ccf2158944f01163fb81'

def run(args, **kwargs):
    subprocess.run([str(x) for x in args], check=True, cwd=ROOT, **kwargs)

def target():
    pair = (platform.system(), platform.machine().lower())
    supported = {('Darwin','arm64'):'aarch64-apple-darwin', ('Linux','aarch64'):'aarch64-unknown-linux-gnu', ('Linux','arm64'):'aarch64-unknown-linux-gnu', ('Linux','x86_64'):'x86_64-unknown-linux-gnu'}
    if pair not in supported: raise SystemExit('Supported native hosts: Linux x86_64/ARM64 and macOS ARM64.')
    return supported[pair]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compiler', type=Path, help='Use an already built compiler from the documented pinned Truss commit')
    parser.add_argument('--library', type=Path, help='Matching pinned Truss source checkout')
    args = parser.parse_args()
    library = args.library.resolve() if args.library else ROOT/'.tools/truss'
    if not library.exists():
        library.parent.mkdir(exist_ok=True)
        run(['git','clone','--filter=blob:none','--no-checkout','https://github.com/finiteloop/truss.git',library])
        run(['git','-C',library,'checkout','--detach',TRUSS_COMMIT])
    actual = subprocess.check_output(['git','-C',str(library),'rev-parse','HEAD'],text=True).strip()
    if actual != TRUSS_COMMIT: raise SystemExit('Truss checkout does not match the pinned public commit.')
    compiler = args.compiler.resolve() if args.compiler else library/'bootstrap/target/release/truss'
    if not compiler.exists():
        # This upstream revision uses if-let guards before their stable release.
        # Scope the feature opt-in to this trusted, pinned compiler build.
        env = dict(os.environ, RUSTC_BOOTSTRAP='1', RUSTFLAGS='-Zcrate-attr=feature(if_let_guard)')
        run(['cargo','build','--release','--locked','--offline','--manifest-path',library/'bootstrap/Cargo.toml','--target-dir',library/'bootstrap/target','--bin','truss'],env=env)
    env = dict(os.environ, TRUSS_LIBRARY_ROOT=str(library))
    destination = ROOT/'.local/bin'; destination.mkdir(parents=True, exist_ok=True)
    for package, name in [('runtime','code-crawl-truss-runtime'),('hierarchy','code-crawl-truss-hierarchy'),('semantic','code-crawl-truss-semantic'),('service','code-crawl-service')]:
        run([compiler,'fetch','--offline','--locked','--target',target(),package],env=env)
        run([compiler,'build',package,'--target',target(),'-o',destination/name],env=env)
    print('Native binaries built in .local/bin')

if __name__ == '__main__': main()
