#!/bin/bash
# Run as root beside the unit files. Pass the pinned SSH host public key on stdin.
set -euo pipefail
: "${MODEL_HOST:?Private address of the model VM, including interface for link-local IPv6}"
[[ $MODEL_HOST =~ ^[a-fA-F0-9:]+(%[a-zA-Z0-9._-]+)?$ ]]
read -r kind key rest
[[ $kind == ssh-ed25519 && $key =~ ^[A-Za-z0-9+/=]+$ ]]
dir=/etc/tech-control-model
case ${1:-qwen} in
  qwen) test -s "$dir/key"; unit=tech-control-model ;;
  wemm) test -s "$dir/wemm-key"; unit=tech-control-embedding ;;
  *) exit 64 ;;
esac
printf 'tech-control-models-111 %s %s\n' "$kind" "$key" > "$dir/known_hosts"
printf 'MODEL_HOST=%s\n' "$MODEL_HOST" > "$dir/target"
chmod 644 "$dir/known_hosts" "$dir/target"
install -d -m 755 /opt/tech-control/inference
install -m 644 "$unit.socket" "$unit@.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now "$unit.socket"
curl --max-time 12 --unix-socket "/opt/tech-control/inference/${1:-qwen}.sock" --fail --silent --show-error http://localhost/health
