#!/bin/bash
# The reviewed template is sealed with the approved release receipt before staging.
set -u
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
readonly CANDIDATE='2e7df0db0a8cbd678f756ab7f86050d14f24a425'
readonly HELPER_COMMIT='__HELPER_COMMIT_SHA__'
readonly TARGET_DATA_UUID='__TARGET_DATA_UUID__'
readonly INSTALL_BOOT_UUID='__INSTALL_BOOT_UUID__'
readonly RECEIPT_SHA256='__CANDIDATE_RECEIPT_SHA256__'
readonly INSTALL_SHA256='__INSTALL_SHA256__'
readonly BACKUP_CODE_SHA256='__BACKUP_CODE_SHA256__'
readonly RECOVERY_CODE_SHA256='__RECOVERY_CODE_SHA256__'
readonly CLT_LAUNCH=__PINNED_CLT_LAUNCH__

publish() {
    local stamp helper result
    stamp=$(/bin/date -u '+%Y-%m-%dT%H:%M:%SZ') || stamp=yok
    helper=$HELPER_COMMIT
    [[ $helper =~ ^[0-9a-f]{40}$ ]] || helper=yok
    printf -v result '%s\nTarih (UTC): %s\nAday commit: %s\nYardımcı commit: %s' "$1" "$stamp" "$CANDIDATE" "$helper"
    printf '%s\n' "$result"
    if ! (
        umask 077
        target="$HOME/Desktop/Kur-PR1-sonuc.txt"
        if [ -L "$target" ] || { [ -e "$target" ] && [ ! -f "$target" ]; }; then
            exit 1
        fi
        pending=$(/usr/bin/mktemp "$HOME/Desktop/.Kur-PR1-sonuc.XXXXXX") || exit 1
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
    printf -v result 'Durum: %s\nEnvanter SHA-256: yok\nManifest SHA-256: yok\nAdım: %s\nHata kategorisi: %s\nGeri alma: yok\nEFI: yok' "$1" "$2" "$3"
    publish "$result"
}

verified_text() {
    local source value result
    source=$1
    value=$(/bin/cat "$source" 2>/dev/null) || return 1
    result=$(printf '%s' "$value" | /usr/bin/shasum -a 256 2>/dev/null) || return 1
    [ "${result%% *}" = "$2" ] || return 1
    printf '%s' "$value"
}

if ! [[ $HELPER_COMMIT =~ ^[0-9a-f]{40}$ && $RECEIPT_SHA256 =~ ^[0-9a-f]{64}$ &&
        $TARGET_DATA_UUID =~ ^[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}$ &&
        $INSTALL_BOOT_UUID =~ ^[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}$ ]]; then
    early_result 'başlatılmadı' packaging 'İncelenmiş paket mührü eksik.'
    exit 1
fi
if ! base=$(CDPATH= cd -P -- "$(/usr/bin/dirname -- "$0")" 2>/dev/null && /bin/pwd -P); then
    early_result 'başlatılmadı' packaging 'Başlatıcı klasörü okunamadı.'
    exit 1
fi
if ! install_code=$(verified_text "$base/install_pr1.py" "$INSTALL_SHA256") ||
   ! backup_code=$(verified_text "$base/backup_pr1.py" "$BACKUP_CODE_SHA256") ||
   ! recovery_code=$(verified_text "$base/revert_pr1.py" "$RECOVERY_CODE_SHA256"); then
    early_result 'başlatılmadı' packaging 'Yardımcı dosya özeti eşleşmedi.'
    exit 1
fi

# Pass the already verified Python source through authorization as data.
readonly bootstrap='import sys, types
for name, source in zip(("backup_pr1", "revert_pr1"), sys.argv[1:3]):
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(source, name + ".py", "exec"), module.__dict__)
code = sys.argv[3]
sys.argv = ["install_pr1.py", *sys.argv[4:]]
exec(compile(code, "install_pr1.py", "exec"), {"__name__": "__main__"})'
if ! result=$(/usr/bin/osascript - "$CLT_LAUNCH" "$bootstrap" "$backup_code" "$recovery_code" "$install_code" \
    "$base/candidate" "$RECEIPT_SHA256" "$TARGET_DATA_UUID" "$INSTALL_BOOT_UUID" 2>/dev/null <<'APPLESCRIPT'
on run argv
    set choices to {"PR 1'i kur", "GPU-kapalı açılışı doğrula ve tek denemeyi hazırla", "Deneme isteğini iptal et", "Eski sürücü dosyalarını geri al", "Eski servisleri geri yükle"}
    set actions to {"install", "verify-arm", "cancel-arm", "revert", "restore"}
    set selected to choose from list choices with prompt "RX16 PR 1 işlemini seçin. Yeniden başlatma ayrı bir işlemdir." default items {item 1 of choices} OK button name "Devam" cancel button name "İptal"
    if selected is false then return "APPROVAL_CANCELED"
    repeat with n from 1 to count choices
        if item 1 of selected is item n of choices then set actionName to item n of actions
    end repeat
    set shellCommand to item 1 of argv
    repeat with arg in {item 2 of argv, item 3 of argv, item 4 of argv, item 5 of argv, actionName, item 6 of argv, item 7 of argv, item 8 of argv, item 9 of argv}
        set shellCommand to shellCommand & " " & quoted form of (contents of arg)
    end repeat
    try
        do shell script shellCommand with administrator privileges without altering line endings
    on error number -128
        return "APPROVAL_CANCELED"
    end try
end run
APPLESCRIPT
); then
    early_result 'belirsiz' helper 'Operatör journal.json dosyasını kontrol etmeli.'
    exit 1
fi
if [ "$result" = 'APPROVAL_CANCELED' ]; then
    early_result 'iptal edildi' approval 'Yerel onay iptal edildi.'
elif [ -z "$result" ]; then
    early_result 'belirsiz' helper 'Operatör journal.json dosyasını kontrol etmeli.'
    exit 1
else
    publish "$result"
fi
