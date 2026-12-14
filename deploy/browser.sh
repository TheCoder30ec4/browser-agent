#!/usr/bin/env bash
# Keeps Chromium running. The container must stay up, because the agent shares its network.
# --no-sandbox: Chromium's own sandbox needs rights that containers do not get by default. The container is the
# sandbox instead: no secrets, no volumes, no root, no capabilities.
# The DevTools port listens on loopback only, so nothing outside these two containers can reach it.
trap 'kill "$child" 2>/dev/null; exit 0' TERM INT
while true; do
  rm -rf /tmp/profile
  chromium --headless=new --no-sandbox --disable-dev-shm-usage --disable-gpu --disable-renderer-backgrounding \
    --disable-backgrounding-occluded-windows --no-first-run \
    --no-default-browser-check --disable-background-networking --window-size=1280,900 \
    --remote-debugging-port=9222 --user-data-dir=/tmp/profile about:blank &
  child=$!
  wait "$child"
  echo "Chromium stopped; starting it again." >&2
  sleep 1
done
