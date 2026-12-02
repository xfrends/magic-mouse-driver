#!/usr/bin/env bash
# Stops and removes the user service. The mouse falls back to the kernel driver.
set -euo pipefail

UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/magic-mouse-driver.service"

systemctl --user disable --now magic-mouse-driver.service 2>/dev/null || true
rm -f "$UNIT"
systemctl --user daemon-reload
echo "Dihapus. Config di ~/.config/magic-mouse-driver/ dibiarkan."
