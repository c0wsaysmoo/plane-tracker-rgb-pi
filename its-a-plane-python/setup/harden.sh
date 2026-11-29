#!/usr/bin/env bash
# harden.sh — stability hardening for its-a-plane trackers
# Target: Raspberry Pi 3 A+ (512MB) on Raspberry Pi OS (bullseye).
# Fixes the memory-pressure -> SD-swap-thrash -> hard-hang failure mode.
# Idempotent: safe to run more than once. Run with: sudo bash harden.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo:  sudo bash $0" >&2
  exit 1
fi

echo "==> 1/4  zram swap (compressed RAM swap; replaces the SD-card swapfile)"
# Unit checks use $(...) rather than `systemctl ... | grep -q`: with pipefail, grep -q
# exiting early kills systemctl (SIGPIPE) and the check wrongly comes out false.
if [[ -n "$(systemctl list-unit-files 'systemd-zram-setup@*' --no-legend 2>/dev/null)" ]]; then
  # Debian Trixie (and newer) set up zram swap natively via systemd-zram-generator.
  # zram-tools collides on /dev/zram0 ("Device or resource busy") — don't use it here;
  # just use the native zram and get the stray zram-tools service out of the way.
  echo "    native systemd-zram-generator present (Trixie) — using it"
  systemctl disable --now zramswap.service 2>/dev/null || true
  systemctl mask zramswap.service 2>/dev/null || true          # so it can't fail on re-runs
  systemctl enable --now systemd-zram-setup@zram0.service 2>/dev/null || true
else
  # Bullseye/Bookworm: set up zram-tools. Try zstd, fall back to lz4 on old kernels.
  apt-get install -y zram-tools bc >/dev/null
  _write_zramcfg() {
    cat >/etc/default/zramswap <<CFG
ALGO=$1
PERCENT=75
PRIORITY=100
CFG
  }
  if systemctl is-active --quiet zramswap && grep -q '^/dev/zram' /proc/swaps; then
    # Already set up by an earlier run. Don't restart it: a restart has to swap
    # everything in zram back into RAM first, which fails (or hangs) when it's full.
    echo "    zramswap already running ($(zramctl --noheadings -o ALGORITHM,DISKSIZE /dev/zram0 2>/dev/null | xargs)) — leaving it as is"
  else
    _write_zramcfg zstd
    if ! systemctl restart zramswap 2>/dev/null; then   # bring zram up FIRST so it can absorb drained pages
      echo "    (zstd didn't start — trying lz4)"
      _write_zramcfg lz4
      if ! systemctl restart zramswap; then
        ZRAM_OK=0
        echo "    !! zramswap failed to start — keeping the SD swapfile. Details: journalctl -u zramswap -b"
      fi
    fi
  fi
fi
ZRAM_OK=${ZRAM_OK:-1}
if [[ $ZRAM_OK -eq 1 ]]; then
  # Remove the SD-card swapfile — its thrash is what caused the hangs.
  if [[ -n "$(systemctl list-unit-files 'dphys-swapfile*' --no-legend 2>/dev/null)" ]]; then
    dphys-swapfile swapoff 2>/dev/null || true
    systemctl disable --now dphys-swapfile 2>/dev/null || true
  fi
  # Belt-and-suspenders: swap off any remaining file-backed swap (e.g. /var/swap),
  # now that zram is up to catch the drained pages.
  awk 'NR>1 && $2=="file"{print $1}' /proc/swaps 2>/dev/null | while read -r f; do
    swapoff "$f" 2>/dev/null || true
  done
else
  echo "    skipping SD swapfile removal (no zram to replace it); continuing with the other steps"
fi

echo "==> 2/4  kernel VM tuning for zram (prefer fast RAM swap, page in singly)"
cat >/etc/sysctl.d/99-zram.conf <<'CFG'
# zram is fast, so lean on it; page-cluster=0 = swap single pages (best for zram)
vm.swappiness=100
vm.page-cluster=0
vm.vfs_cache_pressure=200
CFG
sysctl --system >/dev/null || echo "    (some sysctl settings didn't apply — continuing)"

echo "==> 3/4  hardware watchdog (auto-reboot on a hard hang, ~15s)"
# bcm2835_wdt exposes /dev/watchdog; systemd arms it and reboots if the box wedges.
modprobe bcm2835_wdt 2>/dev/null || true
grep -q '^bcm2835_wdt$' /etc/modules 2>/dev/null || echo 'bcm2835_wdt' >>/etc/modules
mkdir -p /etc/systemd/system.conf.d
cat >/etc/systemd/system.conf.d/watchdog.conf <<'CFG'
[Manager]
RuntimeWatchdogSec=15
CFG
systemctl daemon-reexec

echo "==> 4/4  persistent journal (so the NEXT crash is on disk, not lost on power-cycle)"
mkdir -p /var/log/journal
# The directory alone isn't enough when a distro drop-in sets Storage=volatile
# (newer Raspberry Pi OS does). A 99- drop-in sorts last, so this wins.
mkdir -p /etc/systemd/journald.conf.d
cat >/etc/systemd/journald.conf.d/99-persistent.conf <<'CFG'
[Journal]
Storage=persistent
SystemMaxUse=50M
CFG
systemctl restart systemd-journald
journalctl --flush 2>/dev/null || true

# The code-level aircraft-cache fix makes the old nightly-restart crutch unnecessary.
# Remove it if an earlier version of this script installed it.
rm -f /etc/cron.d/its-a-plane-restart

echo
echo "== Done. Quick verification: =="
zramctl || true
echo "--- swaps (should be ONLY /dev/zram0) ---"; swapon --show || true
echo "--- watchdog (want a non-zero value) ---"
systemctl show -p RuntimeWatchdogUSec || true
echo
if [[ $ZRAM_OK -ne 1 ]]; then
  echo "!! zram swap is NOT set up (SD swapfile kept). Watchdog and journal steps were applied."
  echo "Reboot recommended so the watchdog comes up clean:  sudo reboot"
  exit 2
fi
echo "Reboot recommended so the watchdog + zram come up clean:  sudo reboot"
