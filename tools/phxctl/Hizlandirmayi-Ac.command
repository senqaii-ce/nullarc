#!/bin/bash
# The owner's "accelerate the next boot" (orch-73): double-click. Writes this boot's id into the request the guard
# reads at the next ordinary restart; the guard arms the accelerated boot only if this session stays healthy.
G=/Users/Shared/gpu
B=$(/usr/sbin/sysctl -n kern.bootsessionuuid)
if [ ! -e "$G/phxboot-daily" ]; then
  echo 'Gunluk hizlandirma kapali (bir hata yuzunden kapatildi ya da kurulmadi). Claude a yaz.'
  exit 0
fi
if [ ${#B} != 36 ]; then echo 'Acilis kimligi okunamadi. Claude a yaz.'; exit 0; fi
printf '%s\n' "$B" > /Users/Shared/rx16-hizlandirma-istegi &&
  echo 'Tamam. Apple menusu > Yeniden Baslat: bir sonraki acilis hizlandirmali olacak (bu oturumda hata gorulmezse).'
