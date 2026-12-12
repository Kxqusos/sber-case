#!/bin/bash
# Run as root beside the unit files. Pass the pinned SSH host public key on stdin.
set -euo pipefail
: "${MODEL_HOST:?Private address of the model VM, including interface for link-local IPv6}"
[[ $MODEL_HOST =~ ^[a-fA-F0-9:]+(%[a-zA-Z0-9._-]+)?$ ]]
read -r kind key rest
[[ $kind == ssh-ed25519 && $key =~ ^[A-Za-z0-9+/=]+$ ]]
dir=/etc/tech-control-model
test -s "$dir/key"
printf 'tech-control-models-111 %s %s\n' "$kind" "$key" > "$dir/known_hosts"
printf 'MODEL_HOST=%s\n' "$MODEL_HOST" > "$dir/target"
chmod 644 "$dir/known_hosts" "$dir/target"
install -d -m 755 /opt/tech-control/inference
install -m 644 tech-control-model.socket tech-control-model@.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tech-control-model.socket
curl --max-time 12 --unix-socket /opt/tech-control/inference/qwen.sock --fail --silent --show-error http://localhost/health
