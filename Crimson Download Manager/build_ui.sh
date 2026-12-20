#!/bin/bash
# Recompile the UI after editing src/app.jsx (needs esbuild on PATH, or Node.js for npx). The compiled web/app.js is already included.
set -e
cd "$(dirname "$0")"
if command -v esbuild >/dev/null 2>&1; then
  ESBUILD=(esbuild)
else
  ESBUILD=(npx --yes esbuild@0.21.5)
fi
"${ESBUILD[@]}" src/app.jsx --outfile=web/app.js --target=safari13 --jsx=transform --minify --legal-comments=none
echo "Built web/app.js ($(wc -c < web/app.js | tr -d ' ') bytes)"
