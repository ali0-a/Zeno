"""Exercise real Windows window capture and UI Automation against a temporary WPF app."""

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
Add-Type -AssemblyName PresentationFramework
$form = [Windows.Window]::new()
$form.Title = "Zeno Windows background fixture"
$form.WindowStartupLocation = "Manual"
$form.Left = 120
$form.Top = 130
$form.Width = 460
$form.Height = 240
$form.ShowActivated = $false
$panel = [Windows.Controls.StackPanel]::new()
$panel.Margin = [Windows.Thickness]::new(20)
$input = [Windows.Controls.TextBox]::new()
$input.Width = 360
$input.Text = "old text"
$panel.Children.Add($input) | Out-Null
$button = [Windows.Controls.Button]::new()
$button.Content = "Record"
$button.Margin = [Windows.Thickness]::new(0, 18, 0, 0)
$button.Width = 100
$panel.Children.Add($button) | Out-Null
$form.Content = $panel
$button.Add_Click({
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot "result.txt"), $input.Text)
})
$foreground = [Windows.Window]::new()
$foreground.Title = "Zeno foreground fixture"
$foreground.WindowStartupLocation = "Manual"
$foreground.Left = 108
$foreground.Top = 118
$foreground.Width = 500
$foreground.Height = 270
$foreground.Add_ContentRendered({
    $inputPoint = $input.PointToScreen([Windows.Point]::new(8, 8))
    $buttonPoint = $button.PointToScreen([Windows.Point]::new(10, 10))
    $helper = [Windows.Interop.WindowInteropHelper]::new($foreground)
    $positions = @{ input = @([int]$inputPoint.X, [int]$inputPoint.Y);
        button = @([int]$buttonPoint.X, [int]$buttonPoint.Y); foreground = $helper.Handle.ToInt64() }
    $temporary = Join-Path $PSScriptRoot "ready.tmp"
    [IO.File]::WriteAllText($temporary, ($positions | ConvertTo-Json -Compress))
    [IO.File]::Move($temporary, (Join-Path $PSScriptRoot "ready.json"))
})
$form.Show()
$app = [Windows.Application]::new()
$app.Run($foreground) | Out-Null
"""


async def wait_for_file(path: Path, fixture: subprocess.Popen) -> str:
    for _ in range(100):
        if path.is_file() and (value := path.read_text(encoding="utf-8-sig")):
            return value
        if fixture.poll() is not None:
            raise RuntimeError(f"WPF fixture exited with status {fixture.returncode}.")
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
                assert desktop.gui.GetCursorPos() == physical_state[0], (
                    f"Physical cursor moved during {position} click."
                )
                assert desktop.gui.GetForegroundWindow() == physical_state[1], (
                    f"Focus changed during {position} click."
                )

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
