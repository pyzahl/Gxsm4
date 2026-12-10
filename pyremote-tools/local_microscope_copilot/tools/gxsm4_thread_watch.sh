#!/bin/bash
# Read-only resource logger for the live gxsm4 (thread / GL-context leak hunt, 2026-12-09).
# Every INTERVAL s: threads, thread-name histogram (GL driver threads), VmSize, VmRSS, memory maps, open fds,
# system MemAvailable / swap, GPU VRAM / GTT (amdgpu sysfs) and the models Ollama has loaded. Reads /proc only -- no gxsm4 calls. When the thread count jumps, the last lines of the
# gxsm session event log are written next to it, to find the action that adds threads.
# Lines with CRITICAL: threads > THR_CRIT, VmSize > VM_CRIT_GB, or MemAvailable < AVAIL_CRIT_GB (notify-send too).
# Usage: gxsm4_thread_watch.sh [logfile] [interval_s] [duration_h]
LOG=${1:-$HOME/VS/Gxsm4/pyremote-tools/local_microscope_copilot/logs/gxsm4_thread_watch.log}
INTERVAL=${2:-60}
DUR_H=${3:-24}
THR_CRIT=${THR_CRIT:-400}
VM_CRIT_GB=${VM_CRIT_GB:-40}
AVAIL_CRIT_GB=${AVAIL_CRIT_GB:-4}
EVLOG=$(ls -t /mnt/3cc2e62a-a3ab-488b-9244-b7be56aa4d53/BNLBox2T/*/*/gxsm-session-events.log 2>/dev/null | head -1)
END=$(( $(date +%s) + DUR_H * 3600 ))
mkdir -p "$(dirname "$LOG")"
echo "# $(date '+%F %T') start: interval ${INTERVAL}s, ${DUR_H}h, crit threads>${THR_CRIT} VmSize>${VM_CRIT_GB}GB avail<${AVAIL_CRIT_GB}GB, events: $EVLOG" >> "$LOG"
prev_pid=""; prev_thr=0; last_notify=0
while [ "$(date +%s)" -lt "$END" ]; do
  P=$(pgrep -x gxsm4 | head -1)
  now=$(date '+%F %T')
  avail=$(awk '/^MemAvailable/{printf "%.1f", $2/1048576}' /proc/meminfo)
  D=$(ls -d /sys/class/drm/card*/device 2>/dev/null | while read d; do [ -r $d/mem_info_vram_used ] && echo $d; done | head -1)
  vram=$([ -n "$D" ] && echo "vram $(( $(cat $D/mem_info_vram_used)/1048576 ))/$(( $(cat $D/mem_info_vram_total)/1048576 ))M gtt $(( $(cat $D/mem_info_gtt_used)/1048576 ))M")
  ollama=$(curl -s -m 2 http://127.0.0.1:11434/api/ps 2>/dev/null | grep -o '"name":"[^"]*"' | cut -d'"' -f4 | tr '\n' ',')
  swapused=$(awk '/^SwapTotal/{t=$2} /^SwapFree/{f=$2} END{printf "%.1f", (t-f)/1048576}' /proc/meminfo)
  if [ -z "$P" ] || [ ! -r "/proc/$P/status" ]; then
    echo "$now no gxsm4 running | avail ${avail}G swap ${swapused}G | $vram ollama[${ollama}]" >> "$LOG"
    prev_pid=""; sleep "$INTERVAL"; continue
  fi
  [ "$P" != "$prev_pid" ] && echo "# $now gxsm4 pid $P (new instance)" >> "$LOG" && prev_thr=0
  thr=$(awk '/^Threads/{print $2}' /proc/$P/status)
  vm=$(awk '/^VmSize/{printf "%.2f", $2/1048576}' /proc/$P/status)
  rss=$(awk '/^VmRSS/{printf "%.2f", $2/1048576}' /proc/$P/status)
  maps=$(wc -l < /proc/$P/maps 2>/dev/null)
  fds=$(ls /proc/$P/fd 2>/dev/null | wc -l)
  hist=$(cat /proc/$P/task/*/comm 2>/dev/null | sed 's/[0-9]*$//' | sort | uniq -c | sort -rn | head -6 |
         awk '{printf "%s=%s ", $2, $1}')
  crit=""
  [ "$thr" -gt "$THR_CRIT" ] && crit="$crit threads>$THR_CRIT"
  awk -v v="$vm" -v c="$VM_CRIT_GB" 'BEGIN{exit !(v>c)}' && crit="$crit VmSize>${VM_CRIT_GB}G"
  awk -v v="$avail" -v c="$AVAIL_CRIT_GB" 'BEGIN{exit !(v<c)}' && crit="$crit MemAvailable<${AVAIL_CRIT_GB}G"
  echo "$now thr $thr vm ${vm}G rss ${rss}G maps $maps fds $fds | avail ${avail}G swap ${swapused}G | $vram ollama[${ollama}] | $hist${crit:+| CRITICAL:$crit}" >> "$LOG"
  if [ -n "$prev_pid" ] && [ "$P" = "$prev_pid" ] && [ $((thr - prev_thr)) -ge 3 ] && [ -n "$EVLOG" ]; then
    echo "  + $((thr - prev_thr)) threads since the last sample; recent gxsm events:" >> "$LOG"
    grep -a -v 'Vm-Status\|ProbeVector' "$EVLOG" | tail -6 | cut -c1-160 | sed 's/^/    /' >> "$LOG"
  fi
  if [ -n "$crit" ] && [ $(( $(date +%s) - last_notify )) -gt 1800 ]; then
    notify-send -u critical "gxsm4 resource watch" "CRITICAL:$crit (threads $thr, VmSize ${vm}G) -- plan a gxsm4 restart" 2>/dev/null
    last_notify=$(date +%s)
  fi
  prev_pid=$P; prev_thr=$thr
  sleep "$INTERVAL"
done
echo "# $(date '+%F %T') end" >> "$LOG"
