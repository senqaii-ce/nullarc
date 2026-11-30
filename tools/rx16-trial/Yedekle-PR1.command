#!/bin/bash
# The operator stages this file and the reviewed payload together on the owner's Desktop.
set -eu
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
readonly BOOT_UUID='ADA99E49-4CE1-447C-B65A-B6A3F3F66F4C'
readonly PAYLOAD_SHA256='f45ae814d7d66ab532cc09196fff3714a8a942d11cc285d8e906ce5a6567cce3'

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

publish_failure() {
    local failure
    printf -v failure '%s\nAdım: %s\nHata kategorisi: %s' "$1" "$2" "$3"
    publish_result "$failure"
}

if ! base=$(CDPATH= cd -P -- "$(/usr/bin/dirname -- "$0")" 2>/dev/null && /bin/pwd -P); then
    publish_failure 'Yedek başlatılmadı.' launcher 'Başlatıcı klasörü okunamadı.'
    exit 1
fi
if ! payload=$(/bin/cat "$base/backup_pr1.py" 2>/dev/null); then
    publish_failure 'Yedek başlatılmadı. Yardımcı dosya bulunamadı.' payload 'Yardımcı dosya okunamadı.'
    exit 1
fi
if ! hash=$(printf '%s' "$payload" | /usr/bin/shasum -a 256 2>/dev/null); then
    publish_failure 'Yedek başlatılmadı.' payload 'Yardımcı dosyanın özeti hesaplanamadı.'
    exit 1
fi
if [ "${hash%% *}" != "$PAYLOAD_SHA256" ]; then
    publish_failure 'Yedek başlatılmadı. Yardımcı dosyanın özeti eşleşmedi.' payload 'Yardımcı dosyanın özeti eşleşmedi.'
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
    publish_failure 'Yedek sonucu doğrulanamadı. Batuhan’a bildirin.' approval 'Yerel onay ya da yardımcı başlatma başarısız.'
    exit 1
fi
publish_result "$result"
