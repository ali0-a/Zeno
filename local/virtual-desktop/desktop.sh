#!/bin/sh
set -eu
export DISPLAY=:99
export XDG_SESSION_TYPE=x11
export XAUTHORITY="$HOME/.Xauthority"
export PATH="/opt/zeno/venv/bin:$PATH"
umask 077
touch "$XAUTHORITY"
xauth -f "$XAUTHORITY" add "$DISPLAY" . "$(mcookie)"
mkdir -p "$HOME/Documents" "$HOME/Downloads" "$HOME/.config/openbox" "$HOME/browser-profile"
cat > "$HOME/.config/openbox/menu.xml" <<'XML'
<?xml version="1.0" encoding="UTF-8"?>
<openbox_menu xmlns="http://openbox.org/3.4/menu">
  <menu id="root-menu" label="Zeno desktop">
    <item label="Chromium"><action name="Execute"><command>chromium --no-first-run --user-data-dir=/home/zeno-desktop/browser-profile</command></action></item>
    <item label="Text editor"><action name="Execute"><command>mousepad</command></action></item>
    <item label="File manager"><action name="Execute"><command>pcmanfm</command></action></item>
  </menu>
</openbox_menu>
XML
pids=""
cleanup() {
  for pid in $pids; do kill "$pid" 2>/dev/null || true; done
  wait || true
}
trap cleanup EXIT
trap 'exit 0' INT TERM
Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -auth "$XAUTHORITY" &
pids="$pids $!"
ready=0
for attempt in $(seq 1 40); do
  if xdpyinfo >/dev/null 2>&1; then ready=1; break; fi
  sleep 0.25
done
if [ "$ready" -ne 1 ]; then echo 'Virtual display failed to start.' >&2; exit 1; fi
openbox &
pids="$pids $!"
tint2 &
pids="$pids $!"
xsetroot -solid '#253348'
dbus-run-session -- chromium --no-first-run --disable-default-apps --user-data-dir="$HOME/browser-profile" about:blank &
pids="$pids $!"
/opt/zeno/venv/bin/python -m zeno.worker &
worker_pid=$!
pids="$pids $worker_pid"
wait "$worker_pid"
