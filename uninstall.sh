#!/usr/bin/env bash
# Stops and removes the user service. The mouse falls back to the kernel driver.
set -euo pipefail

UNIT="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/magic-mouse-driver.service"

systemctl --user disable --now magic-mouse-driver.service 2>/dev/null || true
systemctl --user disable --now magic-mouse-receiver.service 2>/dev/null || true
rm -f "$UNIT" "${UNIT%/*}/magic-mouse-receiver.service"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
rm -f "$DATA_DIR/applications/io.github.xfrends.MagicMouseDriver.desktop" \
      "$DATA_DIR/icons/hicolor/scalable/apps/io.github.xfrends.MagicMouseDriver.svg"
systemctl --user daemon-reload
echo "Dihapus. Config di ~/.config/magic-mouse-driver/ dibiarkan."
