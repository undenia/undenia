# SPDX-License-Identifier: Apache-2.0
# Evidence under /var/lib/undenia is kept on removal.
if [ "$1" -eq 0 ] && [ -d /run/systemd/system ]; then
    systemctl disable --now undenia-sensor.service >/dev/null 2>&1 || :
fi
