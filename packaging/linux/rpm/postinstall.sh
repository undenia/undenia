# SPDX-License-Identifier: Apache-2.0
systemd-sysusers undenia-sensor.conf >/dev/null 2>&1 || :
systemd-tmpfiles --create undenia-sensor.conf >/dev/null 2>&1 || :
chown root:undenia /etc/undenia/sensor.toml || :
chmod 0640 /etc/undenia/sensor.toml || :
/usr/bin/undenia-sensor --config /etc/undenia/sensor.toml init || :
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload >/dev/null 2>&1 || :
    if [ "$1" -eq 1 ]; then
        systemctl enable --now undenia-sensor.service >/dev/null 2>&1 || :
    else
        systemctl try-restart undenia-sensor.service >/dev/null 2>&1 || :
    fi
fi
