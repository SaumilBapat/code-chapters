# Initial portable release verification

The initial source was reviewed in a private repository before public publication. No private Git history, host topology, production state or operational credentials were exported.

The verification includes:

- A new checkout of the pinned public Truss compiler, followed by all four native builds.
- A clean Linux GitHub Actions build, locked browser installation and build, all portable checks, and real public GitHub sample initialization.
- Native containment, source identity, multi-repository isolation and publication validation checks.
- Real temporary SQLite and HTTP checks for guest ownership, CSRF, queue admission, leases and bounded worker behavior.
- A real standalone crawl of `octocat/Hello-World` through fetch, native indexing, publication activation and ready state.
- Independent desktop Chromium, mobile WebKit at 390 pixels and narrow Chromium at 320 pixels: library, crawl validation, atlas navigation and source drill-down. Reviewers independently hashed served source bytes and compared them with the pinned native digest.
- Book planning, evidence retrieval, provider contract, editorial review and repair tests with controlled provider responses. A live AI provider account was not exercised by the portable release checks.

An independent offline source audit and parent validation found two medium issues in the initial candidate: untrusted forwarded IP values could reset guest abuse limits, and fresh request keys could allocate unlimited aliases for one crawl. Before publication, the portable front door was changed to discard caller identity headers and supply a normalized transport address. An explicit proxy address option requires the operator's proxy to overwrite its header. Aliases are bounded per job and globally, with terminal retention. Real HTTP and SQLite regression tests cover the former attack paths.

The audit did not comprehensively verify the external Truss compiler, its standard library, browser dependencies, third-party providers or an operator's reverse proxy. Functional checks and source review are evidence with a finite scope; they do not guarantee that the software has no bugs or that generated explanations are correct.
