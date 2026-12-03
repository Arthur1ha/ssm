# ELK browser dependency

`elk.bundled.js` is the unmodified browser bundle from `elkjs` **0.11.0**.
It supplies the `ELK` global before `src/utils/behaviorLayout.js` loads;
no npm install, bundler, CDN request or worker deployment is required.

- Upstream: https://github.com/kieler/elkjs
- Package: https://registry.npmjs.org/elkjs/-/elkjs-0.11.0.tgz
- License: [Eclipse Public License 2.0](elk.LICENSE.md), copied from the package.
- Bundle SHA-256: `cbf61b0182e9085d36dcd5b392f57cc816273169ac40bde80b52b808444c5cf8`

When upgrading, replace the bundle and license from the same published package,
record its version and checksum here, and run the behavior routing and browser
layout checks in `scripts/`.
