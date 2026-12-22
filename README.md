# Zeno

Your own personal computer agent, inspired by the experience of handing work to a personal assistant.
Zeno uses **Claude Haiku 5.5 through OpenRouter** (`anthropic/claude-haiku-5.5`). This is an independent
project, not Meta's Muse or Meta's infrastructure.

## Current milestone

- A working dashboard with task entry, live screenshots, action history and manual takeover.
- A screenshot → model tool call → validated mouse/keyboard action → screenshot loop.
- Review mode (approve each input) and opt-in autonomous mode, one task at a time.
- Pause, resume, stop, user questions, a 24-turn / 5-minute task limit and private task summaries.
- An owned browser preview for development; a worker interface for a dedicated Linux desktop.
- A native Windows controller, enabled only with an explicit launch flag.

This is an early, single-user prototype. Persistent memory, scheduling, multi-user accounts,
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

Edit `.env.local` locally and set `OPENROUTER_API_KEY`. Never paste the key into chat, the dashboard,
or a tracked file. Then:

```sh
python -m zeno
```

Open the **private dashboard link printed in the terminal**. Its temporary session code grants
access to the computer controls; it is different from your AI API key. A new launch changes it.
Keep the dashboard bound to loopback. Close Zeno with Ctrl+C in its terminal.

Select **Try a practice task**, then send the suggested prompt. Start in review mode, or select
**Act autonomously** for the isolated practice form. Check the saved receipt in the computer view.
The practice note lives only in its browser tab. This is an observable test, not a persistent document.

The browser preview uses a fresh Chromium context per application launch. It does not use your
personal Chrome profile. `CTRL+L`, type a URL, `ENTER` navigates it; screenshots cover page content,
not the browser's toolbar. Local file URLs are blocked. This preview is a development convenience,
not a security boundary; use a dedicated VM for tasks involving untrusted websites or accounts.

## Control and data

In **review mode**, Zeno waits for approval before every input. In **autonomous mode**, it relies
on the model to ask before consequential actions. Those model instructions are not a dependable
security barrier: use review mode when every input needs human authorization.

Pause before clicking the live screen or using its typing controls. Resume replans from a fresh
screenshot, discarding a plan made before takeover. Stop blocks future input and cancels an outstanding
model request; an input already admitted may finish first. Remote input is never automatically retried
after a lost acknowledgement, and the connection is blocked until restarted.

Screenshots and task context go through OpenRouter to the selected model provider. The API key stays
in the agent process. The cloud desktop worker receives only its own control token. Runtime history
is stored in `data/tasks.jsonl` with typed action text redacted; prompts and final answers can still
contain private information. Runtime data, API keys and browser downloads are excluded from Git.
The browser preview disables downloads. Native typing currently supports ASCII and the primary display.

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
