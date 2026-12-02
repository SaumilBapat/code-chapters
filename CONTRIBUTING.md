# Contributing

Feedback, bug reports and pull requests are welcome. Include the repository commit, operating system, reproduction steps, expected behavior and actual behavior. Remove credentials, private source and guest identifiers from reports.

Build with `python3 tools/build.py`, install the locked browser dependencies, and run `python3 tools/check.py` plus `npm --prefix web run build`. UI changes should also be exercised in desktop and narrow mobile browsers against a real local instance.

Keep source acquisition, native evidence, queue state, publication state and viewer state separate. Do not execute a crawled repository, relax source identity checks, hide unsupported coverage or treat valid citations as proof of prose correctness. Use owned synthetic fixtures for tests. Contributions are accepted under Apache-2.0.
