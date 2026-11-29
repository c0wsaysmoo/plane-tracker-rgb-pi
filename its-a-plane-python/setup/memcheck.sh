#!/usr/bin/env bash
# memcheck.sh — quick leak/health audit for an its-a-plane clock. Run on the Pi
# (with sudo, so the OOM-history check can read kernel logs):  sudo bash memcheck.sh
CODE="$HOME/its-a-plane-python/utilities/overhead.py"
[ -f "$CODE" ] || CODE="/home/${SUDO_USER:-$USER}/its-a-plane-python/utilities/overhead.py"
[ -f "$CODE" ] || CODE="$(find / -path '*utilities/overhead.py' 2>/dev/null | head -1)"

echo "host:            $(hostname)"
echo "uptime:          $(uptime -p 2>/dev/null || uptime)"

# its-a-plane process: current RSS and how long it's been running.
# Match by command line (the binary may be python3, python3.11, etc.).
pid=$(pgrep -f 'its-a-plane\.py' | head -1)
if [ -n "$pid" ]; then
    rss=$(awk '/^VmRSS:/{print $2}' "/proc/$pid/status" 2>/dev/null)
    etimes=$(ps -o etimes= -p "$pid" 2>/dev/null | tr -d ' ')
    printf "its-a-plane:     %d MB RSS, up %dh (PID %s)\n" "$(( ${rss:-0} / 1024 ))" "$(( ${etimes:-0} / 3600 ))" "$pid"
    [ "${rss:-0}" -gt 140000 ] && echo "                 ^^ WARNING: RSS >140MB — near the OOM wall on 512MB"
else
    echo "its-a-plane:     NOT RUNNING (crashed/stopped?)"
fi

# definitive: has the OOM killer ever taken it out on this box?
oom=$(journalctl --no-pager 2>/dev/null | grep -cE "Out of memory: Killed process.*its-a-plane")
echo "past OOM kills:   $oom$([ "$oom" -gt 0 ] && echo '   <-- HAS leaked before')"

# is the aircraft-cache fix deployed?
if [ -f "$CODE" ] && grep -q _AIRCRAFT_CACHE_MAX "$CODE"; then
    echo "cache-leak fix:  PRESENT"
else
    echo "cache-leak fix:  MISSING  <-- deploy patched overhead.py"
fi

# hardening status
echo "swap devices:    $(swapon --show=NAME --noheadings 2>/dev/null | tr '\n' ' ' | sed 's/ $//;s/^$/none/')"
echo "watchdog armed:  $(systemctl show -p RuntimeWatchdogUSec --value 2>/dev/null)"
