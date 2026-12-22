#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Fails if any argument (directory, .tar.gz archive, .zip or .pkg installer)
# contains a system extension (*.systemextension, Contents/Library/
# SystemExtensions) or a file that requests the Endpoint Security
# entitlement. The macOS release ships the user-space sensor only.
#
#   packaging/pkg/check-no-extension.sh <path>...
#
# .pkg files are read with bsdtar (libarchive: /usr/bin/tar on macOS,
# package libarchive-tools on Linux).
set -eu

PATTERN='\.systemextension(/|$)|/SystemExtensions(/|$)'
ENTITLEMENT='com.apple.developer.endpoint-security.client'
status=0

bsdtar_cmd() {
    if command -v bsdtar >/dev/null 2>&1; then
        echo bsdtar
    elif [ "$(uname -s)" = Darwin ]; then
        echo /usr/bin/tar
    else
        echo "check-no-extension: bsdtar is required to read .pkg files" >&2
        exit 2
    fi
}

fail() {
    echo "::error::$1" >&2
    status=1
}

# Succeeds when a listing (one path per line on stdin) names an extension.
has_extension() {
    grep -Eiq "$PATTERN"
}

check_tree() {
    if find "$1" | has_extension; then
        fail "$1 contains a system extension"
    fi
    # Documentation may name the entitlement; binaries and property lists
    # must not request it.
    if grep -rlq --exclude='*.md' --exclude='*.txt' --exclude=LICENSE --exclude=NOTICE \
        "$ENTITLEMENT" "$1" 2>/dev/null; then
        fail "$1 contains a file that requests the Endpoint Security entitlement"
    fi
}

check_pkg() {
    tar="$(bsdtar_cmd)"
    work="$(mktemp -d)"
    "$tar" -xf "$1" -C "$work"
    if find "$work" | has_extension; then
        fail "$1 contains a system extension package"
    fi
    mkdir -p "$work/expanded"
    find "$work" -path "$work/expanded" -prune -o -name Payload -type f -print |
        while IFS= read -r payload; do
            "$tar" -xf "$payload" -C "$work/expanded"
        done
    check_tree "$work/expanded"
    rm -rf "$work"
}

[ "$#" -gt 0 ] || { echo "usage: $0 <path>..." >&2; exit 2; }
for p in "$@"; do
    case "$p" in
        *.pkg)
            if [ -d "$p" ]; then check_tree "$p"; else check_pkg "$p"; fi ;;
        *.tar.gz|*.tgz)
            if tar -tzf "$p" | has_extension; then
                fail "$p contains a system extension"
            fi
            work="$(mktemp -d)"; tar -xzf "$p" -C "$work"; check_tree "$work"; rm -rf "$work" ;;
        *.zip)
            if unzip -Z1 "$p" | has_extension; then
                fail "$p contains a system extension"
            fi ;;
        *)
            if [ -d "$p" ]; then check_tree "$p"
            else
                if echo "$p" | has_extension; then
                    fail "$p is a system extension"
                fi
                if grep -q "$ENTITLEMENT" "$p" 2>/dev/null; then
                    fail "$p requests the Endpoint Security entitlement"
                fi
            fi ;;
    esac
done
[ "$status" -eq 0 ] && echo "no system extension in: $*"
exit "$status"
