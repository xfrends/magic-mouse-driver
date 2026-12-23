#!/usr/bin/env bash
# Builds dist/magic-mouse-driver_<version>_all.deb. Needs only dpkg-deb.
set -euo pipefail
umask 022

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG=magic-mouse-driver
APP_ID=io.github.xfrends.MagicMouseDriver
VERSION="${VERSION:-$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/magicmouse_driver.py")}"
OUT="$ROOT/dist"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

LIB="$STAGE/usr/lib/$PKG"
SHARE="$STAGE/usr/share"
DOC="$SHARE/doc/$PKG"
install -d "$LIB" "$DOC" "$STAGE/usr/bin" "$STAGE/DEBIAN" "$SHARE/$PKG" \
    "$STAGE/usr/lib/systemd/user" "$STAGE/usr/lib/udev/rules.d" "$SHARE/polkit-1/actions" \
    "$SHARE/applications" "$SHARE/icons/hicolor/scalable/apps"

install -m 755 "$ROOT/magicmouse_driver.py" "$ROOT/magicmouse_settings.py" \
    "$ROOT/magicmouse_receiver.py" "$ROOT/magicmouse_edge.py" "$ROOT/magicmouse_ask.py" "$ROOT/packaging/keyboard-access" "$LIB/"
install -m 644 "$ROOT/magicmouse_remote.py" "$ROOT/magicmouse_switch.py" \
    "$ROOT/magicmouse_settings_remote.py" "$ROOT/config.example.toml" "$LIB/"
for name in driver settings receiver; do
    ln -s "../lib/$PKG/magicmouse_$name.py" "$STAGE/usr/bin/magic-mouse-$name"
done

for unit in magic-mouse-driver magic-mouse-receiver; do
    sed -e "s|@DIR@/README.md|/usr/share/doc/$PKG/README.md|" -e "s|@DIR@|/usr/lib/$PKG|g" \
        "$ROOT/systemd/$unit.service" > "$STAGE/usr/lib/systemd/user/$unit.service"
done
install -m 644 "$ROOT/packaging/70-$PKG.rules" "$STAGE/usr/lib/udev/rules.d/"
# Not active here: keyboard-access copies it to /etc once the user allows it.
install -m 644 "$ROOT/packaging/71-magic-mouse-remote.rules" "$SHARE/$PKG/"
install -m 644 "$ROOT/packaging/$APP_ID.policy" "$SHARE/polkit-1/actions/"
sed "s|@EXEC@|magic-mouse-settings|" "$ROOT/packaging/$APP_ID.desktop" \
    > "$SHARE/applications/$APP_ID.desktop"
install -m 644 "$ROOT/packaging/$APP_ID.svg" "$SHARE/icons/hicolor/scalable/apps/"

install -m 644 "$ROOT/README.md" "$ROOT/NOTICE" "$DOC/"
cat > "$DOC/copyright" <<END
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: $PKG
Source: https://github.com/xfrends/magic-mouse-driver

Files: *
Copyright: 2026 Frendi Triarista
License: Apache-2.0
 On Debian systems the full text is in /usr/share/common-licenses/Apache-2.0.
END

install -m 755 "$ROOT"/packaging/debian/{postinst,prerm,postrm} "$STAGE/DEBIAN/"
SIZE="$(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)"
sed -e "s|@VERSION@|$VERSION|" -e "s|@SIZE@|$SIZE|" "$ROOT/packaging/debian/control" > "$STAGE/DEBIAN/control"

chmod 755 "$STAGE"
mkdir -p "$OUT"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$OUT/${PKG}_${VERSION}_all.deb" >/dev/null
echo "$OUT/${PKG}_${VERSION}_all.deb"
