#!/bin/bash
# On the model host, restrict the application's SSH key to the inference socket.
set -euo pipefail
command -v socat >/dev/null
case ${1:-qwen} in
  qwen) socket=/opt/tech-control-models/runtime/llama.sock ;;
  wemm) socket=/opt/tech-control-models/embeddings/wemm.sock ;;
  *) exit 64 ;;
esac
test -S "$socket"
read -r kind key rest
[[ $kind == ssh-ed25519 && $key =~ ^[A-Za-z0-9+/=]+$ ]]
file=/home/ubuntu/.ssh/authorized_keys
test -f "$file"
entry="restrict,command=\"/usr/bin/socat -T 125 STDIO UNIX-CONNECT:$socket\""
line="$entry $kind $key tech-control-worker"
if grep -Fq " $key " "$file"; then
  grep -Fxq "$line" "$file" || { echo 'Existing key has different options.' >&2; exit 1; }
else
  printf '\n%s\n' "$line" >> "$file"
fi
