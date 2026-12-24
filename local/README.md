# Personal computer

## macOS

Run Zeno on the Mac you want it to operate. From the repository root on the `local-agent` branch:

```sh
sh local/start-mac.sh
```

The first run installs dependencies and prepares `.env.local` if necessary. Set your OpenRouter key
locally. Open the dashboard link printed in Terminal. Zeno automatically connects to your Mac when a task needs your installed applications, local files, or personal desktop. General web tasks use its isolated browser.
macOS requires **Screen & System Audio Recording** and **Accessibility** permission for the host app
identified in the OS prompt. Enable those permissions in System Settings → Privacy & Security, then retry.
If macOS requires reopening the host app, do so before retrying.

Mac tasks default to background mode. Zeno selects an app window and uses its Accessibility controls
while you keep using your mouse and keyboard in another app. Its purple cursor is visible in the
Computer panel. Screen capture and app control permissions are required, with app control listed under
**System & App Protection Override** on newer macOS versions.

For gestures or shortcuts that require physical input, explicitly ask Zeno to use your physical mouse.
Use the dashboard Stop control to interrupt a task.

### Dedicated virtual computer on macOS

Run `sh local/start-virtual-desktop.sh` from the repository root. The launcher installs a verified Lima
release locally if needed, creates a Debian VM and sets up its private desktop worker. The VM has 2 virtual
CPUs, 3 GiB of RAM, and a 16 GiB virtual disk. It uses its own Chromium browser, editor, files, mouse and
keyboard. Your physical cursor is available while Zeno works in the virtual computer.

The virtual desktop becomes the default for general tasks. Ask explicitly for your Mac or local files
when you want native control. Click **Zeno’s computer** to view its independent cursor. To reopen the
VM after a restart, run the same launcher. To stop it, use
`LIMA_HOME="$HOME/.zeno-lima" limactl stop zeno` (use the local Lima binary if the launcher downloaded it).

## Windows

Run Zeno on the Windows 11 computer you want it to control. It automatically selects the signed-in
Windows desktop or its isolated browser for each task. The dashboard is private and runs locally.

1. Install Python 3.12 or newer on Windows, including the `py` launcher.
2. Clone this repository and select `local-agent`.
3. From PowerShell in the repository folder, run `.\local\start.ps1`.
4. On first run it prepares `.env.local`. Edit that file locally and set your OpenRouter key.
5. Run the script again and open the private dashboard link it prints.

If PowerShell prevents running a script, use these commands directly instead of changing the
machine-wide execution policy:

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[browser,native]"
.venv\Scripts\python.exe -m playwright install chromium
if (-not (Test-Path .env.local)) { Copy-Item .env.example .env.local }
# Edit .env.local locally before continuing.
.venv\Scripts\python.exe -m zeno --backend browser --allow-native --port 8765
```

Open Chrome to use the dashboard, including the microphone button for dictation and attachment uploads.
For a dedicated virtual desktop, configure a private Linux worker from the `cloud-agent`
branch with `ZENO_DEFAULT_COMPUTER=dedicated`, `ZENO_WORKER_URL` and `ZENO_WORKER_TOKEN_FILE`.
Zeno handles routine steps automatically and asks in the task when it needs your input or approval.
Ask "Use the open Notepad window on my Windows PC and type a short note" to try background control.
It captures that window and uses Windows UI Automation for supported clicks, text entry, and scrolling.
The purple cursor is visible in the Computer panel. Keep the target window open and restored.
Some Windows controls and app launches can bring the target to the foreground.
Web research uses the isolated browser. For gestures or shortcuts that need physical input, explicitly
ask Zeno to use your physical mouse. The physical controller uses the primary display.
Keep Windows signed in and unlocked.
Applications retain the permissions of your Windows user; elevated UAC and secure desktops are not
supported. Zeno cannot operate while the machine is asleep or shut down.

Use **Stop** in the dashboard to block further input. Moving the pointer to a screen corner triggers
PyAutoGUI's fail-safe on its next input operation; it is not a global emergency-stop hotkey.
Ctrl+C in Zeno's terminal shuts down the process. Pause the task before manual takeover.
Your API key and `data/` stay local and are excluded from Git. The compatibility workflow runs
an isolated browser on both systems and exercises background capture, typing, and clicks in a Windows test window.
