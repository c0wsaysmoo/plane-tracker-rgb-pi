#!/usr/bin/env bash
# install.sh — one-command installer for the plane tracker.
# For Raspberry Pi OS Lite (Bookworm or Trixie) on a Pi 3 / Pi 4 with the
# Adafruit RGB Matrix Bonnet.
#
# Run it as your normal user (NOT with sudo) after cloning the repo:
#   bash ~/plane-tracker-rgb-pi/its-a-plane-python/setup/install.sh
#
# Safe to run again: every step checks whether it's already done. If the Pi
# reboots part-way (the Adafruit bonnet script may ask to), SSH back in and run
#   bash ~/its-a-plane-python/setup/install.sh
# (or the original command if the files haven't been moved yet).
set -euo pipefail

REPO="$HOME/plane-tracker-rgb-pi"
APP="$HOME/its-a-plane-python"
MATRIX="$HOME/rpi-rgb-led-matrix"
BUILD_SWAP=/var/swap-build
SOLDERED=0

say()  { printf '\n\033[1;33m==> %s\033[0m\n' "$*"; }
ok()   { printf '    %s\n' "$*"; }
warn() { printf '\033[1;31m!!  %s\033[0m\n' "$*"; }
die()  { warn "$*"; exit 1; }

# ask "Question?" Y|N  -> returns 0 for yes. Reads the keyboard even if piped.
ask() {
  local q=$1 def=${2:-Y} hint="[Y/n]" ans=""
  [[ $def == N ]] && hint="[y/N]"
  read -r -p "$q $hint " ans </dev/tty || true
  ans=${ans:-$def}
  [[ $ans =~ ^[Yy] ]]
}

step_packages() {
  say "1/11  System packages"
  sudo apt-get update
  sudo apt-get install -y git wget python3-dev python3-pip python3-venv python3-pillow \
    cython3 python3-setuptools build-essential
}

step_swap() {
  say "2/11  Temporary swap for the build (small-RAM Pis only)"
  local mem_kb disk_kb
  mem_kb=$(awk '/^MemTotal/{print $2}' /proc/meminfo)
  # zram is compressed RAM, not extra memory — only file/partition swap counts.
  # Compiling the matrix library on a 512 MB Pi runs out of memory without it.
  disk_kb=$(awk 'NR>1 && $1 !~ /zram/ {s+=$3} END{print s+0}' /proc/swaps)
  if (( mem_kb >= 1500000 )); then
    ok "$(( mem_kb / 1024 )) MB RAM — no extra swap needed"
  elif [[ -x $MATRIX/examples-api-use/demo ]] && python3 -c "import rgbmatrix" 2>/dev/null; then
    ok "builds already done — not needed"
  elif (( disk_kb >= 900000 )); then
    ok "$(( disk_kb / 1024 )) MB swap already on"
  else
    if [[ ! -f $BUILD_SWAP ]]; then
      sudo fallocate -l 1G "$BUILD_SWAP" 2>/dev/null         || sudo dd if=/dev/zero of="$BUILD_SWAP" bs=1M count=1024 status=none
      sudo chmod 600 "$BUILD_SWAP"
      sudo mkswap "$BUILD_SWAP" >/dev/null
    fi
    grep -q "^$BUILD_SWAP " /proc/swaps || sudo swapon "$BUILD_SWAP"
    ok "1 GB temporary swap on (removed again at step 10)"
  fi
}

step_matrix_lib() {
  say "4/11  RGB matrix demo programs (for the panel test)"
  [[ -d $MATRIX ]] || git clone https://github.com/hzeller/rpi-rgb-led-matrix.git "$MATRIX"
  # The bonnet script runs as root and leaves this folder owned by root
  if [[ $(stat -c %U "$MATRIX") != "$USER" ]] || find "$MATRIX" ! -user "$USER" -print -quit | grep -q .; then
    sudo chown -R "$USER:$(id -gn)" "$MATRIX"
  fi
  if [[ -x $MATRIX/examples-api-use/demo ]]; then
    ok "already built"
    return
  fi
  make -C "$MATRIX/examples-api-use"
}

find_venv_module() {
  ls -d "$HOME"/env/lib/python3*/site-packages/rgbmatrix 2>/dev/null | head -n 1 || true
}

step_bonnet() {
  say "3/11  Adafruit RGB Matrix Bonnet"
  if python3 -c "import rgbmatrix" 2>/dev/null; then
    ok "rgbmatrix module already installed"
    return
  fi
  local mod
  mod=$(find_venv_module)
  if [[ -z $mod ]]; then
    echo
    echo "    The Adafruit setup script will now ask you a few questions:"
    echo "      - Interface board type:  Bonnet (option 1)"
    echo "      - Quality if you soldered the GPIO 4-18 bridge, Convenience if not"
    echo "      - Dedicated core: 2"
    echo "    If it reboots the Pi, SSH back in and run this script again."
    ask "Ready?" Y || exit 0
    sudo pip3 install adafruit-python-shell --break-system-packages
    wget -O "$HOME/rgb-matrix.py" \
      https://github.com/adafruit/Raspberry-Pi-Installer-Scripts/raw/main/rgb-matrix.py
    python3 -m venv --system-site-packages "$HOME/env"
    (
      cd "$HOME"
      # shellcheck disable=SC1091
      source "$HOME/env/bin/activate"
      sudo -E env PATH="$PATH" python3 rgb-matrix.py </dev/tty
    )
    mod=$(find_venv_module)
    [[ -n $mod ]] || die "The Adafruit script didn't install rgbmatrix into ~/env — check its output above."
  fi
  sudo cp -r "$mod" /usr/lib/python3/dist-packages/
  python3 -c "import rgbmatrix" 2>/dev/null || die "rgbmatrix still won't import — don't continue until this works."
  ok "rgbmatrix ok"
}

step_panel_test() {
  say "5/11  Panel test"
  if ask "Did you solder the PWM bridge between GPIO 4 and 18?" N; then SOLDERED=1; fi
  ask "Run the panel test now (15 seconds)?" Y || return 0
  local mapping=adafruit-hat
  (( SOLDERED )) && mapping=adafruit-hat-pwm
  echo "    Look for a yellow smiley with HELLO in green and WORLD in red."
  ( cd "$MATRIX/examples-api-use" && sudo timeout 15 ./demo -D 1 runtext.ppm \
      --led-rows=32 --led-cols=64 --led-limit-refresh=60 --led-slowdown-gpio=2 \
      --led-gpio-mapping="$mapping" ) || true
  if ! ask "Did the whole panel show the test? (red/blue swapped is fine — fix it on the config page later)" Y; then
    echo "    Partial or garbled picture: power off, reseat the bonnet on the Pi, and run this script again."
    ask "Continue anyway?" N || exit 1
  fi
}

step_files() {
  say "6/11  Tracker files"
  if [[ -d $REPO ]]; then
    mkdir -p "$HOME/logos"
    # GitHub limits folders to 1,000 files, so the logos come split in two
    local d
    for d in logo logo2; do
      if [[ -d $REPO/$d ]]; then
        find "$REPO/$d" -mindepth 1 -maxdepth 1 -exec mv -n -t "$HOME/logos/" {} +
        rmdir "$REPO/$d" 2>/dev/null || warn "$REPO/$d not empty — some logos already existed in ~/logos"
      fi
    done
    [[ -d $APP && -d $REPO/its-a-plane-python ]] && \
      warn "$APP already exists — leaving it alone (this script installs, it doesn't upgrade)"
    local item
    for item in "$REPO"/*; do
      [[ -e $item ]] || continue
      [[ -e $HOME/$(basename "$item") ]] || mv "$item" "$HOME/"
    done
  fi
  [[ -f $APP/its-a-plane.py ]] || die "Can't find $APP/its-a-plane.py — clone the repo to $REPO first."
  chmod +x "$APP/its-a-plane.py"
  ok "files are in $HOME (logos in ~/logos)"
}

step_python() {
  say "7/11  Python packages"
  python3 -m pip install pytz requests beautifulsoup4 folium selenium pillow flask ephem \
    --break-system-packages
  local py
  py=$(readlink -f "$(command -v python3)")
  sudo setcap 'cap_sys_nice=eip' "$py"
  ok "real-time priority allowed for $py"
}

step_service() {
  say "8/11  System service + web UI permissions"
  sudo tee /etc/systemd/system/its-a-plane.service >/dev/null <<EOF
[Unit]
Description=Plane Tracker
After=network.target

[Service]
User=$USER
WorkingDirectory=$HOME
ExecStart=$APP/its-a-plane.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable its-a-plane

  # Lets the web page's Restart App button and WiFi settings run without a password
  local rule="/etc/sudoers.d/its-a-plane"
  echo "$USER ALL=(ALL) NOPASSWD: /bin/systemctl restart its-a-plane, /usr/bin/systemctl restart its-a-plane, /usr/bin/nmcli" \
    | sudo tee "$rule" >/dev/null
  sudo chmod 440 "$rule"
  if ! sudo visudo -c -f "$rule" >/dev/null; then
    sudo rm -f "$rule"
    die "sudoers rule failed to validate and was removed"
  fi
  ok "service installed and enabled"
}

step_wifi_setup() {
  say "9/11  WiFi setup hotspot"
  if ! command -v nmcli >/dev/null; then
    warn "NetworkManager not found — skipping (needs Bookworm or newer)"
    return
  fi
  echo "    If the Pi ever can't join its WiFi (new router, moved house), it opens an"
  echo "    open network called PlaneTracker-Setup with a page to pick a new one."
  sudo bash "$APP/setup/install_wifi_setup.sh"
}

step_stability() {
  say "10/11  Stability hardening"
  echo "    Compressed RAM swap instead of SD-card swap, a hardware watchdog that"
  echo "    reboots a frozen Pi, and logs that survive a reboot."
  sudo bash "$APP/setup/harden.sh" || warn "harden.sh reported a problem — see above (the tracker still works)"
  if [[ -f $BUILD_SWAP ]]; then
    sudo swapoff "$BUILD_SWAP" 2>/dev/null || true
    sudo rm -f "$BUILD_SWAP"
    ok "temporary build swap removed"
  fi

  if ask "Also install the network watchdog (restarts WiFi if it drops, reboots after ~12 min offline)?" Y; then
    printf '*/3 * * * * root /bin/bash %s/setup/netwatch.sh\n' "$APP" \
      | sudo tee /etc/cron.d/its-a-plane-netwatch >/dev/null
    sudo chmod 644 /etc/cron.d/its-a-plane-netwatch
    ok "network watchdog runs every 3 minutes"
  fi
}

step_start() {
  say "11/11  Starting the tracker"
  sudo systemctl restart its-a-plane
  sleep 3
  systemctl is-active --quiet its-a-plane && ok "its-a-plane is running" \
    || warn "its-a-plane didn't start — check: sudo journalctl -u its-a-plane -n 50"
}

main() {
  [[ $EUID -ne 0 ]] || die "Run this as your normal user, not with sudo: bash $0"

  # A dropped SSH connection kills whatever it was running, and the build
  # takes a while. Inside tmux the install keeps going; running this same
  # command again reattaches to it.
  if [[ -z ${TMUX:-} && -z ${STY:-} ]]; then
    if ask "Run the install inside tmux so a dropped SSH connection can't stop it? (recommended)" Y; then
      command -v tmux >/dev/null || { sudo apt-get update && sudo apt-get install -y tmux; }
      local self
      self=$(readlink -f "$0")
      exec tmux new-session -A -s planeinstall         "bash '$self'; echo; read -r -p 'Press Enter to close this window ' _"
    fi
  fi
  sudo -v || die "This script needs sudo rights"

  step_packages
  step_swap
  step_bonnet
  step_matrix_lib
  step_panel_test
  step_files
  step_python
  step_service
  step_wifi_setup
  step_stability
  step_start

  local host
  host=$(hostname)
  say "All done"
  echo "    Open  http://$host.local:8080  on any device on your network,"
  echo "    click Configuration, fill it in, save, and reboot."
  (( SOLDERED )) && echo "    You soldered the PWM bridge: tick \"HAT PWM Enabled\" on the config page."
  echo
  if ask "Reboot now so the watchdog and swap changes take effect?" Y; then
    sudo reboot
  fi
}

main "$@"
