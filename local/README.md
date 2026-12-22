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

Zeno can list and open installed applications, type text including Unicode, use macOS Command shortcuts,
and operate the primary display. The desktop screenshot is normalized to mouse-coordinate resolution on
Retina displays. Each visible interaction is evaluated against a fresh screenshot. Move the pointer to
a screen corner to stop mouse or keyboard input, or use the dashboard Stop control.
Each new task chooses its environment automatically.

## Windows

This branch adds a Windows launcher for the shared agent. Run it on the Windows computer you want
Zeno to control. It operates the signed-in primary desktop with mouse and keyboard input; it does
not control Windows from the development Mac or through a public remote-control port.

1. Install Python 3.12 or newer on Windows, including the `py` launcher.
2. Clone this repository and select `local-agent`.
3. From PowerShell in the repository folder, run `./local/start.ps1`.
4. On first run it prepares `.env.local`. Edit that file locally and set your OpenRouter key.
5. Run the script again and open the private dashboard link it prints.

If PowerShell prevents running a script, use these commands directly instead of changing the
machine-wide execution policy:

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[native]"
Copy-Item .env.example .env.local
# Edit .env.local locally before continuing.
.venv\Scripts\python.exe -m zeno --backend native --allow-native
```

Start in **Review each action** mode. Keep Windows signed in and unlocked, use one primary display,
and avoid using your mouse while the agent is working. Native typing currently supports ASCII.
Applications retain the permissions of your Windows user; elevated UAC and secure desktops are not
supported. Zeno cannot operate while the machine is asleep or shut down.

Use **Stop** in the dashboard to block further input. Moving the pointer to a screen corner triggers
PyAutoGUI's fail-safe on its next input operation; it is not a global emergency-stop hotkey.
Ctrl+C in Zeno's terminal shuts down the process. Pause the task before manual takeover.
Your API key and `data/` stay local and are excluded from Git. A Windows device test is required
before treating this native controller as verified; development tests use simulated input only.
