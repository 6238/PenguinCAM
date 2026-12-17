#!/usr/bin/env bash
# Rebuilds nest-pack.js and nest-pack-worker.js in this folder from nest-pack's source.
#
#   static/vendor/nest-pack/build.sh                 # fetches the pinned tag from GitHub
#   static/vendor/nest-pack/build.sh ~/nest-pack     # or builds from a local checkout of it
#
# Needs git and Node (npx). Bumping nest-pack: change TAG and COMMIT, run this, test the
# Layout step's "Arrange automatically" button, and commit the new files together.
set -euo pipefail

TAG=v0.10.0
COMMIT=a82e780e4598264c9752dc2cf13bd103726af642
REPO=https://github.com/ItsJupiter21/nest-pack.git
ESBUILD=esbuild@0.28.2

out="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

if [ $# -ge 1 ]; then
  git -C "$1" archive "$TAG" | tar -x -C "$work"
else
  git clone --quiet --depth 1 --branch "$TAG" "$REPO" "$work/clone"
  [ "$(git -C "$work/clone" rev-parse HEAD)" = "$COMMIT" ] || { echo "$TAG is not $COMMIT" >&2; exit 1; }
  git -C "$work/clone" archive HEAD | tar -x -C "$work"
fi
grep -q '"version": "0.10.0"' "$work/package.json" || { echo "not nest-pack 0.10.0" >&2; exit 1; }

# The page's part: only what wizard.js uses. The packing engine (WebAssembly) is left to
# the worker; ./engine.js is only reached by pack(), which isn't exported here.
echo 'export { parseExport, checkLayout, startNesting } from "./src/index.js";' > "$work/entry.js"
npx --yes "$ESBUILD" "$work/entry.js" --bundle --format=esm --target=es2020 --minify \
  --legal-comments=inline --external:./engine.js "--outfile=$out/nest-pack.js"

# The worker: one self-contained module, the engine inside it.
npx --yes "$ESBUILD" "$work/src/worker.js" --bundle --format=esm --target=es2020 --minify \
  --legal-comments=inline "--outfile=$out/nest-pack-worker.js"

cp "$work/LICENSE" "$out/LICENSE"
cp "$work/THIRD-PARTY.md" "$out/THIRD-PARTY.md"

# Neither file may load anything else at run time.
if grep -q 'import(' "$out/nest-pack.js" "$out/nest-pack-worker.js"; then
  echo "a bundle still has a dynamic import()" >&2; exit 1
fi
ls -l "$out"/nest-pack*.js
