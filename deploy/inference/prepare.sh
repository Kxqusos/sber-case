#!/bin/bash
# Run once as root on the application VM. Only the public key leaves this VM.
set -euo pipefail
umask 077
if ! id tech-model-link >/dev/null 2>&1; then
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin tech-model-link
fi
install -d -o root -g tech-model-link -m 750 /etc/tech-control-model
cd /etc/tech-control-model
case ${1:-qwen} in
  qwen) key=key ;;
  wemm) key=wemm-key ;;
  *) exit 64 ;;
esac
if [[ ! -s $key ]]; then
  ssh-keygen -q -t ed25519 -N '' -C tech-control-worker -f "$key"
  chown tech-model-link:tech-model-link "$key"
  chmod 600 "$key"
fi
cat "$key.pub"
