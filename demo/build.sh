#!/usr/bin/env bash
# Put the demo together in dist/demo: the page, its data, and the app's own IBM Plex fonts.
# The Pages workflow runs this too, so a local preview matches the published page.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p dist/demo/data dist/demo/fonts
cp demo/index.html demo/demo.css demo/demo.js demo/favicon.svg dist/demo/
cp demo/data/* dist/demo/data/
cp src/finmcp_eval/static/fonts/*.woff2 src/finmcp_eval/static/fonts/OFL-*.txt dist/demo/fonts/
echo "Built dist/demo"
