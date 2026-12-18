"""Build the double-click app with PyInstaller.

Run from the repository folder, after `pip install . pyinstaller`:

    python packaging/build.py

The result is in dist/:
  Windows  dist/pocket-agent/pocket-agent.exe   (a folder; zip it to share)
  macOS    dist/pocket-agent.app
  Linux    dist/pocket-agent/pocket-agent

Then check it with:  <the program> --self-test
"""

from __future__ import annotations

import platform
import sys
from pathlib import Path

import PyInstaller.__main__

HERE = Path(__file__).parent
SYSTEM = platform.system()

options = [
    str(HERE / "pocket_agent_app.py"),
    "--name=pocket-agent",
    "--noconfirm",
    "--clean",
    # One folder, not one file: it starts much faster, because a one-file
    # app unpacks itself to a temporary folder every time it starts.
    "--onedir",
    # The app's web page (HTML, CSS, JavaScript) and templates.
    "--collect-data=pocket_agent_ai",
    # ChromaDB loads many of its parts by name, which PyInstaller can't see.
    "--collect-all=chromadb",
    # Packages that read their own version number when they start.
    "--copy-metadata=chromadb",
    "--copy-metadata=opentelemetry-sdk",
    "--copy-metadata=opentelemetry-api",
    "--copy-metadata=pocket-agent-ai",
]

if SYSTEM in ("Windows", "Darwin"):
    # No terminal window next to the app. (On Linux a terminal is handy
    # for seeing messages, and people there usually start it from one.)
    options.append("--windowed")
if SYSTEM == "Darwin":
    options.append("--osx-bundle-identifier=io.github.pocketagent")

if __name__ == "__main__":
    print("Building with:", " ".join(options[1:]))
    PyInstaller.__main__.run(options)
    sys.exit(0)
