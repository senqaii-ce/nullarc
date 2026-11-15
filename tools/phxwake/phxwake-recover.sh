#!/bin/bash
# Invoked by phxwaked only after the wake helper fails. Keep the display gates
# closed, persist diagnostics, and request a normal reboot with GPU startup off.
# No GPU register access or retry of the failed bring-up belongs in this path.
G=/Users/Shared/gpu
ALLOW=/Library/GPUBundles/nvmtl-allow.txt
exec >>/var/log/phxwake.log 2>&1
echo "== $(date '+%F %T') wake recovery"
fail() { echo "wake recovery failed: $1; stopping automatic recovery"; exit 1; }
[ "$(id -u)" = 0 ] || fail "root required"
touch "$G/phxboot-off" && [ -f "$G/phxboot-off" ] || fail "cannot persist startup OFF"
rm -f "$G/phxboot-desktop-once" "$G/phxboot-m2" || fail "cannot remove startup requests"
[ ! -d "$ALLOW" ] || fail "allow list path is a directory"
wake_allow_tmp=$(mktemp "${ALLOW}.wake.XXXXXX") || fail "cannot stage restricted allow list"
trap 'rm -f "$wake_allow_tmp"' EXIT
printf '# wake recovery: built-in test programs only; startup disabled\n-WindowServer\n' > "$wake_allow_tmp" || fail "cannot write restricted allow list"
chmod 644 "$wake_allow_tmp" && mv -f "$wake_allow_tmp" "$ALLOW" || fail "cannot install restricted allow list"
# An already-absent one-shot is normal. Commit and recheck the single variable;
# never dump all NVRAM, and never reboot with a known surviving display request.
if nvram phxfb-boot >/dev/null 2>&1; then
    nvram -d phxfb-boot || fail "cannot clear display arming"
fi
nvram IONVRAM-FORCESYNCNOW-PROPERTY=phxfb || fail "cannot commit display disarming"
if nvram phxfb-boot >/dev/null 2>&1; then fail "display arming is still present"; fi
echo "wake failed: startup OFF, display disarmed; requesting normal restart"
sync || fail "cannot flush recovery state and logs"
shutdown -r now || fail "normal restart command failed"
