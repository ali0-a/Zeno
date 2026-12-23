#!/bin/sh
# Provision a separate local Linux VM on macOS, then run the private dashboard.
set -eu
cd "$(dirname "$0")/.."
root=$(pwd)
if [ "$(uname -s)" != Darwin ]; then
  echo "This launcher uses macOS Virtualization.framework. On Windows, use a private remote Linux worker." >&2
  exit 1
fi
umask 077
mkdir -p "$root/.zeno-vm"
export LIMA_HOME="${ZENO_LIMA_HOME:-$HOME/.zeno-lima}"
limactl="${ZENO_LIMACTL:-$(command -v limactl || true)}"
if [ -z "$limactl" ]; then
  runtime="$root/.zeno-vm/runtime"
  limactl="$runtime/bin/limactl"
  if [ ! -x "$limactl" ]; then
    version=2.3.1
    arch=$(uname -m)
    case "$arch" in
      arm64) checksum=79d2b6c357cfd1c4a93ead440d7f545c5b5e159d1c2090c4a2b418cfa4198bc1 ;;
      x86_64) checksum=56a2c9f6a78267d333ebd48da3e254898dc5dce81eb16757e8908404de909baf ;;
      *) echo "Unsupported Mac architecture: $arch" >&2; exit 1 ;;
    esac
    mkdir -p "$runtime"
    archive="$root/.zeno-vm/lima.tar.gz"
    curl -fsSL --retry 2 -o "$archive" "https://github.com/lima-vm/lima/releases/download/v$version/lima-$version-Darwin-$arch.tar.gz"
    printf '%s  %s\n' "$checksum" "$archive" | shasum -a 256 -c -
    tar -xzf "$archive" -C "$runtime"
  fi
fi
if [ -d "$LIMA_HOME/zeno" ]; then
  "$limactl" start --tty=false zeno
else
  "$limactl" start --tty=false --name=zeno --mount-none --timeout=15m local/virtual-desktop/lima.yaml
fi
token="$root/.zeno-vm/worker-token"
python3 - "$token" <<'PY'
import os,secrets,sys
from pathlib import Path
path=Path(sys.argv[1])
if not path.exists():
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as file: file.write(secrets.token_urlsafe(48)+"\n")
PY
health() {
  python3 - "$token" <<'PY'
import sys,urllib.request
from pathlib import Path
try:
    request=urllib.request.Request("http://127.0.0.1:8871/screen",headers={"Authorization":"Bearer "+Path(sys.argv[1]).read_text().strip()})
    with urllib.request.urlopen(request,timeout=4) as response:
        assert response.status==200
except Exception:
    sys.exit(1)
PY
}
if ! health; then
  archive="$root/.zeno-vm/worker.tar.gz"
  COPYFILE_DISABLE=1 tar --exclude='__pycache__' --exclude='*.pyc' -czf "$archive" pyproject.toml README.md src/zeno
  "$limactl" copy "$archive" local/virtual-desktop/desktop.sh local/virtual-desktop/setup-guest.sh "$token" zeno:/home/zeno/
  "$limactl" shell zeno -- sh -c 'chmod 600 /home/zeno/worker-token; sudo sh /home/zeno/setup-guest.sh /home/zeno/worker.tar.gz /home/zeno/desktop.sh /home/zeno/worker-token && rm /home/zeno/worker-token'
  attempts=0
  until health; do
    attempts=$((attempts+1))
    if [ "$attempts" -ge 30 ]; then
      echo "Virtual desktop worker did not become ready. Check its service in the VM." >&2
      exit 1
    fi
    sleep 1
  done
fi
if [ ! -f .env.local ]; then cp .env.example .env.local; new_config=1; else new_config=0; fi
python3 - "$token" <<'PY'
from pathlib import Path
import sys
path=Path(".env.local")
updates={"ZENO_DEFAULT_COMPUTER":"dedicated","ZENO_WORKER_URL":"http://127.0.0.1:8871","ZENO_WORKER_TOKEN_FILE":sys.argv[1]}
lines=[line for line in path.read_text().splitlines() if line.split("=",1)[0].strip() not in updates]
path.write_text("\n".join(lines+[f"{key}='{value}'" for key,value in updates.items()])+"\n")
path.chmod(0o600)
PY
echo "Zeno's independent virtual desktop is ready."
if [ "$new_config" = 1 ]; then
  echo "Set OPENROUTER_API_KEY in .env.local, then run this launcher again."
  exit 0
fi
exec sh local/start-mac.sh "$@"
