#!/bin/bash
# Run as root on the dedicated VM from an audited copy of this repository.
# Pass the initial application password on stdin. The VM keeps only its hash.
set -euo pipefail
umask 077
: "${ZT_IP:?Supply the private ZeroTier IPv4 address}"
: "${APP_ORIGIN:?Supply the public HTTPS origin}"
[[ $ZT_IP =~ ^[0-9.]+$ && $APP_ORIGIN =~ ^https://[a-z0-9.-]+$ ]]
id tech-runner >/dev/null
target=/opt/tech-control
install -d -m 700 "$target/deploy"
install -d -m 755 "$target/inference"
install -m 600 compose.yaml "$target/compose.yaml"
install -m 600 deploy/compose.yaml "$target/deploy/compose.yaml"
install -d -m 700 "$target/deploy/postgres"
install -m 600 deploy/postgres/Dockerfile deploy/postgres/.dockerignore "$target/deploy/postgres/"
install -m 644 deploy/gateway.conf "$target/deploy/gateway.conf"
install -m 755 deploy/deploy.sh /usr/local/sbin/tech-control-deploy
if [[ ! -s $target/.env ]]; then
  printf 'ZT_IP=%s\nAPP_ORIGIN=%s\nPOSTGRES_PASSWORD=%s\n' \
    "$ZT_IP" "$APP_ORIGIN" "$(openssl rand -hex 32)" > "$target/.env"
fi
if [[ ! -s $target/auth-initial ]]; then
  IFS= read -r password
  [[ ${#password} -ge 24 ]]
  printf '%s\n' "$password" | python3 backend/app/passwords.py > "$target/auth-initial.tmp"
  unset password
  chown 10001:10001 "$target/auth-initial.tmp"
  chmod 400 "$target/auth-initial.tmp"
  mv "$target/auth-initial.tmp" "$target/auth-initial"
fi
printf '%s\n' 'tech-runner ALL=(root) NOPASSWD: /usr/local/sbin/tech-control-deploy ""' > "$target/sudoers"
visudo -c -f "$target/sudoers"
install -m 440 "$target/sudoers" /etc/sudoers.d/tech-control
