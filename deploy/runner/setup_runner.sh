#!/bin/bash
# One-time setup of a GitHub self-hosted runner on this server (run as root, once per repo).
#   sudo bash setup_runner.sh backend <registration-token>
#   sudo bash setup_runner.sh web     <registration-token>
# Get the token from the repo on GitHub: Settings -> Actions -> Runners -> New self-hosted runner (valid for one hour).
# The runner runs as user 'ghrunner', connects out to GitHub (no inbound port), and may only sudo the two deploy scripts.
set -euo pipefail
KIND="${1:?backend or web}"
TOKEN="${2:?registration token}"
case "$KIND" in
  backend) REPO=https://github.com/Hemang8707/fikarta-backend- ;;
  web)     REPO=https://github.com/Hemang8707/Fikarta_frontend ;;
  *) echo "kind must be backend or web"; exit 1 ;;
esac
HERE=$(cd "$(dirname "$0")" && pwd)

id ghrunner >/dev/null 2>&1 || useradd --create-home --shell /bin/bash ghrunner
install -o root -g root -m 755 "$HERE/fikarta-deploy-backend.sh" /usr/local/bin/fikarta-deploy-backend
install -o root -g root -m 755 "$HERE/fikarta-deploy-web.sh" /usr/local/bin/fikarta-deploy-web
cat > /etc/sudoers.d/ghrunner <<'EOF'
ghrunner ALL=(root) NOPASSWD: /usr/local/bin/fikarta-deploy-backend, /usr/local/bin/fikarta-deploy-web *
EOF
chmod 440 /etc/sudoers.d/ghrunner
visudo -cf /etc/sudoers.d/ghrunner

DIR=/opt/actions-runner/$KIND
mkdir -p "$DIR"
if [ ! -x "$DIR/config.sh" ]; then
  VER=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest | python3 -c "import sys,json;print(json.load(sys.stdin)['tag_name'].lstrip('v'))")
  curl -fsSL -o /tmp/actions-runner.tgz "https://github.com/actions/runner/releases/download/v${VER}/actions-runner-linux-x64-${VER}.tar.gz"
  tar xzf /tmp/actions-runner.tgz -C "$DIR"
  rm -f /tmp/actions-runner.tgz
  "$DIR/bin/installdependencies.sh" >/dev/null
fi
chown -R ghrunner:ghrunner "$DIR"
sudo -u ghrunner "$DIR/config.sh" --unattended --replace --url "$REPO" --token "$TOKEN" \
  --name "fikarta-ec2-$KIND" --labels "fikarta-$KIND" --work _work
cd "$DIR"
./svc.sh install ghrunner
./svc.sh start
./svc.sh status | head -5
echo "runner fikarta-ec2-$KIND is installed and running"
