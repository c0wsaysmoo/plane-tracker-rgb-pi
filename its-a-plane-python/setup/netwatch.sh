#!/usr/bin/env bash
# netwatch — recover the network if the Pi's WiFi wedges (brcmfmac SDIO timeout),
# rebooting only as a last resort. Run every ~3 min from cron.
#
# Covers the "WiFi dies mid-run and never comes back" failure that the HARDWARE
# watchdog can't catch — the system isn't hung, it's just offline. Escalation:
#   strike 2 (~6 min offline)  -> restart NetworkManager, then reload brcmfmac
#   strike 4 (~12 min offline) -> reboot
set -u

STATE=/run/netwatch.fails

# wifi_setup.py is running its setup hotspot — being offline is expected, and
# restarting NetworkManager or rebooting would kill the setup page.
if [ -e /run/wifi-setup.active ]; then
    rm -f "$STATE"
    exit 0
fi

GATEWAY=$(ip route 2>/dev/null | awk '/^default/{print $3; exit}')

alive() {
    # Link is healthy if we can reach the gateway OR the internet (by IP, no DNS).
    { [ -n "$GATEWAY" ] && ping -c1 -W3 "$GATEWAY" >/dev/null 2>&1; } && return 0
    ping -c1 -W3 1.1.1.1 >/dev/null 2>&1
}

if alive; then
    rm -f "$STATE"
    exit 0
fi

fails=$(( $(cat "$STATE" 2>/dev/null || echo 0) + 1 ))
echo "$fails" > "$STATE"
logger -t netwatch "no connectivity (strike $fails)"

if [ "$fails" -eq 2 ]; then
    logger -t netwatch "restarting WiFi (NetworkManager + brcmfmac)"
    systemctl restart NetworkManager 2>/dev/null
    sleep 5
    if ! alive; then
        modprobe -r brcmfmac 2>/dev/null && sleep 2 && modprobe brcmfmac 2>/dev/null
    fi
elif [ "$fails" -ge 4 ]; then
    logger -t netwatch "still offline after $fails strikes — rebooting"
    rm -f "$STATE"
    /sbin/reboot
fi
