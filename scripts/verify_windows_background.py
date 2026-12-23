"""Exercise real Windows window capture and UI Automation against a temporary WinForms app."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
from pathlib import Path

from zeno.desktop import BackgroundActionUnavailable
from zeno.schemas import Action, BackgroundAppAction
from zeno.windows_background import WindowsBackgroundDesktop

FIXTURE = """
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
$form = New-Object System.Windows.Forms.Form
$form.Text = "Zeno Windows background fixture"
$form.StartPosition = "Manual"
$form.Location = [System.Drawing.Point]::new(120, 130)
$form.ClientSize = [System.Drawing.Size]::new(460, 240)
$input = New-Object System.Windows.Forms.TextBox
$input.Location = [System.Drawing.Point]::new(25, 48)
$input.Width = 370
$input.Text = "old text"
$form.Controls.Add($input)
$button = New-Object System.Windows.Forms.Button
$button.Text = "Record"
$button.Location = [System.Drawing.Point]::new(25, 98)
$form.Controls.Add($button)
$button.Add_Click({
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot "result.txt"), $input.Text)
})
$foreground = New-Object System.Windows.Forms.Form
$foreground.Text = "Zeno foreground fixture"
$foreground.StartPosition = "Manual"
$foreground.Location = [System.Drawing.Point]::new(108, 118)
$foreground.ClientSize = [System.Drawing.Size]::new(500, 260)
$foreground.Show()
$form.Show()
$foreground.Activate()
$inputPoint = $input.PointToScreen([System.Drawing.Point]::new(8, 8))
$buttonPoint = $button.PointToScreen([System.Drawing.Point]::new(10, 10))
$positions = @{ input = @($inputPoint.X, $inputPoint.Y); button = @($buttonPoint.X, $buttonPoint.Y);
    foreground = $foreground.Handle.ToInt64() }
$temporary = Join-Path $PSScriptRoot "ready.tmp"
[IO.File]::WriteAllText($temporary, ($positions | ConvertTo-Json -Compress))
[IO.File]::Move($temporary, (Join-Path $PSScriptRoot "ready.json"))
[System.Windows.Forms.Application]::Run($foreground)
"""


async def wait_for_file(path: Path, fixture: subprocess.Popen) -> str:
    for _ in range(100):
        if path.is_file() and (value := path.read_text(encoding="utf-8-sig")):
            return value
        if fixture.poll() is not None:
            raise RuntimeError(f"WinForms fixture exited with status {fixture.returncode}.")
        await asyncio.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {path.name}.")


async def main():
    desktop = WindowsBackgroundDesktop()
    await desktop.start()
    with tempfile.TemporaryDirectory(prefix="zeno-window-") as directory:
        root = Path(directory)
        script = root / "fixture.ps1"
        script.write_text(FIXTURE, encoding="utf-8-sig")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        fixture = subprocess.Popen(
            [str(powershell), "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            points = json.loads(await wait_for_file(root / "ready.json", fixture))
            selected = await desktop.background_app(
                BackgroundAppAction(action="windows", app="Zeno Windows background fixture")
            )
            assert selected.get("selected"), selected
            assert desktop.target.pid == fixture.pid
            frame = await desktop.screenshot()
            left, top, right, bottom = desktop.target.bounds
            physical_state = (desktop.gui.GetCursorPos(), desktop.gui.GetForegroundWindow())
            assert physical_state[1] == points["foreground"], "Fixture did not establish foreground focus."

            async def click(position):
                x, y = points[position]
                await desktop.execute(
                    Action(
                        action="click",
                        x=(x - left) * frame.width // (right - left),
                        y=(y - top) * frame.height // (bottom - top),
                    )
                )
                assert (desktop.gui.GetCursorPos(), desktop.gui.GetForegroundWindow()) == physical_state

            try:
                await desktop.execute(Action(action="type", text="no target"))
            except BackgroundActionUnavailable:
                pass
            else:
                raise AssertionError("Typing before selecting a control succeeded.")

            await click("input")
            await desktop.execute(Action(action="key", keys=["CTRL", "A"]))
            expected = "Zeno background text — café 你好"
            await desktop.execute(Action(action="type", text=expected))
            await click("button")
            assert await wait_for_file(root / "result.txt", fixture) == expected
            assert desktop.cursor is not None
            print(
                "Captured an obscured window, entered Unicode text, and invoked its button "
                "with pointer and focus unchanged."
            )
        finally:
            if fixture.poll() is None:
                fixture.terminate()
            fixture.wait(timeout=10)
            await desktop.close()


if __name__ == "__main__":
    asyncio.run(main())
