# Zeno

Your own personal computer agent, inspired by the experience of handing work to a personal assistant.
The default model is **Claude Haiku 5.5 through OpenRouter** (`anthropic/claude-haiku-5.5`).

## Current milestone

- A working dashboard with task entry, live screenshots, action history and manual takeover.
- A screenshot → model tool call → validated mouse/keyboard action → screenshot loop.
- One task at a time, with routine steps handled automatically and questions shown when input is needed.
- Pause, resume, stop, user questions, configurable task limits (80 turns / 15 minutes by default).
- Direct browser navigation, web search, reading visible page text and links, multiple tabs, and downloads.
- Task plans, progress notes, and downloadable Markdown, text and CSV results.
- Separate conversations with persisted follow-ups, completed task history, and editable preference memory.
- A chat-first dashboard with the computer panel appearing when the agent uses its computer tools.
- A separate virtual desktop option with its own cursor, keyboard, applications, and files.
- Mac and Windows application-window background control with a separate cursor in the Computer panel.
- Searchable, collapsible chat sidebar, light and dark themes, file attachments, and voice dictation.
- An installable phone dashboard for iPhone and Android with live Computer preview and touch controls.
- An owned browser preview for development; a worker interface for a dedicated Linux desktop.
- Native macOS and Windows controllers with app discovery, Unicode typing, automatic desktop selection,
  and screenshot-aligned mouse coordinates.

This is an early, single-user prototype. Scheduling, multi-user accounts,
automatic VM provisioning and production deployment are future milestones. Cloud hosting is not
created by installing this repository. The browser preview is not a dedicated virtual computer.

## Branches

| Branch | Purpose |
| --- | --- |
| `main` | Shared code, dashboard, browser preview and tests |
| `cloud-agent` | Shared code plus a Linux desktop and agent deployment in Docker Compose |
| `local-agent` | Shared code plus a Windows launcher and setup guide |

Carry shared changes from `main` into both tracks. Keep deployment-specific changes on their track.

## Run the browser preview

Requires Python 3.12 or newer. In the cloned repository:

```sh
python3 -m venv .venv
# macOS / Linux
source .venv/bin/activate
python -m pip install -e '.[browser]'
python -m playwright install chromium
cp .env.example .env.local
```

On Windows, activate using `.venv\Scripts\Activate.ps1`, and use
`Copy-Item .env.example .env.local` for the last command.

You can keep an existing OpenRouter key in `.env.local`. Start Zeno, then use **API Keys** in the
private dashboard to add or select a model connection. Keep keys out of chats and tracked files.

```sh
python -m zeno
```

Open the **private dashboard link printed in the terminal**. Its temporary session code grants
access to the computer controls; it is different from your AI API key. A new launch changes it.
Keep the dashboard bound to loopback. Close Zeno with Ctrl+C in its terminal.

### Choose a model in the dashboard

Open **API Keys → Add connection**. Choose OpenRouter, OpenAI, Anthropic, Google Gemini, or an
OpenAI-compatible provider. Enter the model ID and API key, then select **Use model** on the saved
connection. A custom provider also needs the trusted HTTPS base URL for its Chat Completions API,
such as `https://provider.example/v1/`. Choose a model with image input and function calling so
Zeno can see screenshots and use its computer tools.

Keys are stored on the Zeno host in its data folder with owner-only file permissions on macOS and
Linux. The dashboard masks saved keys and allows replacement or removal. The existing OpenRouter
environment connection remains available. You can switch the active model between tasks without
restarting Zeno.

### Try the browser preview

Select **Try a practice task**, then send the suggested prompt. Zeno runs routine inputs automatically.
When Zeno needs a decision or approval, it asks in the conversation. Check the saved receipt in the computer view.
The practice note lives only in its browser tab. This is an observable test, not a persistent document.

The browser preview uses a fresh Chromium context per application launch. For autonomous research, ask
Zeno to open websites, compare sources, and save a report. It can read visible text and links, search,
open up to eight tabs, and download files from a selected link (up to 25 MB per file). Results appear in
the task's download list. Manual `CTRL+L`, type a URL, `ENTER` also navigates. Page screenshots and
source URLs are visible in the dashboard. The browser routes public HTTP(S) requests and rejects
private destinations on the local preview. Use a dedicated VM for stronger isolation.

The dedicated Linux and Windows desktops use mouse and keyboard input and the shared planning and
report-writing tools. The structured browser tools are available in Chromium preview mode.
Set `ZENO_MAX_STEPS` (1–200) and `ZENO_MAX_SECONDS` (30–3600) in `.env.local` to adjust task limits.

## Use Zeno from iPhone or Android

The phone runs the dashboard. The agent and its browser or desktop keep running on the computer that
hosts Zeno. You can send tasks, attach files, check chats, watch the Computer panel, and pause or stop a task.

Connect your phone and the Zeno host to the same private network. With
[Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve), sign in to Tailscale on both devices
and run this command on the Zeno host. Use the port printed by your Zeno launcher if it differs from `8765`.

```sh
tailscale serve --bg http://127.0.0.1:8765
```

Take the hostname from the private HTTPS address Serve prints, for example `my-mac.my-network.ts.net`.
Set `ZENO_DASHBOARD_HOST=my-mac.my-network.ts.net` in the host's `.env.local` file and restart Zeno.
This allows that exact hostname while the dashboard still listens on loopback. Use Serve on your private
network for this dashboard. It contains your chats and grants access to the host's computer controls.

1. Open the private HTTPS address on your phone while connected to the same private network.
2. On [iPhone](https://support.apple.com/guide/iphone/open-as-web-app-iphea86e5236/ios), use Safari's Share
   menu, choose **Add to Home Screen**, and enable **Open as Web App** if offered. On
   [Android](https://support.google.com/chrome/answer/9658361?co=GENIE.Platform%3DAndroid), use Chrome's
   **Add to Home screen** or **Install app** option.
3. Launch Zeno from your home screen and enter the dashboard session code if prompted. It's the part
   after `#token=` in the private link from the Zeno host. Install the app from the plain HTTPS address
   so the home-screen shortcut contains no session code.

In the Computer panel, tap the preview to click and use the scroll buttons for touch input. Pause an active
task before taking over. Zeno keeps working on its host when you put the phone app in the background.

## Control your Mac

Install native dependencies and start the local dashboard with desktop control enabled:

```sh
python -m pip install -e '.[browser,native]'
python -m zeno --backend browser --allow-native
```

Ask Zeno to open or use an installed application, work with your Mac's local files, or interact with your
personal desktop, and it automatically selects the Mac. General web tasks use the isolated browser.
macOS must allow Accessibility (mouse/keyboard input) and Screen & System Audio Recording for the host app
identified by its permission prompt. After enabling these permissions, select **Retry connection** in the task.
On recent macOS releases, app control is listed under **System & App Protection Override**.
Personal Mac tasks use background control by default. Zeno captures the selected application window,
uses macOS Accessibility to click supported controls and enter text, and shows its purple cursor in
the Computer panel while you use your own pointer. Some gestures, shortcuts, and controls require
physical input. To use the primary-display controller for a task, explicitly ask Zeno to use your
physical mouse. You can also set `ZENO_MAC_CONTROL=physical` to change the default.
Use Stop in the dashboard to interrupt a task. Both modes share the same chats and memory.

## Give Zeno its own computer

On a Mac with hardware virtualization support, the `local-agent` branch can provision a separate Debian
virtual machine using Lima. Run the launcher from the repository root:

```sh
sh local/start-virtual-desktop.sh
```

The dedicated desktop includes Chromium, Mousepad and a file manager. Its files and browser profile persist
inside the VM. It has 2 virtual CPUs, 3 GiB of memory and a 16 GiB virtual disk. Host directories are not
mounted inside it, and the OpenRouter key stays on the dashboard host.

General tasks use Zeno's virtual computer by default. The Computer panel shows its independent purple cursor.
When you explicitly ask for your Mac, Windows PC, existing browser session or local files, Zeno can select
the personal desktop if enabled. Background mode uses the selected app window on both operating systems.
Physical control uses the host mouse and keyboard when explicitly selected.

On Windows or another host, connect to an authenticated Linux desktop worker using `ZENO_WORKER_URL`,
`ZENO_WORKER_TOKEN_FILE` and `ZENO_DEFAULT_COMPUTER=dedicated` in `.env.local`. The
`cloud-agent` branch provides the Linux worker deployment. Keep the worker connection on loopback or an
authenticated private tunnel.

## Control your Windows PC

Run Zeno on your own Windows 11 PC while signed in. Install Python 3.12 or newer, switch to the
`local-agent` branch and start from PowerShell:

```powershell
.\local\start.ps1
```

Set `OPENROUTER_API_KEY` in the local `.env.local` file when prompted, then run the launcher again.
Open the private dashboard link in Chrome. Browser tasks run in an isolated Chromium session;
requests such as "Open Notepad", "Open Chrome", or "Organize my Downloads folder" select the Windows
desktop automatically. Personal tasks default to background control. Zeno captures the selected window,
uses Windows UI Automation to operate its supported controls, and displays a purple cursor in the
Computer panel. Keep the window open and restored while you use another app. Some Windows controls
and app launches can bring the target to the foreground.

Ask to use your physical mouse for a particular task, or set `ZENO_WINDOWS_CONTROL=physical` to
change the default. Physical control supports Windows-key shortcuts and targets the primary display.
Keep Windows signed in and unlocked. Elevated apps and secure UAC and sign-in screens are outside the
controller's scope.

## Control and data

Start a new chat to keep distinct tasks separate, or reply in an existing chat to continue its context.
Use the plus button to attach up to five files (8 MB each, 20 MB total), or drag files into the composer
and paste images directly. Zeno reads common images, text-based PDFs, Word, Excel, PowerPoint and text
documents. Uploaded files remain in their conversation and are included in the relevant model context.
The microphone button uses your browser's speech recognition to enter editable text. Open the dashboard
in a browser with speech recognition support and allow microphone access when prompted.
The agent uses recent messages from that chat and can recall related completed tasks across chats.
It can remember expressed preferences, such as report style and file format, from the user's own messages.
Open **Memory** to add, change, remove, or disable preferences and cross-chat recall. Memory is stored
locally in `data/memory.json` along with the conversations in `data/tasks.jsonl`. This is contextual
memory passed to the model when relevant, not model training. Turning memory off keeps chat history
and same-chat follow-ups available while disabling automatic preference use and cross-chat recall.

Delete a conversation from the chat sidebar to move it into **Recently deleted**, where it can be restored
within 14 days. Zeno permanently removes expired chat records and their task files during startup and periodic
cleanup while the server is running. Deleted chats are excluded from recall and chat history immediately.
Separately saved preferences can be managed in Memory.

Zeno performs routine inputs independently and asks for clarification or approval during the task
when it needs your input. API clients can request `mode: "review"` to confirm each input.

Pause before clicking the live screen or using its typing controls. Resume replans from a fresh
screenshot, discarding a plan made before takeover. Stop blocks future input and cancels an outstanding
model request; an input already admitted may finish first. Remote input is never automatically retried
after a lost acknowledgement, and the connection is blocked until restarted.

Screenshots, uploaded document text, uploaded images and task context go through OpenRouter to the selected model provider. The API key stays
in the agent process. The cloud desktop worker receives only its own control token. Runtime history
is stored in `data/tasks.jsonl` with typed action text redacted; prompts and final answers can still
contain private information. Runtime data, API keys and browser downloads are excluded from Git.
Task files stay under `data/artifacts/`. Mac and Windows native typing support Unicode. Linux native
typing currently supports ASCII. Native input targets the primary display.

## Verify

```sh
python -m pip install -e '.[browser,dev]'
python -m pytest -q
ruff check .
ruff format --check .
```

The automated tests use fake desktops and network transports; they neither spend credits nor control
your computer. For an explicit, paid model exercise against the practice browser:

```sh
python scripts/verify_browser.py --live --env-file .env.local
```

That script checks the actual browser receipt independently of the model's completion message.

## References

- [Haiku 5.5 on OpenRouter](https://openrouter.ai/anthropic/claude-haiku-5.5)
- [OpenRouter tool calling](https://openrouter.ai/docs/guides/features/tool-calling)
- [OpenRouter image inputs](https://openrouter.ai/docs/guides/overview/multimodal/image-understanding)
