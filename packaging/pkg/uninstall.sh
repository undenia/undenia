#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Removes the Undenia sensor (run with sudo). Stopping the launchd job makes
# the sensor record sensor.stopped and sign its final checkpoint. Data in
# /Library/Application Support/Undenia (configuration, keys, buffer,
# exports) is kept.
set -eu
[ "$(/usr/bin/id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 1; }
/bin/launchctl bootout system/com.undenia.sensor 2>/dev/null || true
# The job ends once the sensor has signed its final checkpoint (at most the
# launchd ExitTimeOut of 20 s).
i=0
while /bin/launchctl print system/com.undenia.sensor >/dev/null 2>&1 && [ "$i" -lt 30 ]; do
    sleep 1
    i=$((i + 1))
done
/bin/rm -f /Library/LaunchDaemons/com.undenia.sensor.plist
/bin/rm -f "/Library/Application Support/Undenia/bin/undenia-sensor"
/usr/sbin/pkgutil --forget com.undenia.sensor >/dev/null 2>&1 || true
echo "Removed. Data kept in /Library/Application Support/Undenia (delete it manually if needed)."
