#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Builds Undenia-Sensor-<version>.pkg from a built Undenia.app.
#
#   packaging/pkg/build.sh <path/to/Undenia.app> <version> <out-dir>
#
# Signing is optional and comes from the environment (never from this
# repository): UNDENIA_INSTALLER_IDENTITY="Developer ID Installer: … (TEAMID)".
# Notarization is a separate step (see README.md).
set -eu

APP="$1"
VERSION="$2"
OUT="$3"
HERE="$(cd "$(dirname "$0")" && pwd)"

case "$VERSION" in
    *[!0-9.]*|"") echo "invalid version: $VERSION" >&2; exit 2 ;;
esac
[ -d "$APP/Contents/Library/SystemExtensions" ] || { echo "$APP has no embedded system extension" >&2; exit 2; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/root/Applications" "$OUT"
/usr/bin/ditto "$APP" "$WORK/root/Applications/Undenia.app"

# Component package: the app is not relocatable and always goes to /Applications.
/usr/bin/pkgbuild --analyze --root "$WORK/root" "$WORK/components.plist"
/usr/bin/plutil -replace 0.BundleIsRelocatable -bool NO "$WORK/components.plist"
/usr/bin/pkgbuild \
    --root "$WORK/root" \
    --component-plist "$WORK/components.plist" \
    --identifier com.undenia.sensor \
    --version "$VERSION" \
    --install-location / \
    --scripts "$HERE/scripts" \
    "$WORK/undenia-sensor-component.pkg"

set -- /usr/bin/productbuild --distribution "$HERE/distribution.xml" --package-path "$WORK" --version "$VERSION"
if [ -n "${UNDENIA_INSTALLER_IDENTITY:-}" ]; then
    set -- "$@" --sign "$UNDENIA_INSTALLER_IDENTITY" --timestamp
fi
"$@" "$OUT/Undenia-Sensor-$VERSION.pkg"
echo "built $OUT/Undenia-Sensor-$VERSION.pkg"
