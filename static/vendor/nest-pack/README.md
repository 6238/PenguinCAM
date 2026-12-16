# nest-pack (vendored)

[nest-pack](https://github.com/ItsJupiter21/nest-pack) v0.10.0 (commit `a82e780`), MIT, for the Layout step's
**Arrange automatically** button (2D). It packs the parts onto the machine in web workers, in the browser; the
server isn't involved. `wizard.js` loads it with `import()` only when the button is clicked.

| File | |
| --- | --- |
| `nest-pack.js` | The page's part: `parseExport`, `startNesting`, `checkLayout` (ES module, about 130 KB). |
| `nest-pack-worker.js` | The packing worker, the engine's WebAssembly inside it (ES module, about 1.7 MB; each worker loads it, cached). |
| `LICENSE`, `THIRD-PARTY.md` | nest-pack's licence and the notices of the code built into it (sparrow and SVGnest: MIT; jagua-rs: MPL-2.0; Clipper: BSL-1.0). Keep them with the files. |
| `build.sh` | Builds both files again from the pinned tag with esbuild: `static/vendor/nest-pack/build.sh`. The output is the same byte for byte. |

Its WebAssembly needs no content security policy change today (the app sets only `frame-ancestors`); a future
`script-src` would need `'wasm-unsafe-eval'`, and `worker-src` this folder.

Test: `node tests/browser/arrange.test.mjs` (headless Chromium against the local app).
