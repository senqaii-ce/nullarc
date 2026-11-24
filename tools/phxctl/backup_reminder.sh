#!/bin/bash
# Days without a Claude session (orch-74): a notification when the last verified USB backup is older than 24 hours.
# Run by the user LaunchAgent local.rx16-backup-reminder (at login and every 6 hours); reads the backup record only.
R="$HOME/rx16-build/out/screen-e25-r2-0b1ea2a-20261122/backup-verified.json"
now=$(date +%s)
t=$(/usr/bin/plutil -extract t raw -o - "$R" 2>/dev/null | cut -d. -f1)
res=$(/usr/bin/plutil -extract result raw -o - "$R" 2>/dev/null)
if [ -z "$t" ] || [ "$res" != verified ] || [ $((now - t)) -gt 86400 ]; then
    if [ -n "$t" ]; then msg="Son dogrulanmis yedek $(( (now - t) / 86400 )) gun once. Claude u acip yedek iste."
    else msg="Dogrulanmis yedek kaydi okunamadi. Claude u acip yedek iste."; fi
    /usr/bin/osascript -e "display notification \"$msg\" with title \"RX16 yedek\""
fi
exit 0
