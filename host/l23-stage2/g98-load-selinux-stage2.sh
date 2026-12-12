#!/bin/bash
set -eu
POLICY=/etc/g98/policy-full3.bin
EXPECTED=b2622dd5d803f4ae282796c2af1a7d798054d1c8e83aeaa76658a8a92c174e62
SIZE=617415
[ -f "$POLICY" ] || { echo "no policy at $POLICY"; exit 1; }
echo "$EXPECTED  $POLICY" | sha256sum -c -
size=$(wc -c < /sys/fs/selinux/policy 2>/dev/null || echo 0)
if [ "$size" != "$SIZE" ]; then
 previous=$(cat /sys/fs/selinux/enforce)
 trap 'printf "%s" "$previous" > /sys/fs/selinux/enforce' EXIT
 printf 0 > /sys/fs/selinux/enforce
 /usr/local/sbin/selinux_load "$POLICY"
fi
size=$(wc -c < /sys/fs/selinux/policy)
[ "$size" = "$SIZE" ]
printf 1 > /sys/fs/selinux/enforce
[ "$(cat /sys/fs/selinux/enforce)" = 1 ]
trap - EXIT
echo "G98 stage2 policy loaded ($size bytes), enforcing=1"
