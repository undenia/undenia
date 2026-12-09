#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Removes the Undenia sensor (run as an administrator). The extension is
# deactivated through the host app (the system asks for confirmation unless
# an MDM profile marks it non-removable, in which case the profile must be
# removed first). Data in /Library/Application Support/Undenia is kept.
set -eu
console_user="$(/usr/bin/stat -f %Su /dev/console)"
uid="$(/usr/bin/id -u "$console_user")"
/bin/launchctl asuser "$uid" /Applications/Undenia.app/Contents/MacOS/Undenia --deactivate
/bin/rm -rf /Applications/Undenia.app
/usr/sbin/pkgutil --forget com.undenia.sensor || true
echo "Removed. Data kept in /Library/Application Support/Undenia (delete it manually if needed)."
