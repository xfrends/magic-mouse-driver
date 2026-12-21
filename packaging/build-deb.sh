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
DOC="$STAGE/usr/share/doc/$PKG"
install -d "$LIB" "$DOC" "$STAGE/usr/bin" "$STAGE/DEBIAN" \
    "$STAGE/usr/lib/systemd/user" "$STAGE/usr/lib/udev/rules.d" \
    "$STAGE/usr/share/applications" "$STAGE/usr/share/icons/hicolor/scalable/apps"

install -m 755 "$ROOT/magicmouse_driver.py" "$ROOT/magicmouse_settings.py" "$LIB/"
install -m 644 "$ROOT/config.example.toml" "$LIB/"
ln -s "../lib/$PKG/magicmouse_settings.py" "$STAGE/usr/bin/magic-mouse-settings"
ln -s "../lib/$PKG/magicmouse_driver.py" "$STAGE/usr/bin/magic-mouse-driver"

sed -e "s|@DIR@/README.md|/usr/share/doc/$PKG/README.md|" -e "s|@DIR@|/usr/lib/$PKG|g" \
    "$ROOT/systemd/$PKG.service" > "$STAGE/usr/lib/systemd/user/$PKG.service"
install -m 644 "$ROOT/packaging/70-$PKG.rules" "$STAGE/usr/lib/udev/rules.d/"
sed "s|@EXEC@|magic-mouse-settings|" "$ROOT/packaging/$APP_ID.desktop" \
    > "$STAGE/usr/share/applications/$APP_ID.desktop"
install -m 644 "$ROOT/packaging/$APP_ID.svg" "$STAGE/usr/share/icons/hicolor/scalable/apps/"

install -m 644 "$ROOT/README.md" "$ROOT/NOTICE" "$DOC/"
{
    echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
    echo "Upstream-Name: $PKG"
    echo "Source: https://github.com/xfrends/magic-mouse-driver"
    echo
    echo "Files: *"
    echo "Copyright: 2026 Frendi Triarista"
    echo "License: Apache-2.0"
    echo " On Debian systems the full text is in /usr/share/common-licenses/Apache-2.0."
} > "$DOC/copyright"

install -m 755 "$ROOT/packaging/debian/postinst" "$ROOT/packaging/debian/postrm" "$STAGE/DEBIAN/"
SIZE="$(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)"
sed -e "s|@VERSION@|$VERSION|" -e "s|@SIZE@|$SIZE|" "$ROOT/packaging/debian/control" > "$STAGE/DEBIAN/control"

find "$STAGE" -type d -exec chmod 755 {} +
mkdir -p "$OUT"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$OUT/${PKG}_${VERSION}_all.deb" >/dev/null
echo "$OUT/${PKG}_${VERSION}_all.deb"
