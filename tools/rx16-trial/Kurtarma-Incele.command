#!/bin/bash
# Review and seal this one-shot read-only button before staging it for the owner.
# The Mac operator first runs it over SSH, without sudo, as: bash Kurtarma-Incele.command --preflight
set -u
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
readonly HELPER_COMMIT='__HELPER_COMMIT_SHA__'
readonly INSPECT_SHA256='__INSPECT_SHA256__'
readonly REVERT_SHA256='__REVERT_SHA256__'
readonly BACKUP_CODE_SHA256='__BACKUP_SHA256__'
readonly CLT_LAUNCH=__PINNED_CLT_LAUNCH__
preflight=false
[ "$#" -eq 1 ] && [ "$1" = '--preflight' ] && preflight=true

publish() {
    local stamp result
    stamp=$(/bin/date -u '+%Y-%m-%dT%H:%M:%SZ') || stamp=yok
    printf -v result '%s\nTarih (UTC): %s\nYardımcı commit: %s' "$1" "$stamp" "$HELPER_COMMIT"
    printf '%s\n' "$result"
    "$preflight" && return 0
    if ! (
        umask 077
        target="$HOME/Desktop/Kurtarma-Incele-sonuc.txt"
        if [ -L "$target" ] || { [ -e "$target" ] && [ ! -f "$target" ]; }; then
            exit 1
        fi
        pending=$(/usr/bin/mktemp "$HOME/Desktop/.Kurtarma-Incele-sonuc.XXXXXX") || exit 1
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
    printf -v result 'Durum: %s\nAdım: %s\nHata kategorisi: %s' "$1" "$2" "$3"
    publish "$result"
}

verified_text() {
    local value result
    value=$(/bin/cat "$1" 2>/dev/null) || return 1
    result=$(printf '%s' "$value" | /usr/bin/shasum -a 256 2>/dev/null) || return 1
    [ "${result%% *}" = "$2" ] || return 1
    printf '%s' "$value"
}

if [ "$#" -ne 0 ] && ! "$preflight"; then
    early_result 'başlatılmadı' 'paket' 'Bilinmeyen argüman.'
    exit 1
fi
if ! [[ $HELPER_COMMIT =~ ^[0-9a-f]{40}$ ]]; then
    early_result 'başlatılmadı' 'paket' 'İncelenmiş paket mührü eksik.'
    exit 1
fi
if ! base=$(CDPATH= cd -P -- "$(/usr/bin/dirname -- "$0")" 2>/dev/null && /bin/pwd -P); then
    early_result 'başlatılmadı' 'paket' 'Başlatıcı klasörü okunamadı.'
    exit 1
fi
if ! inspect_code=$(verified_text "$base/inspect_pr1.py" "$INSPECT_SHA256") ||
   ! revert_code=$(verified_text "$base/revert_pr1.py" "$REVERT_SHA256") ||
   ! backup_code=$(verified_text "$base/backup_pr1.py" "$BACKUP_CODE_SHA256"); then
    early_result 'başlatılmadı' 'paket' 'Yardımcı dosya özeti eşleşmedi.'
    exit 1
fi

readonly bootstrap='import sys,types; mods=[types.ModuleType(n) for n in ("backup_pr1","revert_pr1")]; [sys.modules.__setitem__(m.__name__,m) or exec(compile(c,m.__name__+".py","exec"),m.__dict__) for m,c in zip(mods,sys.argv[1:3])]; code=sys.argv[3]; sys.argv=["inspect_pr1.py",*sys.argv[4:]]; exec(compile(code,"inspect_pr1.py","exec"),{"__name__":"__main__"})'
if "$preflight"; then
    # No administrator rights: nothing is mounted, the result goes to the operator's terminal only.
    /bin/bash -c "$CLT_LAUNCH"' "$@"' inspect "$bootstrap" "$backup_code" "$revert_code" "$inspect_code" --preflight
    exit
fi
if ! result=$(/usr/bin/osascript - "$CLT_LAUNCH" "$bootstrap" "$backup_code" "$revert_code" "$inspect_code" 2>/dev/null <<'APPLESCRIPT'
on run argv
    try
        display dialog "Tahoe Kurtarma görüntüsünü bir kez salt okunur incele. Hiçbir şey yazılmaz, yeniden başlatma olmaz." buttons {"İptal", "Salt okunur incele"} default button "Salt okunur incele" cancel button "İptal"
        set shellCommand to item 1 of argv
        repeat with arg in (items 2 thru -1 of argv)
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
