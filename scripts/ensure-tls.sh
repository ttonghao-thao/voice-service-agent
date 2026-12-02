#!/bin/sh
set -eu
cd "$(dirname -- "$0")/.."
if [ "$(id -u)" != 0 ]; then
    echo "Run with sudo on the deployment host." >&2
    exit 1
fi
case "${1:-}" in
    '') ;;
    --scheduled) exec python3 scripts/ensure_tls.py --scheduled ;;
    *) echo "Usage: sudo ./scripts/ensure-tls.sh" >&2; exit 2 ;;
esac
python3 scripts/ensure_tls.py
instance=$(systemd-escape --path "$(pwd -P)")
timer="voice-service-agent-tls@$instance.timer"
if cmp -s deploy/voice-service-agent-tls@.service /etc/systemd/system/voice-service-agent-tls@.service &&
   cmp -s deploy/voice-service-agent-tls@.timer /etc/systemd/system/voice-service-agent-tls@.timer &&
   systemctl is-enabled --quiet "$timer" && systemctl is-active --quiet "$timer"; then
    exit 0
fi
install -m 644 deploy/voice-service-agent-tls@.service deploy/voice-service-agent-tls@.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now "$timer"
