#!/bin/bash
# Installed by the administrator, never executed from a runner checkout.
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd /opt/tech-control
exec 9>.deploy.lock
flock -w 60 9
[[ $# == 0 ]] || exit 64
read -r backend
read -r frontend
read -r actor
[[ $backend =~ ^ghcr\.io/kxqusos/sber-case-backend@sha256:[0-9a-f]{64}$ ]]
[[ $frontend =~ ^ghcr\.io/kxqusos/sber-case-frontend@sha256:[0-9a-f]{64}$ ]]
[[ $actor =~ ^[a-zA-Z0-9_-]+(\[bot\])?$ ]]

# GitHub supplies a short-lived read-only token on stdin. Keep it off disk after use.
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d /run/tech-control.XXXXXXXX)
trap 'rm -f -- "$DOCKER_CONFIG/config.json"; rmdir -- "$DOCKER_CONFIG"' EXIT
docker login ghcr.io -u "$actor" --password-stdin
docker pull "$backend"
docker pull "$frontend"
docker logout ghcr.io
printf 'BACKEND_IMAGE=%s\nFRONTEND_IMAGE=%s\n' "$backend" "$frontend" > candidate.env

compose() {
  local release=$1
  shift
  docker compose -p tech-control --env-file .env --env-file "$release" \
    -f compose.yaml -f deploy/compose.yaml "$@"
}

activate() {
  compose "$1" up -d --wait --wait-timeout 120 --no-build --pull never || return 1
  compose "$1" exec -T worker python -c 'from app.db import engine; engine.connect().close()' || return 1
  # Test the session cookie through the frontend without publishing its port.
  compose "$1" exec -T frontend node -e '
    (async () => {
      const base = "http://127.0.0.1:3000/api/v1";
      const anon = await fetch(base + "/me");
      if (anon.status !== 401) throw Error("Anonymous access to API");
      const login = await fetch(base + "/demo/session", {
        method: "POST", headers: { Origin: process.argv[1] }
      });
      if (!login.ok) throw Error("Login failed");
      const cookie = login.headers.get("set-cookie").split(";")[0];
      const projects = await fetch(base + "/projects", { headers: { cookie } });
      if (!projects.ok || !(await projects.json()).items.length) throw Error("No project");
    })()
  ' "$(sed -n 's/^APP_ORIGIN=//p' .env)" || return 1
  local ip
  ip=$(sed -n 's/^ZT_IP=//p' .env)
  [[ $(curl -sS -m 8 -o /dev/null -w '%{http_code}' "http://$ip:8080/") == 401 ]]
}

compose candidate.env config --quiet
if activate candidate.env; then
  if [[ -f current.env ]]; then cp current.env previous.env; fi
  mv candidate.env current.env
  echo "Deployment verified."
else
  echo "Verification failed." >&2
  if [[ -f current.env ]]; then
    echo "Restoring previously active images." >&2
    activate current.env || echo "Rollback needs operator attention." >&2
  fi
  exit 1
fi
