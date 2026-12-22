#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Builds Undenia-Sensor-<version>.pkg: the user-space sensor daemon and its
# launchd job. The Endpoint Security system extension is NOT shipped (see
# sensor/macos/README.md); check-no-extension.sh refuses a package that
# contains one.
#
#   packaging/pkg/build.sh <path/to/undenia-sensor> <version> <out-dir>
#
# Signing is optional and comes from the environment (never from this
# repository): UNDENIA_INSTALLER_IDENTITY="Developer ID Installer: … (TEAMID)".
# The binary is signed beforehand (Developer ID Application, hardened
# runtime); notarization is a separate step (see README.md).
set -eu

BIN="$1"
VERSION="$2"
OUT="$3"
HERE="$(cd "$(dirname "$0")" && pwd)"

case "$VERSION" in
    *[!0-9.]*|"") echo "invalid version: $VERSION" >&2; exit 2 ;;
esac
[ -f "$BIN" ] && [ -x "$BIN" ] || { echo "$BIN is not an executable file" >&2; exit 2; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
ROOT="$WORK/root"
/usr/bin/install -d -m 0755 "$ROOT/Library/Application Support/Undenia/bin" "$ROOT/Library/LaunchDaemons"
/usr/bin/install -m 0755 "$BIN" "$ROOT/Library/Application Support/Undenia/bin/undenia-sensor"
/usr/bin/install -m 0644 "$HERE/launchd/com.undenia.sensor.plist" "$ROOT/Library/LaunchDaemons/com.undenia.sensor.plist"
/usr/bin/install -m 0755 "$HERE/uninstall.sh" "$ROOT/Library/Application Support/Undenia/bin/uninstall.sh"
/usr/bin/plutil -lint "$ROOT/Library/LaunchDaemons/com.undenia.sensor.plist" >/dev/null

# The payload must not contain the Endpoint Security extension.
"$HERE/check-no-extension.sh" "$ROOT"

/usr/bin/pkgbuild \
    --root "$ROOT" \
    --identifier com.undenia.sensor \
    --version "$VERSION" \
    --install-location / \
    --ownership recommended \
    --scripts "$HERE/scripts" \
    "$WORK/undenia-sensor-component.pkg"

set -- /usr/bin/productbuild --distribution "$HERE/distribution.xml" --package-path "$WORK" --version "$VERSION"
if [ -n "${UNDENIA_INSTALLER_IDENTITY:-}" ]; then
    set -- "$@" --sign "$UNDENIA_INSTALLER_IDENTITY" --timestamp
fi
mkdir -p "$OUT"
"$@" "$OUT/Undenia-Sensor-$VERSION.pkg"
"$HERE/check-no-extension.sh" "$OUT/Undenia-Sensor-$VERSION.pkg"
echo "built $OUT/Undenia-Sensor-$VERSION.pkg"
