#!/bin/bash
# On the model host, restrict the application's SSH key to the inference socket.
set -euo pipefail
command -v socat >/dev/null
test -S /opt/tech-control-models/runtime/llama.sock
read -r kind key rest
[[ $kind == ssh-ed25519 && $key =~ ^[A-Za-z0-9+/=]+$ ]]
file=/home/ubuntu/.ssh/authorized_keys
test -f "$file"
entry='restrict,command="/usr/bin/socat -T 125 STDIO UNIX-CONNECT:/opt/tech-control-models/runtime/llama.sock"'
line="$entry $kind $key tech-control-worker"
if grep -Fq " $key " "$file"; then
  grep -Fxq "$line" "$file" || { echo 'Existing key has different options.' >&2; exit 1; }
else
  printf '\n%s\n' "$line" >> "$file"
fi
