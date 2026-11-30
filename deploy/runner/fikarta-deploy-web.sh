#!/bin/bash
# Run by the GitHub self-hosted runner (via sudo) on every push to main of the website repo.
# Copies the checked-out source, regenerates the website data from the verified database, builds, and swaps the site
# in only when the build succeeds (the previous build stays as dist.old).
set -euo pipefail
SRC="${1:?checkout dir}"
WEB=/var/www/fikarta/fikarta-web
BE=/var/www/fikarta/fikarta-backend
[ -f "$SRC/package.json" ] || { echo "not a website checkout: $SRC"; exit 1; }
old_lock=$(md5sum "$WEB/package-lock.json" 2>/dev/null | cut -d' ' -f1 || true)
rsync -a --exclude node_modules --exclude dist --exclude dist.old --exclude dist.new --exclude .git "$SRC"/ "$WEB"/
cd "$WEB"
if [ "$old_lock" != "$(md5sum package-lock.json | cut -d' ' -f1)" ]; then
  npm ci --no-audit --no-fund
fi
cd "$BE"
python3 export/sync_to_frontend.py | tail -3
python3 export/export_pages.py db/fikarta.db "$WEB"
rm -rf /tmp/fkcalcs && python3 export/export_calculators.py db/fikarta.db /tmp/fkcalcs "$WEB/public/data/all_calculators.json"
cp /tmp/fkcalcs/*.json "$WEB/public/data/calculators/"
cd "$WEB"
rm -rf dist.new
npx vite build --outDir dist.new --emptyOutDir > /tmp/fikarta-web-build.log 2>&1 || { tail -40 /tmp/fikarta-web-build.log; exit 1; }
[ -f dist.new/index.html ] || { echo "build has no index.html"; exit 1; }
rm -rf dist.old && mv dist dist.old && mv dist.new dist
chown -R www-data:www-data "$WEB"
echo "website deployed: $(ls dist | wc -l) entries"
