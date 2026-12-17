#!/bin/sh
# Install desktop launchers and matching icons into a prefix or package root.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
destination="${DESTDIR:-}${PREFIX:-/usr/local}"
install -Dm644 "$root/data/icons/anpr-viewer.svg" "$destination/share/icons/hicolor/scalable/apps/anpr-viewer.svg"
install -Dm644 "$root/data/icons/se.danielnylander.anpr-viewer.svg" "$destination/share/icons/hicolor/scalable/apps/se.danielnylander.anpr-viewer.svg"
install -Dm644 "$root/data/anpr-viewer.desktop" "$destination/share/applications/anpr-viewer.desktop"
