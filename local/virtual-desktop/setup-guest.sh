#!/bin/sh
# Run as root inside the dedicated Linux VM, never on the host.
set -eu
archive=$1
desktop_script=$2
token_file=$3
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates python3 python3-venv python3-tk xvfb openbox chromium mousepad pcmanfm tint2 x11-utils x11-xserver-utils xauth scrot fonts-liberation dbus-x11 xdotool
if ! id zeno-desktop >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /home/zeno-desktop --shell /usr/sbin/nologin zeno-desktop
fi
install -d -m 0755 /opt/zeno
install -d -m 0750 -o root -g zeno-desktop /etc/zeno
install -m 0640 -o root -g zeno-desktop "$token_file" /etc/zeno/desktop-token
tar -xzf "$archive" -C /opt/zeno
install -m 0755 "$desktop_script" /opt/zeno/desktop.sh
python3 -m venv /opt/zeno/venv
/opt/zeno/venv/bin/python -m pip install --disable-pip-version-check '/opt/zeno[native]'
cat > /etc/systemd/system/zeno-desktop.service <<'UNIT'
[Unit]
Description=Zeno independent virtual desktop
After=network.target

[Service]
User=zeno-desktop
Group=zeno-desktop
WorkingDirectory=/home/zeno-desktop
Environment=HOME=/home/zeno-desktop
Environment=ZENO_WORKER_TOKEN_FILE=/etc/zeno/desktop-token
Environment=XDG_RUNTIME_DIR=/run/zeno-desktop
RuntimeDirectory=zeno-desktop
RuntimeDirectoryMode=0700
ExecStart=/opt/zeno/desktop.sh
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable zeno-desktop.service
systemctl restart zeno-desktop.service
