#!/bin/bash
# The operator stages this file and the reviewed payload together on the owner's Desktop.
set -eu
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
readonly BOOT_UUID='ADA99E49-4CE1-447C-B65A-B6A3F3F66F4C'
readonly PAYLOAD_SHA256='cbce2ec0524c228415e5ae577aa63ec0b8c39d3d7932cbfd825c23cf34366349'

publish_result() {
    printf '%s\n' "$1"
    if ! (
        umask 077
        target="$HOME/Desktop/Yedekle-PR1-sonuc.txt"
        if [ -L "$target" ] || { [ -e "$target" ] && [ ! -f "$target" ]; }; then
            exit 1
        fi
        pending=$(/usr/bin/mktemp "$HOME/Desktop/.Yedekle-PR1-sonuc.XXXXXX") || exit 1
        trap '/bin/rm -f "$pending"' EXIT
        timestamp=$(/bin/date -u '+%Y-%m-%dT%H:%M:%SZ') || exit 1
        printf '%s\nTarih (UTC): %s\n' "$1" "$timestamp" > "$pending" || exit 1
        /bin/mv -f "$pending" "$target"
    ); then
        printf '%s\n' 'Sonuç dosyası yazılamadı.' >&2
        return 1
    fi
}

base=$(CDPATH= cd -P -- "$(/usr/bin/dirname -- "$0")" && /bin/pwd -P)
if ! payload=$(/bin/cat "$base/backup_pr1.py" 2>/dev/null); then
    publish_result 'Yedek başlatılmadı. Yardımcı dosya bulunamadı.'
    exit 1
fi
hash=$(printf '%s' "$payload" | /usr/bin/shasum -a 256)
if [ "${hash%% *}" != "$PAYLOAD_SHA256" ]; then
    publish_result 'Yedek başlatılmadı. Yardımcı dosyanın özeti eşleşmedi.'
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
    publish_result 'Yedek sonucu doğrulanamadı. Onay tamamlanmadıysa yedek başlamadı. Batuhan’a bildirin.'
    exit 1
fi
publish_result "$result"
