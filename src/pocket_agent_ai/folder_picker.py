"""Show the system's "choose a folder" window and print the chosen path.

A web page can't learn the real path of a folder you pick (browsers hide
it), so the app asks this small helper instead. It runs as its own process
(`python -m pocket_agent_ai.folder_picker`), because on macOS a window can
only be opened from a program's main thread, and the app's web server
answers requests on other threads.

Prints the folder, or nothing if you cancel. Exit code 2 means there is no
window system here (e.g. tkinter isn't installed); the app then asks you to
type the path instead.
"""

from __future__ import annotations

import subprocess
import sys


def choose_folder(title: str = "Choose the folder with your documents") -> str:
    """Open the dialog in this process. Returns "" if cancelled."""
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()  # no empty main window, only the dialog
    root.attributes("-topmost", True)  # in front of the browser
    try:
        return filedialog.askdirectory(title=title, mustexist=True) or ""
    finally:
        root.destroy()


def main() -> int:
    try:
        folder = choose_folder()
    except Exception as error:  # no tkinter, no display, ...
        print(f"no folder window available: {error}", file=sys.stderr)
        return 2
    print(folder)
    return 0


def picker_command() -> list[str]:
    """How to start this helper, also from inside a packaged app."""
    if getattr(sys, "frozen", False):  # a PyInstaller app has no `python -m`
        return [sys.executable, "--pick-folder"]
    return [sys.executable, "-m", "pocket_agent_ai.folder_picker"]


def pick_folder(timeout: float = 600) -> tuple[str | None, str]:
    """Run the helper. Returns (folder or None, problem message)."""
    try:
        done = subprocess.run(picker_command(), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"Couldn't open the folder window ({error}). Type the path instead."
    if done.returncode != 0:
        return None, "This computer can't show a folder window here. Type the path instead."
    folder = done.stdout.strip()
    return (folder or None), ""


if __name__ == "__main__":
    sys.exit(main())
