#!/bin/bash
# RX16 freeze-hunt experiment chain (Claude, 2026-11-15). Runs at every login through a one-shot agent.
# Each experiment: a one-boot accelerated desktop (alias copy path) with ONE setting from list.txt applied by phxboot
# (phxboot-experiment), and the real-input workload for 20 minutes. A crash shows up as a non-accelerated boot with
# phase=running: its reset cause and flight record are saved, and the next experiment is armed. At the end the
# experiment file is removed, phxfb-alias-off restored and Claude resumed to summarise.
C=$(cd "$(dirname "$0")" && pwd)
exec >> "$C/chain.log" 2>&1
N=$(grep -c . "$C/list.txt"); i=$(cat "$C/index"); phase=$(cat "$C/phase")
now() { date '+%F %T'; }
entry() { sed -n "$(( $1 + 1 ))p" "$C/list.txt"; }
agent() {   # the next login runs this script again
  cat > "$HOME/Library/LaunchAgents/com.rx16.chain.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>com.rx16.chain</string><key>RunAtLoad</key><true/>
<key>ProgramArguments</key><array><string>/bin/sh</string><string>-c</string>
<string>rm -f "\$HOME/Library/LaunchAgents/com.rx16.chain.plist"; sleep 20; /usr/bin/open -a Terminal "$C/chain.command"</string></array>
</dict></plist>
PLIST
}
arm_next() {   # $1 = index to arm
  local e=$(entry "$1") name=${e%%|*} setting=${e#*|}
  printf '# %s\n%s\n' "$name" "$setting" > "$HOME/rx16-build/out/next-experiment"
  sudo -n /usr/bin/install -o root -g wheel -m 644 /Users/batuhankaraca/rx16-build/out/next-experiment /Users/Shared/gpu/phxboot-experiment || return 1
  sudo -n /usr/bin/touch /Users/Shared/gpu/phxboot-desktop-once && sudo -n /usr/sbin/chown root:wheel /Users/Shared/gpu/phxboot-desktop-once || return 1
  sudo -n /usr/sbin/nvram phxfb-boot=1 && sudo -n /usr/sbin/nvram IONVRAM-FORCESYNCNOW-PROPERTY=phxfb || return 1
  echo armed > "$C/phase"; echo "$(now) armed $name ($setting)"
}
finish() {
  echo "$(now) chain finished"
  sudo -n /bin/rm -f /Users/Shared/gpu/phxboot-experiment
  sudo -n /usr/bin/touch /Users/Shared/gpu/phxfb-alias-off && sudo -n /usr/sbin/chown root:wheel /Users/Shared/gpu/phxfb-alias-off
  echo finished > "$C/phase"
  cd /Users/batuhankaraca/nullarc
  exec /Users/batuhankaraca/.local/bin/claude --resume c31b4f6d-75a4-4aa9-8125-640b68571c11 --permission-mode auto --remote-control RX16 "Deney zinciri bitti. Sonuçları özetle: $C/results.txt, $C/chain.log ve her deneyin klasörü."
}
echo "$(now) login: index $i/$N phase $phase accelerated=$(sysctl -n debug.nvaccelfb 2>/dev/null) reset=$(sysctl -n debug.phx_last_reset 2>/dev/null)"
if [ "$phase" = running ]; then   # the previous boot was an experiment that never finished: it crashed
  e=$(entry "$i"); name=${e%%|*}; D="$C/$name"
  start=$(cat "$D/start_epoch" 2>/dev/null || echo 0); last=$(stat -f %m "$D/samples.log" 2>/dev/null || echo 0)
  sysctl -b debug.phx_flight_prev_raw > "$D/flight-prev.bin" 2>/dev/null
  sysctl -n debug.phx_last_reset > "$D/reset.txt" 2>/dev/null
  echo "$name | ${e#*|} | CRASHED after $(( (last - start) / 60 )) min $(( (last - start) % 60 )) s of workload | $(cat "$D/reset.txt")" >> "$C/results.txt"
  echo "$(now) $name crashed"
  i=$((i + 1)); echo $i > "$C/index"; echo idle > "$C/phase"; phase=idle
fi
if [ "$phase" = armed ] && [ "$(sysctl -n debug.nvaccelfb 2>/dev/null)" = 1 ]; then   # the experiment boot
  e=$(entry "$i"); name=${e%%|*}; D="$C/$name"; mkdir -p "$D"
  echo running > "$C/phase"; date +%s > "$D/start_epoch"
  agent   # a crash brings the next login back here
  grep -E "experiment:|scan-out" /var/log/phxboot.log | tail -2 > "$D/phxboot-applied.txt"
  echo "$(now) $name running: $(cat "$D/phxboot-applied.txt" | tr '\n' ' ') alias=$(sysctl -n debug.phxfb_alias)"
  (cd "$C" && nohup /usr/bin/python3 -m http.server 8765 --bind 127.0.0.1 > "$D/http.log" 2>&1 &)
  (nohup caffeinate -d -i -t 1500 > /dev/null 2>&1 &); caffeinate -u -t 1; sleep 1
  open -a Safari "http://localhost:8765/use2.html"; sleep 4; "$C/userdriver" fit Safari
  (nohup "$C/watch.sh" > "$D/samples.log" 2>&1 &)
  "$C/session.sh" "$(date -v+20M '+%H:%M')" > "$D/session.log" 2>&1
  "$C/userdriver" cleanup >> "$D/session.log" 2>&1; pkill -f "http.server 8765"; pkill -f "caffeinate -d -i -t"; pkill -f "$C/watch.sh"
  echo "$name | ${e#*|} | SURVIVED 20 min | copies $(sysctl -n debug.nvaccel_iop_ok)" >> "$C/results.txt"
  echo "$(now) $name survived"
  i=$((i + 1)); echo $i > "$C/index"; echo idle > "$C/phase"; phase=idle
elif [ "$phase" = armed ]; then   # armed but the desktop did not come up accelerated
  e=$(entry "$i"); echo "${e%%|*} | ${e#*|} | NOT RUN: boot not accelerated ($(sysctl -n debug.phx_last_reset 2>/dev/null))" >> "$C/results.txt"
  i=$((i + 1)); echo $i > "$C/index"; echo idle > "$C/phase"; phase=idle
fi
if [ "$i" -ge "$N" ]; then rm -f "$HOME/Library/LaunchAgents/com.rx16.chain.plist"; finish; fi
arm_next "$i" || { echo "$(now) arming failed"; finish; }
agent; sync
echo "$(now) rebooting into $(entry "$i" | cut -d'|' -f1)"
sudo -n /sbin/shutdown -r now
