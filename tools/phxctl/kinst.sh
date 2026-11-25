#!/bin/bash
# Rebuild the Auxiliary kernel collection from /Library/Extensions (PhxAccel, and AppleHDA when present: Tahoe dropped
# it from the system, and kmutil only takes com.apple bundles given by path) and publish it after a check; the old one
# is kept in $BK (default /Users/Shared/gpu/backup). Run as root; takes effect at the next boot.
# PHXACCEL_UUID=<uuid>: publish only if the new collection's com.luuumi.PhxAccel has that UUID (the build just installed).
# Nothing is published unless kmutil succeeds, every wanted bundle is in the new collection and the old one is backed up
# byte for byte. Both inspections of the new collection must succeed, not only print the right lines (orch-131).
# PHX_AUX_KC, PHX_LE_DIR, PHX_KMUTIL_LOG: for tests only (sudo's env reset drops them in real use).
set -u
KC=${PHX_AUX_KC:-/Library/KernelCollections/AuxiliaryKernelExtensions.kc}; NEW=$KC.phx-new; BK=${BK:-/Users/Shared/gpu/backup}; TS=$(date +%Y%m%d-%H%M%S)
LE=${PHX_LE_DIR:-/Library/Extensions}; LOG=${PHX_KMUTIL_LOG:-/tmp/phx-kmutil.log}
EXTRA=(); WANT=(); [ -d $LE/PhxAccel.kext ] && { EXTRA+=(--bundle-path $LE/PhxAccel.kext); WANT+=(com.luuumi.PhxAccel); }
H=$LE/AppleHDA.kext
if [ -d $H ]; then
  for b in $H $H/Contents/PlugIns/IOHDAFamily.kext $H/Contents/PlugIns/AppleHDAController.kext $H/Contents/PlugIns/DspFuncLib.kext \
           $H/Contents/PlugIns/AppleHDAHardwareConfigDriver.kext $H/Contents/PlugIns/AppleMikeyDriver.kext; do EXTRA+=(--bundle-path $b); done
  WANT+=(com.apple.driver.AppleHDA com.apple.iokit.IOHDAFamily com.apple.driver.AppleHDAController)
fi
rm -f $NEW
kmutil create -n aux --volume-root / --allow-missing-kdk --kernel /System/Library/Kernels/kernel \
  -B /System/Library/KernelCollections/BootKernelExtensions.kc -S /System/Library/KernelCollections/SystemKernelExtensions.kc \
  --repository /Library/Extensions --repository /Library/Apple/System/Library/Extensions \
  ${EXTRA[@]+"${EXTRA[@]}"} -A $NEW -z > $LOG 2>&1
RC=$?; echo "kmutil rc=$RC"
[ $RC -eq 0 ] && [ -s $NEW ] || { echo "  kmutil failed -- not publishing"; tail -5 $LOG; rm -f $NEW; exit 1; }
INS=$(kmutil inspect -a x86_64 -A $NEW 2>/dev/null) || { echo "  kmutil inspect failed -- not publishing"; rm -f $NEW; exit 1; }
for b in ${WANT[@]+"${WANT[@]}"}; do echo "$INS" | grep -q "^$b[[:space:]]" || { echo "  MISSING: $b -- not publishing"; tail -5 $LOG; rm -f $NEW; exit 1; }; done
echo "$INS" | awk '{print "  " $1, $2}'
if [ -n "${PHXACCEL_UUID:-}" ]; then
  UU=$(kmutil inspect -a x86_64 -A $NEW --show-kext-uuids 2>/dev/null) || { echo "  kmutil inspect (UUIDs) failed -- not publishing"; rm -f $NEW; exit 1; }
  GOT=$(printf '%s\n' "$UU" | awk '$1 == "com.luuumi.PhxAccel" {gsub(/[()]/, "", $NF); print $NF}')
  [ "$GOT" = "$PHXACCEL_UUID" ] || { echo "  PhxAccel UUID in the new collection is '$GOT', want $PHXACCEL_UUID -- not publishing"; rm -f $NEW; exit 1; }
  echo "  PhxAccel UUID $GOT as expected"
fi
mkdir -p $BK || { echo "  no backup directory $BK -- not publishing"; rm -f $NEW; exit 1; }
if [ -f $KC ]; then
  cp -p $KC $BK/aux.kc.$TS && cmp -s $KC $BK/aux.kc.$TS || { echo "  backup of the old collection failed -- not publishing"; rm -f $NEW; exit 1; }
  echo "  old collection backed up and compared: $BK/aux.kc.$TS"
fi
mv -f $NEW $KC && echo "aux KC published (old one, if any: $BK/aux.kc.$TS)"
