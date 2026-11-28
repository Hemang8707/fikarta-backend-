#!/usr/bin/env bash
# One-step deploy, run ON the server (for example from AWS EC2 Instance Connect in the browser):
#   cd /var/www/fikarta/fikarta-backend && sudo -u www-data git pull -q origin main && sudo bash deploy/deploy_now.sh
# Restarts the API (database migrations run on start), checks it, then rebuilds the website if Node is installed.
set -euo pipefail
cd /var/www/fikarta/fikarta-backend
echo "backend: $(git log --oneline -1)"
systemctl restart fikarta-backend
for i in $(seq 1 20); do
  curl -sf -o /dev/null "http://127.0.0.1:8000/api/v1/hindi?limit=1" && break
  sleep 1
done
systemctl is-active fikarta-backend
check() { printf '%-42s %s\n' "$1" "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8000$1")"; }
check /api/v1/logos/hdfc-bank.png              # expect 200
check "/api/v1/get-app?src=deploy_check"       # expect 302
check /api/m/statements/latest                 # expect 401 (route exists, needs sign-in)
check /api/v1/leads                            # expect 404 (admin key required)
python3 -c "import json;print('lender offers:', len(json.load(open('server/data/lender_offers.json'))))"

WEB=/var/www/fikarta/fikarta-web
if [ -d "$WEB/.git" ] && command -v npm >/dev/null 2>&1; then
  cd "$WEB"
  sudo -u www-data git pull -q origin main
  sudo -u www-data npm ci --silent && sudo -u www-data npx vite build >/dev/null
  echo "website rebuilt: $(git log --oneline -1)"
else
  echo "website: not rebuilt here (no git checkout or no Node). Upload dist from the dev machine."
fi
echo "done"
