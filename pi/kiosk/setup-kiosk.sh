#!/bin/bash
# LinBPQ node status kiosk for the GeeekPi DP-0059 (1280x400) HDMI touchscreen.
# Works on Raspberry Pi OS Bookworm or Trixie, desktop or Lite.
# Copy it to the Pi and run it as your normal user (not root):
#   scp setup-kiosk.sh pi@<pi-address>:  &&  ssh -t pi@<pi-address> 'bash setup-kiosk.sh && ~/kiosk/start.sh'
# Safe to run again: it keeps your ~/kiosk/kiosk.conf and only adds new settings to it.
set -e
DASH_DEFAULT="http://192.168.1.20:8090"

. /etc/os-release
echo "== Pi OS: $PRETTY_NAME"
if dpkg -s raspberrypi-ui-mods >/dev/null 2>&1 || dpkg -s rpd-labwc >/dev/null 2>&1 || [ -d /usr/share/rpd-wallpaper ]; then
  MODE=desktop
else
  MODE=lite
fi
echo "== this card has: $MODE"

echo "== packages (this does not upgrade or restart LinBPQ)"
sudo apt-get update -qq
sudo apt-get install -y labwc wlopm swayidle wlr-randr curl
command -v chromium >/dev/null || command -v chromium-browser >/dev/null || \
  sudo apt-get install -y chromium || sudo apt-get install -y chromium-browser
[ "$MODE" = lite ] && sudo apt-get install -y fonts-dejavu-core

if [ "$MODE" = desktop ]; then
  echo "== desktop: log in automatically, use the labwc desktop, turn off Pi OS's own blanking"
  sudo raspi-config nonint do_boot_behaviour B4
  if ! grep -qs 'labwc' /etc/lightdm/lightdm.conf && grep -q 'do_wayland' /usr/bin/raspi-config; then
    sudo raspi-config nonint do_wayland W3      # older Bookworm desktops run wayfire or X11: switch to labwc
  fi
  sudo raspi-config nonint do_blanking 1 || true
else
  echo "== lite: log in on the console automatically and start labwc on the HDMI screen only"
  sudo raspi-config nonint do_boot_behaviour B2
  [ -f "$HOME/.bash_profile" ] || echo '[ -f "$HOME/.profile" ] && . "$HOME/.profile"' > "$HOME/.bash_profile"
  grep -q 'exec labwc' "$HOME/.bash_profile" || \
    echo '[ -z "$WAYLAND_DISPLAY" ] && [ "$(tty)" = /dev/tty1 ] && exec labwc' >> "$HOME/.bash_profile"
  mkdir -p "$HOME/.config/labwc"
  echo "$HOME/kiosk/start.sh &" > "$HOME/.config/labwc/autostart"
fi

mkdir -p "$HOME/kiosk" "$HOME/.config/autostart"

[ -f "$HOME/kiosk/kiosk.conf" ] || cat > "$HOME/kiosk/kiosk.conf" <<EOF
# Node status kiosk settings. Edit, then: ~/kiosk/start.sh   (or reboot)
DASH="$DASH_DEFAULT"     # the dashboard
IDLE_MIN=5               # blank the screen after this many minutes with no touch
WAKE_MIN=10              # how long the screen stays on after an automatic wake
WAKE_ON="bad"            # keep the screen on while the board is: "bad" (red) or "bad warn" (red or amber)
WAKE_ON_SSH=1            # wake when someone logs in to the Pi over SSH
WAKE_ON_USER=1           # wake when a user connects to the node/BBS
ROTATE=""                # only if the picture is on its side: 90, 180 or 270 (blank = leave alone)
EOF
grep -q '^ROTATE=' "$HOME/kiosk/kiosk.conf" || echo 'ROTATE=""                # only if the picture is on its side: 90, 180 or 270' >> "$HOME/kiosk/kiosk.conf"
# Always-on schedule (added 19 Dec): the screen stays on, dims between sunset and sunrise, shifts a few pixels
if ! grep -q '^DIM_MODE=' "$HOME/kiosk/kiosk.conf"; then
  sed -i 's/^IDLE_MIN=.*/IDLE_MIN=0               # minutes without touch before the screen blanks (0 = never, stays on)/' "$HOME/kiosk/kiosk.conf"
  cat >> "$HOME/kiosk/kiosk.conf" <<'EOF'
# --- day/night brightness. The screen is always on, and bright again when touched or when the board is amber/red
DIM_MODE="sun"           # sun = dim from sunset to sunrise; times = use DIM_FROM/DIM_TO; off = never dim
LAT="51.50"              # for sunrise/sunset: your latitude
LON="-0.12"
SUN_OFFSET_MIN=0         # dim this many minutes after sunset (and until this many before sunrise)
DIM_FROM="22:00"         # used when DIM_MODE="times"
DIM_TO="07:00"
DIM_LEVEL=25             # night brightness in percent (a dark layer over the page; the backlight itself stays on)
TOUCH_MIN=5              # minutes bright after a touch at night
SHIFT_MIN=3              # move the picture a few pixels every this many minutes against image retention (0 = off)
EOF
fi

cat > "$HOME/kiosk/kiosk-browser.sh" <<'EOF'
#!/bin/bash
# Full-screen Chromium showing the dashboard's /kiosk page; restarts it if it ever closes.
. "$HOME/kiosk/kiosk.conf"
B=$(command -v chromium || command -v chromium-browser)
case "$DIM_MODE" in
  sun)   Q="sun=$LAT,$LON&sun_offset=${SUN_OFFSET_MIN:-0}&dim=${DIM_LEVEL:-25}" ;;
  times) Q="dim_from=$DIM_FROM&dim_to=$DIM_TO&dim=${DIM_LEVEL:-25}" ;;
  *)     Q="dim=100" ;;
esac
URL="$DASH/kiosk?$Q&touch=${TOUCH_MIN:-5}&shift=${SHIFT_MIN:-0}"
sleep 20                                   # let the desktop, network and SSH settle first
until curl -fsm 5 "$DASH/healthz" >/dev/null 2>&1; do sleep 10; done
while true; do
  grep -qsx connected /sys/class/drm/card*-HDMI-A-*/status || { sleep 30; continue; }   # screen unplugged
  "$B" --kiosk --noerrdialogs --disable-infobars --disable-session-crashed-bubble --no-first-run \
       --password-store=basic --ozone-platform=wayland --disable-pinch --overscroll-history-navigation=0 \
       --check-for-update-interval=31536000 --disable-features=TranslateUI \
       --user-data-dir="$HOME/.config/kiosk-chromium" "$URL"
  sleep 5
done
EOF

cat > "$HOME/kiosk/kiosk-screen.sh" <<'EOF'
#!/bin/bash
# Blanks the panel after IDLE_MIN minutes without touch, and wakes it on touch, on an SSH login,
# when a user connects to the node, when the board changes state, and keeps it on while it is red.
. "$HOME/kiosk/kiosk.conf"
RUN="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
IDLE="$RUN/kiosk-idle"; WAKE="$RUN/kiosk-wake"
rm -f "$IDLE"
[ "${IDLE_MIN:-0}" -gt 0 ] && swayidle -w timeout $((IDLE_MIN * 60)) "touch '$IDLE'" resume "rm -f '$IDLE'; wlopm --on '*'" &
on=1; until=0; level=""; users=0; sshn=0; fails=0; n=0
log() { echo "$(date '+%F %T') $*" >> "$RUN/kiosk.log"; }
wake() { [ "$(date +%s)" -lt "$until" ] || log "wake: $1"; until=$(( $(date +%s) + WAKE_MIN * 60 )); }
while sleep 2; do
  now=$(date +%s)
  if [ $((n % 15)) -eq 0 ]; then           # every 30 s
    j=$(curl -fsm 5 "$DASH/kiosk.json" 2>/dev/null)
    if [ -n "$j" ]; then
      fails=0
      new=$(printf '%s' "$j" | grep -o '"level": "[a-z]*"' | cut -d'"' -f4)
      u=$(printf '%s' "$j" | grep -o '"users_now": [0-9]*' | grep -o '[0-9]*$')
    else
      fails=$((fails + 1)); new="$level"; [ "$fails" -ge 3 ] && new="bad"
      u="$users"
    fi
    [ -n "$level" ] && [ "$new" != "$level" ] && wake "board went $new"
    level="$new"
    for w in $WAKE_ON; do [ "$level" = "$w" ] && until=$((now + 60)); done
    [ "$WAKE_ON_USER" = 1 ] && [ "${u:-0}" -gt "$users" ] && wake "user connected"
    users="${u:-0}"
  fi
  if [ "$WAKE_ON_SSH" = 1 ]; then
    s=$(ss -tnH state established '( sport = :22 )' 2>/dev/null | wc -l)
    [ "$s" -gt "$sshn" ] && wake "ssh login"
    sshn="$s"
  fi
  [ -e "$WAKE" ] && { rm -f "$WAKE"; wake "kiosk-wake"; }
  if [ ! -e "$IDLE" ] || [ "$now" -lt "$until" ]; then want=1; else want=0; fi
  if [ "$want" != "$on" ]; then
    if [ "$want" = 1 ]; then wlopm --on '*'; else wlopm --off '*'; log "screen off"; fi
    on="$want"
  fi
  n=$((n + 1))
done
EOF

cat > "$HOME/kiosk/start.sh" <<'EOF'
#!/bin/bash
# (Re)start the kiosk: screen manager + browser. Runs at desktop login, or by hand over SSH.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
"$HOME/kiosk/stop.sh" >/dev/null 2>&1
. "$HOME/kiosk/kiosk.conf"
# Only run when a real screen is plugged in (a Pi with no panel gets a dummy "headless" output instead)
if ! grep -qsx connected /sys/class/drm/card*-HDMI-A-*/status; then
  echo "$(date '+%F %T') no HDMI screen connected: kiosk not started" >> "$XDG_RUNTIME_DIR/kiosk.log"
  echo "no HDMI screen connected: kiosk not started"; exit 0
fi
[ -n "$ROTATE" ] && wlr-randr --output "$(wlr-randr | awk '/^HDMI/{print $1; exit}')" --transform "$ROTATE"
setsid "$HOME/kiosk/kiosk-screen.sh" >/dev/null 2>&1 < /dev/null &
setsid "$HOME/kiosk/kiosk-browser.sh" >/dev/null 2>&1 < /dev/null &
echo "kiosk started"
EOF

cat > "$HOME/kiosk/stop.sh" <<'EOF'
#!/bin/bash
# Stop the kiosk (to use the desktop). Start again with ~/kiosk/start.sh
pkill -f kiosk-browser.sh; pkill -f kiosk-screen.sh; pkill -x swayidle; pkill -f kiosk-chromium
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
wlopm --on '*' 2>/dev/null
echo "kiosk stopped"
EOF

cat > "$HOME/kiosk/wake.sh" <<'EOF'
#!/bin/bash
# Wake the screen for WAKE_MIN minutes, e.g. from cron or another script.
touch "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/kiosk-wake"
EOF

chmod +x "$HOME"/kiosk/*.sh
[ "$MODE" = desktop ] && cat > "$HOME/.config/autostart/node-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Node status kiosk
Exec=$HOME/kiosk/start.sh
X-GNOME-Autostart-enabled=true
EOF

grep -qsx connected /sys/class/drm/card*-HDMI-A-*/status || \
  echo "== NOTE: no HDMI screen is plugged in, so the kiosk will stay off until one is (safe on a headless Pi)"
echo "== screen as the Pi sees it:"
XDG_RUNTIME_DIR="/run/user/$(id -u)" WAYLAND_DISPLAY=wayland-0 wlr-randr 2>/dev/null | grep -E '^[A-Z]|current|Transform' || echo "(desktop not running yet)"
echo "== done. Settings: ~/kiosk/kiosk.conf   Start now: ~/kiosk/start.sh   Stop: ~/kiosk/stop.sh"
