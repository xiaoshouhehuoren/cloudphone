#!/bin/bash
set +e
[ "$#" -eq 1 ] || exit 1
MODE="$1"
BASE=/root/backup/l23_persistence_20261211
case "$MODE" in
 persistence) [ ! -f "$BASE/persistence-ok" ] || exit 0;;
 coldboot) [ ! -f "$BASE/coldboot-ok" ] || exit 0;;
 force) ;;
 *) exit 1;;
esac
RC=0
echo "eaa28bfa7bd568ea17004d34fa11b4dbded5397e6baf1842e9adee6110f080ba  $BASE/policy-full3.before-stage2-persistence" | sha256sum -c - || RC=1
echo "8b0ea0f3af98b274e53c6b55e4e99d5ea3fd0df618b70b6cb26a35681c327739  $BASE/g98-load-selinux.before-stage2-persistence" | sha256sum -c - || RC=1
echo "f71263956678093e4e54f0fc63ded735d8b0d592ffb4d9a0925528cbb47a6a80  /root/backup/l23_wx5_20261211/sepolicy.before-stage2" | sha256sum -c - || RC=1
if [ "$RC" = 0 ]; then
 printf 0 > /sys/fs/selinux/enforce || RC=1
 /usr/local/sbin/selinux_load /root/backup/l23_wx5_20261211/sepolicy.before-stage2 || RC=1
 install -m 0644 "$BASE/policy-full3.before-stage2-persistence" /etc/g98/.policy-full3.rollback && mv /etc/g98/.policy-full3.rollback /etc/g98/policy-full3.bin || RC=1
 install -m 0755 "$BASE/g98-load-selinux.before-stage2-persistence" /usr/local/sbin/.g98-load-selinux.rollback && mv /usr/local/sbin/.g98-load-selinux.rollback /usr/local/sbin/g98-load-selinux || RC=1
 printf 0 > /sys/fs/selinux/enforce || RC=1
 systemctl restart g98-selinux-policy.service || RC=1
fi
if [ "$RC" = 0 ]; then
 touch "$BASE/$MODE-rollback-complete"
 systemctl stop g98-stage2-persistence-rollback.timer g98-stage2-coldboot-rollback.timer 2>/dev/null
 echo "G98_STAGE2_$MODE_ROLLBACK_OK"
 exit 0
fi
echo "G98_STAGE2_$MODE_ROLLBACK_FAILED RC=$RC"
exit 1
