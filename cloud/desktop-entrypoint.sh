#!/bin/sh
set -eu
cd "$HOME"
export XDG_SESSION_TYPE=x11
export XAUTHORITY="$HOME/.Xauthority"
umask 077
touch "$XAUTHORITY"
xauth -f "$XAUTHORITY" add "$DISPLAY" . "$(mcookie)"
pids=""
cleanup() {
  for pid in $pids; do kill "$pid" 2>/dev/null || true; done
  wait || true
}
trap cleanup EXIT
trap 'exit 0' INT TERM
Xvfb :99 -screen 0 1280x800x24 -nolisten tcp -auth "$XAUTHORITY" &
pids="$pids $!"
ready=0
for attempt in $(seq 1 40); do
  if xdpyinfo -display :99 >/dev/null 2>&1; then ready=1; break; fi
  sleep 0.25
done
if [ "$ready" -ne 1 ]; then echo 'Virtual display failed to start.' >&2; exit 1; fi
openbox &
pids="$pids $!"
mkdir -p "$HOME/profile" "$HOME/Documents"
firefox-esr --no-remote --profile "$HOME/profile" https://example.com &
pids="$pids $!"
x11vnc -display :99 -localhost -forever -shared -rfbport 5900 -nopw -quiet &
pids="$pids $!"
websockify --web=/usr/share/novnc 6080 localhost:5900 &
pids="$pids $!"
python -m zeno.worker --container &
worker_pid=$!
pids="$pids $worker_pid"
wait "$worker_pid"
