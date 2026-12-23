"""Exercise Windows window capture and UI Automation against a temporary WinForms app."""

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
$form = [Windows.Forms.Form]::new()
$form.Text = "Zeno Windows background fixture"
$form.StartPosition = "Manual"
$form.Location = [Drawing.Point]::new(120, 130)
$form.ClientSize = [Drawing.Size]::new(460, 240)
$script:textBox = [Windows.Forms.TextBox]::new()
$script:textBox.Location = [Drawing.Point]::new(25, 48)
$script:textBox.Width = 360
$script:textBox.Text = "old text"
$form.Controls.Add($script:textBox)
$button = [Windows.Forms.Button]::new()
$button.Text = "Record"
$button.Location = [Drawing.Point]::new(25, 98)
$form.Controls.Add($button)
$script:receiptPath = Join-Path $PSScriptRoot "result.txt"
$button.Add_Click({
    [IO.File]::WriteAllText($script:receiptPath, $script:textBox.Text)
})
$foreground = [Windows.Forms.Form]::new()
$foreground.Text = "Zeno foreground fixture"
$foreground.StartPosition = "Manual"
$foreground.Location = [Drawing.Point]::new(108, 118)
$foreground.ClientSize = [Drawing.Size]::new(500, 270)
$form.Show()
$foreground.Show()
$foreground.Activate() | Out-Null
$textBoxPoint = $script:textBox.PointToScreen([Drawing.Point]::new(8, 8))
$buttonPoint = $button.PointToScreen([Drawing.Point]::new(10, 10))
$positions = @{ input = @([int]$textBoxPoint.X, [int]$textBoxPoint.Y);
    button = @([int]$buttonPoint.X, [int]$buttonPoint.Y); foreground = $foreground.Handle.ToInt64() }
$temporary = Join-Path $PSScriptRoot "ready.tmp"
[IO.File]::WriteAllText($temporary, ($positions | ConvertTo-Json -Compress))
[IO.File]::Move($temporary, (Join-Path $PSScriptRoot "ready.json"))
[Windows.Forms.Application]::Run($foreground)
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
            stderr=subprocess.PIPE,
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
            physical_cursor = desktop.gui.GetCursorPos()
            foreground = points["foreground"]
            assert desktop.gui.GetForegroundWindow() == foreground, "Fixture was not in the background."

            async def click(position):
                x, y = points[position]
                await desktop.execute(
                    Action(
                        action="click",
                        x=(x - left) * frame.width // (right - left),
                        y=(y - top) * frame.height // (bottom - top),
                    )
                )
                assert desktop.gui.GetCursorPos() == physical_cursor, (
                    f"Physical cursor moved during {position} click."
                )

            try:
                await desktop.execute(Action(action="type", text="no target"))
            except BackgroundActionUnavailable:
                pass
            else:
                raise AssertionError("Typing before selecting a control succeeded.")

            await click("input")
            focus_after_input_selection = desktop.gui.GetForegroundWindow() == foreground
            await desktop.execute(Action(action="key", keys=["CTRL", "A"]))
            expected = "Zeno background text — café 你好"
            await desktop.execute(Action(action="type", text=expected))
            assert desktop.gui.GetCursorPos() == physical_cursor, "Physical cursor moved during typing."
            focus_after_typing = desktop.gui.GetForegroundWindow() == foreground
            await click("button")
            assert await wait_for_file(root / "result.txt", fixture) == expected
            assert desktop.cursor is not None
            focus_after_button = desktop.gui.GetForegroundWindow() == foreground
            print("Window capture, Unicode typing and click passed without moving the physical cursor.")
            print(
                f"Foreground kept after selecting input={focus_after_input_selection}, "
                f"typing={focus_after_typing}, button={focus_after_button}."
            )
        finally:
            if fixture.poll() is None:
                fixture.terminate()
            _, errors = fixture.communicate(timeout=10)
            if errors:
                print(errors.decode(errors="replace"))
            await desktop.close()


if __name__ == "__main__":
    asyncio.run(main())
