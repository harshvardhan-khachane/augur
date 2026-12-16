#!/usr/bin/env bash
# Sets up augur's local stack (Firecrawl + SearXNG) inside WSL Ubuntu with Docker Engine.
# Run from Windows:  wsl -d Ubuntu -u root -- bash /mnt/c/path/to/augur/stack/setup-wsl.sh
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST=/opt/augur-stack
USER_NAME="${SUDO_USER:-$(getent passwd 1000 | cut -d: -f1)}"

if ! command -v docker >/dev/null; then
  echo "== installing Docker Engine"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq docker.io docker-compose-v2 >/dev/null
fi
if [ -d /run/systemd/system ]; then systemctl enable --now docker >/dev/null 2>&1 || true; else service docker start || true; fi
[ -n "$USER_NAME" ] && usermod -aG docker "$USER_NAME" || true
for i in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 1; done

echo "== copying stack to $DEST (Linux filesystem: much faster than /mnt/d)"
mkdir -p "$DEST/searxng"
cp "$SRC/docker-compose.yml" "$DEST/"
if [ ! -f "$DEST/searxng/settings.yml" ]; then
  sed "s/REPLACED_BY_SETUP_SCRIPT/$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')/" "$SRC/searxng/settings.yml" > "$DEST/searxng/settings.yml"
fi
cd "$DEST"
echo "== pulling images (~1.5 GB the first time)"
docker compose pull -q
echo "== starting"
docker compose up -d
echo "== waiting for services"
for i in $(seq 1 90); do
  fc=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:3002/ || true)
  sx=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:8888/search?q=test&format=json" || true)
  [ "$fc" = "200" ] && [ "$sx" = "200" ] && break
  sleep 2
done
echo "firecrawl: http://127.0.0.1:3002 ($fc)   searxng: http://127.0.0.1:8888 ($sx)"
