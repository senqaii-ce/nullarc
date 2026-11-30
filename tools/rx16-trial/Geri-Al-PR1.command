#!/bin/bash
# Review and seal this read-only button before staging it for the owner.
set -u
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
readonly TARGET_DATA_UUID='__TARGET_DATA_UUID__'
readonly HELPER_COMMIT='__HELPER_COMMIT_SHA__'
readonly PROVENANCE_SHA256='__PROVENANCE_SHA256__'
readonly REVERT_SHA256='__REVERT_SHA256__'
readonly BACKUP_CODE_SHA256='__BACKUP_CODE_SHA256__'

publish() {
    local stamp result
    stamp=$(/bin/date -u '+%Y-%m-%dT%H:%M:%SZ') || stamp=yok
    printf -v result '%s\nTarih (UTC): %s\nYardımcı commit: %s' "$1" "$stamp" "$HELPER_COMMIT"
    printf '%s\n' "$result"
    if ! (
        umask 077
        target="$HOME/Desktop/Geri-Al-PR1-sonuc.txt"
        if [ -L "$target" ] || { [ -e "$target" ] && [ ! -f "$target" ]; }; then
            exit 1
        fi
        pending=$(/usr/bin/mktemp "$HOME/Desktop/.Geri-Al-PR1-sonuc.XXXXXX") || exit 1
        trap '/bin/rm -f "$pending"' EXIT
        printf '%s\n' "$result" > "$pending" || exit 1
        /bin/mv -f "$pending" "$target"
    ); then
        printf '%s\n' 'Sonuç dosyası yazılamadı.' >&2
        return 1
    fi
}

early_result() {
    local result
    printf -v result 'Durum: %s\nAdım: %s\nHata kategorisi: %s\nEnvanter SHA-256: yok\nKurtarma bağımsızlığı: belirsiz' "$1" "$2" "$3"
    publish "$result"
}

verified_text() {
    local value result
    value=$(/bin/cat "$1" 2>/dev/null) || return 1
    result=$(printf '%s' "$value" | /usr/bin/shasum -a 256 2>/dev/null) || return 1
    [ "${result%% *}" = "$2" ] || return 1
    printf '%s' "$value"
}

if ! [[ $HELPER_COMMIT =~ ^[0-9a-f]{40}$ &&
        $TARGET_DATA_UUID =~ ^[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}$ ]]; then
    early_result 'başlatılmadı' 'paket' 'İncelenmiş paket mührü eksik.'
    exit 1
fi
if ! base=$(CDPATH= cd -P -- "$(/usr/bin/dirname -- "$0")" 2>/dev/null && /bin/pwd -P); then
    early_result 'başlatılmadı' 'paket' 'Başlatıcı klasörü okunamadı.'
    exit 1
fi
if ! revert_code=$(verified_text "$base/revert_pr1.py" "$REVERT_SHA256") ||
   ! backup_code=$(verified_text "$base/backup_pr1.py" "$BACKUP_CODE_SHA256"); then
    early_result 'başlatılmadı' 'paket' 'Yardımcı dosya özeti eşleşmedi.'
    exit 1
fi
provenance=''
if [ -n "$PROVENANCE_SHA256" ]; then
    if ! provenance=$(verified_text "$base/recovery-boot-evidence.json" "$PROVENANCE_SHA256"); then
        early_result 'başlatılmadı' 'paket' 'Açılış kanıtı özeti eşleşmedi.'
        exit 1
    fi
fi

readonly bootstrap='import sys,types; support=types.ModuleType("backup_pr1"); sys.modules["backup_pr1"]=support; exec(compile(sys.argv[1],"backup_pr1.py","exec"),support.__dict__); code=sys.argv[2]; sys.argv=["revert_pr1.py",*sys.argv[3:]]; exec(compile(code,"revert_pr1.py","exec"),{"__name__":"__main__"})'
if ! result=$(/usr/bin/osascript - "$bootstrap" "$backup_code" "$revert_code" "$TARGET_DATA_UUID" "$provenance" "$PROVENANCE_SHA256" 2>/dev/null <<'APPLESCRIPT'
on run argv
    try
        display dialog "Çalışan Tahoe açılışını ve PR 1 yedeğinin geri alma hedeflerini doğrula." buttons {"İptal", "Yalnız doğrula"} default button "Yalnız doğrula" cancel button "İptal"
        set shellCommand to "/usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin /Library/Developer/CommandLineTools/usr/bin/python3 -I -S -B -X utf8 -c"
        repeat with arg in argv
            set shellCommand to shellCommand & " " & quoted form of (contents of arg)
        end repeat
        do shell script shellCommand with administrator privileges without altering line endings
    on error number -128
        return "APPROVAL_CANCELED"
    end try
end run
APPLESCRIPT
); then
    early_result 'başlatılmadı' 'onay' 'Yerel onay veya yardımcı başlatma başarısız.'
    exit 1
fi
if [ "$result" = 'APPROVAL_CANCELED' ]; then
    early_result 'iptal edildi' 'onay' 'Yerel onay iptal edildi.'
elif [ -z "$result" ]; then
    early_result 'başarısız' 'sonuç' 'Yardımcı sonucu alınamadı.'
    exit 1
else
    publish "$result"
fi
