#!/bin/bash
# Run by the GitHub self-hosted runner (via sudo) on every push to main of the backend repo.
set -euo pipefail
BE=/var/www/fikarta/fikarta-backend
cd "$BE"
before=$(sudo -u www-data git rev-parse HEAD)
sudo -u www-data git pull -q origin main
after=$(sudo -u www-data git rev-parse HEAD)
echo "backend $before -> $after"
if sudo -u www-data git diff --name-only "$before" "$after" | grep -q '^requirements.txt$'; then
  sudo -u www-data ./venv/bin/pip install -q -r requirements.txt
fi
bash deploy/deploy_now.sh
