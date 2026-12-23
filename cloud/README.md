# Dedicated cloud desktop

This branch adds deployment files to the shared Zeno code. It does not rent or provision a VM.
Use a **dedicated Linux VM you control** with Docker and Docker Compose installed.
Docker supplies the browser/editor environment inside that VM; it is not a substitute for a
VM isolation boundary. Keep this prototype's ports reachable only through an SSH tunnel.

From the repository root on that VM:

```sh
cp .env.example .env.local
# Edit .env.local locally and set OPENROUTER_API_KEY.
python3 cloud/setup.py
docker compose up --build -d
docker compose logs agent
```

The agent logs show a private dashboard link with a temporary session code. From your own computer,
forward the two loopback ports (replace `your-user` and `your-vm` with your SSH details):

```sh
ssh -N -L 8000:127.0.0.1:8000 -L 6080:127.0.0.1:6080 your-user@your-vm
```

Open the private dashboard link on your computer. For full keyboard/mouse takeover, pause Zeno
and open `http://127.0.0.1:6080/vnc.html`. Resume from the dashboard when finished. noVNC has no
additional password in this setup: its loopback binding and authenticated SSH tunnel are required.

The desktop includes Firefox and Mousepad. Screenshots and input use the same 1280×800 virtual display.
The OpenRouter key is passed only to `agent`. The desktop container receives a separate worker token.
To use the same desktop from a local Zeno dashboard, tunnel the worker's loopback port
(`ssh -N -L 8871:127.0.0.1:8001 your-user@your-vm`), then configure `ZENO_WORKER_URL=http://127.0.0.1:8871`,
`ZENO_WORKER_TOKEN_FILE` pointing to a private copy of the desktop token, and
`ZENO_DEFAULT_COMPUTER=dedicated` on your local host. The worker's cursor is independent of that host.
Desktop home files and the browser profile persist in `desktop_home`; task summaries persist in
`agent_data`. These are Docker volumes on your VM, not in GitHub.

```sh
docker compose down
```

This stops the two containers and keeps their volumes. Container images and Windows control must be
tested on their respective target systems; an isolated browser test alone does not verify this deployment.
