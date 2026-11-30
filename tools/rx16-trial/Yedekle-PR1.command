#!/bin/bash
# The operator stages this file and the reviewed payload together on the owner's Desktop.
set -eu
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
readonly BOOT_UUID='ADA99E49-4CE1-447C-B65A-B6A3F3F66F4C'
readonly PAYLOAD_SHA256='9480c4e65a8894efaa7405b51d650e4fc749c889a4bb938cec24f8621b31599b'

base=$(CDPATH= cd -P -- "$(/usr/bin/dirname -- "$0")" && /bin/pwd -P)
if ! payload=$(/bin/cat "$base/backup_pr1.py" 2>/dev/null); then
    printf '%s\n' 'Yedek başlatılmadı. Yardımcı dosya bulunamadı.'
    exit 1
fi
hash=$(printf '%s' "$payload" | /usr/bin/shasum -a 256)
if [ "${hash%% *}" != "$PAYLOAD_SHA256" ]; then
    printf '%s\n' 'Yedek başlatılmadı. Yardımcı dosyanın özeti eşleşmedi.'
    exit 1
fi

printf '%s\n' 'Yedek hazırlanıyor. macOS yönetici onayı isteyecek.'
if ! result=$(/usr/bin/osascript - "$payload" "$BOOT_UUID" 2>/dev/null <<'APPLESCRIPT'
on run argv
    set shellPrefix to "/usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin /Library/Developer/CommandLineTools/usr/bin/python3 -I -S -X utf8 -c "
    set shellCommand to shellPrefix & quoted form of (item 1 of argv) & " " & quoted form of (item 2 of argv)
    do shell script shellCommand with administrator privileges without altering line endings
end run
APPLESCRIPT
); then
    printf '%s\n' 'Yedek sonucu doğrulanamadı. Onay tamamlanmadıysa yedek başlamadı. Batuhan’a bildirin.'
    exit 1
fi
printf '%s\n' "$result"
