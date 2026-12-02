# Code Chapters

Turn a public GitHub repository into an architecture atlas, a source reader, and optional illustrated guides. Browse the architecture, drill into files, and check explanations against the pinned source snapshot.

The hosted service is at [code.koa.coach](https://code.koa.coach/). This repository contains the portable product source. You can run your own instance; it does not need a Koa account or access to the hosted service's infrastructure.

**Current status:** early software with explicit resource limits. The native atlas works without an AI provider. Generating books requires your own provider credentials and can incur provider charges. Generated explanations need human judgment; matching a citation to source bytes does not prove an explanation is correct.

## Run locally

Prerequisites:

- Linux x86_64 or ARM64, or macOS ARM64.
- Python 3.11 or newer, Git, Node.js 22 or newer, and npm.
- Rust and Cargo 1.94 or newer, and a C compiler/linker. The build downloads a pinned public Truss toolchain.
- Internet access to GitHub and the npm registry.

```sh
python3 tools/build.py
npm --prefix web ci --ignore-scripts
npm --prefix web run build
python3 tools/check.py
python3 tools/init.py --repository octocat/Spoon-Knife
python3 tools/serve.py
```

Open **http://localhost:8080**. Use `localhost` consistently: the guest reaction cookie is a Secure cookie, and browsers treat localhost as a trustworthy development origin. An external deployment needs HTTPS.

The first build compiles the pinned Truss bootstrap compiler and four native programs. Generated toolchains, binaries, source snapshots and databases stay in ignored local directories. `tools/init.py` acquires one public repository and makes the first native atlas. The browser's crawl form adds more repositories through the durable worker.

See [self-hosting](docs/self-hosting.md) for provider configuration, HTTPS, state, backups and limits.

## How it works

1. **Acquire public source.** Resolve a public GitHub repository and pin its commit. Fetch anonymously through a restricted transport. Repository hooks, build scripts and package installers are never run.
2. **Inventory and map.** Native Truss programs hash the source, enumerate supported declarations and create a hierarchy. Unsupported files and excluded entries remain visible in coverage rather than becoming invented analysis.
3. **Publish a checked snapshot.** Validate routes, source inventories, repository identity and content hashes. Publish a complete collection under a lock and switch the reader to it atomically.
4. **Write an optional book.** A separate resumable worker asks an AI provider to plan, write, review and repair chapters. Citation bounds and source hashes are checked separately from prose. Image generation is optional provider work.
5. **Read and discuss.** The React reader shows books and atlases beside source. Guest reactions and named comments use an opaque browser cookie, ownership checks, CSRF protection and rate limits.

Read the [architecture and trust boundaries](docs/architecture.md) for the modules, evidence model and limitations. That page explains which parts are deterministic and which parts use AI.

## Development

```sh
python3 tools/check.py
npm --prefix web run build
```

The checks exercise real native binaries, temporary Git repositories and SQLite stores, HTTP containment, source hashes, crawl admission, publication validation, book repair, and guest engagement. Provider tests use synthetic responses; they do not charge a live AI account. Browser checks against a real local instance complement these tests.

The portable launcher is a single-machine deployment with loopback services. The hosted service has separate infrastructure and authentication adapters. Operational host configuration, production state, credentials and private Git history are excluded from this release.

Contributions and feedback are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE). Third-party software retains its own licenses; see [NOTICE](NOTICE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
