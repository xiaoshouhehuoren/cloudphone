#!/bin/bash
# Restore only wx5's existing WLAN on its reserved radio. No changes to other APs.
set -euo pipefail
umask 077
prop=/srv/vmdata/wx5/local/tmp/g98-wifi.prop
conf=/run/g98-wx5-ap/hostapd.conf
for attempt in {1..90}; do
    # The main service owns this AP if it has already created the interface.
    if [[ -e /sys/class/net/g98h5 ]]; then exit 0; fi
    if [[ -s $prop && -s /run/g98-wifi/dnsmasq.pid && -e /sys/class/net/br0 && -e /sys/class/net/wlan17 ]]; then
        [[ $(basename "$(readlink -f /sys/class/net/wlan17/phy80211)") == phy17 ]] || exit 1
        kill -0 "$(cat /run/g98-wifi/dnsmasq.pid)" 2>/dev/null && break
    fi
    sleep 1
done
kill -0 "$(cat /run/g98-wifi/dnsmasq.pid)"
[[ $(basename "$(readlink -f /sys/class/net/wlan17/phy80211)") == phy17 ]]
iw dev wlan17 info | grep -q 'type managed'
awk -F= '
    BEGIN {print "interface=wlan17\ndriver=nl80211\nbridge=br0\ncountry_code=CN\nwpa=2\nwpa_key_mgmt=WPA-PSK\nrsn_pairwise=CCMP\nwmm_enabled=1\nieee80211n=1"}
    $1=="ssid" {print; ssid++}
    $1=="psk" {print "wpa_passphrase=" substr($0,5); key++}
    $1=="band" {print "hw_mode=" $2; band++}
    $1=="channel" {print; channel++}
    END {if (ssid!=1 || key!=1 || band!=1 || channel!=1) exit 1}
' "$prop" > "$conf"
exec /usr/sbin/hostapd "$conf"
