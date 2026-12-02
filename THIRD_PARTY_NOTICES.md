# Third-party notices

The project is licensed under Apache-2.0. Its dependencies retain their own licenses.

- Native runtime adaptations: Truss, Copyright Bret Taylor, Apache-2.0. Retained notices and license are in `runtime/THIRD_PARTY_NOTICES.txt` and `runtime/third-party/truss-LICENSE.md`.
- The Truss compiler and standard library are fetched from the public `finiteloop/truss` repository at the exact commit pinned in `tools/build.py`; they are not published as this project's original work.
- React and React DOM: MIT.
- React Flow (`@xyflow/react` and `@xyflow/system`): MIT.
- Dagre and Graphlib (`@dagrejs`): MIT.
- Vite, the React Vite plugin and most browser tooling: MIT; TypeScript: Apache-2.0.

The exact browser dependency graph is in `web/package-lock.json`. Installed packages include their own notices and license text. A distribution that bundles these dependencies must retain the applicable notices; this source release does not vendor `node_modules` or compiled browser bundles.
