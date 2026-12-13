#!/bin/bash
# Install the tested wx5 recovery units for one reserved radio at a time.
set -euo pipefail
n=${1:-}
[[ $n =~ ^[1-4]$ ]] || exit 2
cd "$(dirname "$0")"
radio=$((12+n))
u=g98-wx$n-ap-recovery
t=g98-wx$n-rescan
systemctl is-active --quiet g98-wifi-ap.service
test -s /srv/vmdata/wx$n/local/tmp/g98-wifi.prop
[[ $(basename "$(readlink -f /sys/class/net/wlan$radio/phy80211)") == phy$radio ]]
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for suffix in ap-recovery.sh ap-recovery.service rescan.service rescan.timer; do
    sed -e "s/wx5/wx$n/g" -e "s/g98h5/g98h$n/g" -e "s/wlan17/wlan$radio/g" -e "s/phy17/phy$radio/g" "g98-wx5-$suffix" > "$work/g98-wx$n-$suffix"
done
bash -n "$work/$u.sh"
for dest in /usr/local/sbin/$u /etc/systemd/system/$u.service /etc/systemd/system/$t.{service,timer}; do
    if [[ -e $dest || -L $dest ]]; then
        src=$work/${dest##*/}
        [[ $dest != /usr/local/sbin/* ]] || src=$src.sh
        cmp "$src" "$dest" || exit 1
    fi
done
install -m755 "$work/$u.sh" /usr/local/sbin/$u
install -m644 "$work"/*.{timer,service} /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/$u.service /etc/systemd/system/$t.{service,timer}
systemctl daemon-reload
systemctl enable "$t.timer"
systemctl enable --now "$u.service"
