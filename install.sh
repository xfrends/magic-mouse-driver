#!/usr/bin/env bash
# Installs magic-mouse-driver as a systemd *user* service. No sudo needed.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/magic-mouse-driver"

if [[ ! -r /dev/uinput || ! -w /dev/uinput ]] || ! id -nG | grep -qw input; then
    cat >&2 <<'EOF'
Tidak ada akses ke /dev/uinput atau /dev/input. Jalankan sekali:

  sudo usermod -aG input "$USER"
  echo 'KERNEL=="uinput", GROUP="input", MODE="0660"' | sudo tee /etc/udev/rules.d/99-uinput.rules
  sudo udevadm control --reload && sudo udevadm trigger /dev/uinput

lalu logout/login dan jalankan install.sh lagi.
EOF
    exit 1
fi

mkdir -p "$UNIT_DIR" "$CONF_DIR"
[[ -f "$CONF_DIR/config.toml" ]] || cp "$DIR/config.example.toml" "$CONF_DIR/config.toml"
sed "s|@DIR@|$DIR|g" "$DIR/systemd/magic-mouse-driver.service" > "$UNIT_DIR/magic-mouse-driver.service"

# Receiver for being controlled by another device; off until enabled in the app.
sed "s|@DIR@|$DIR|g" "$DIR/systemd/magic-mouse-receiver.service" > "$UNIT_DIR/magic-mouse-receiver.service"

# Settings app in the app menu (needs python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1).
APP_ID=io.github.xfrends.MagicMouseDriver
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
mkdir -p "$DATA_DIR/applications" "$DATA_DIR/icons/hicolor/scalable/apps"
sed "s|@EXEC@|/usr/bin/python3 $DIR/magicmouse_settings.py|" "$DIR/packaging/$APP_ID.desktop" \
    > "$DATA_DIR/applications/$APP_ID.desktop"
cp "$DIR/packaging/$APP_ID.svg" "$DATA_DIR/icons/hicolor/scalable/apps/"

systemctl --user daemon-reload
systemctl --user enable magic-mouse-driver.service
systemctl --user restart magic-mouse-driver.service
systemctl --user --no-pager --lines=5 status magic-mouse-driver.service || true

echo
echo "Terpasang. Konfigurasi: $CONF_DIR/config.toml"
echo "Ubah pengaturan lewat aplikasi \"Magic Mouse\" di menu aplikasi,"
echo "atau edit config lalu: systemctl --user reload magic-mouse-driver"
