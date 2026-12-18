"""The desktop app: the same app as `pocket-agent app`, in its own window.

Start it with the `pocket-agent-app` command, or by double-clicking the
packaged app (built by .github/workflows/app.yml).

What it does:
1. Starts the app's web server on this computer (127.0.0.1) in a thread.
2. Shows it in a real window if pywebview is installed
   (`pip install "pocket-agent-ai[desktop]"`), otherwise opens your browser.
3. Stops the server when you close the window.

Two extra modes, used by the packaged app:
  --pick-folder  show the "choose a folder" window and print the folder
                 (the app starts itself again with this flag; see folder_picker.py)
  --self-test    start the server, load the page once, and exit with 0 if it
                 worked (the build workflow runs this on every system)
"""

from __future__ import annotations

import os
import sys
import threading
import urllib.request
from pathlib import Path

PORT = 8766  # the same port as `pocket-agent app`
TITLE = "pocket-agent"

# Talks to our own server on 127.0.0.1, never through a proxy.
local_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def fix_missing_output() -> None:
    """A packaged app without a terminal has no place to print to.

    On Windows sys.stdout is then None and print() would crash, so we send
    messages to a log file instead: <data folder>/app.log.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    from . import config as cfg

    try:
        cfg.data_dir().mkdir(parents=True, exist_ok=True)
        log = open(cfg.data_dir() / "app.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    except OSError:
        log = open(os.devnull, "w")  # noqa: SIM115
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


def already_running(port: int = PORT) -> bool:
    """Is pocket-agent's app already open on this port? (Opened twice.)"""
    try:
        with local_open(f"http://127.0.0.1:{port}/", timeout=2) as response:
            page = response.read(4000)
            return b'name="token"' in page and b"pocket-agent" in page
    except (OSError, ValueError):
        return False


def start_server():
    """Start the server in a background thread. Returns (server, url)."""
    from .app import app_url, create_app_server

    try:
        server, _ = create_app_server(PORT)
    except OSError:  # port taken by another program: use any free port
        server, _ = create_app_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, app_url(server)


def open_window(url: str) -> bool:
    """Show the url in a native window. False if pywebview isn't installed."""
    try:
        import webview  # the optional pywebview package
    except ImportError:
        return False
    try:
        webview.create_window(TITLE, url, width=1150, height=780, min_size=(760, 520))
        webview.start()  # waits here until the window is closed
    except Exception as error:  # e.g. Linux without the GTK or Qt parts it needs
        print(f"Can't open a window ({error}); using the browser instead.", file=sys.stderr)
        return False
    return True


def database_works() -> bool:
    """Store and find one item in a throwaway search database (ChromaDB)."""
    import tempfile

    import chromadb
    from chromadb.config import Settings

    from .config import release_database, remove_folder

    folder = Path(tempfile.mkdtemp(prefix="pocket-agent-self-test-"))
    try:
        client = chromadb.PersistentClient(
            path=str(folder), settings=Settings(anonymized_telemetry=False)
        )
        items = client.get_or_create_collection("self-test")
        items.add(ids=["a", "b"], documents=["apple", "boat"], embeddings=[[1.0, 0.0], [0.0, 1.0]])
        found = items.query(query_embeddings=[[0.9, 0.1]], n_results=1)
        ok = found["ids"][0] == ["a"]
        del items, client  # drop every reference, so the files can be closed
    finally:
        # Close the database files, then remove the folder. Windows can't
        # delete open files, so remove_folder retries for a few seconds.
        release_database()
        remove_folder(folder)
    if not ok:
        print("self-test failed: the search database gave a wrong answer")
    return ok


def self_test() -> int:
    """Check that the (packaged) app can start, serve its page and use its database.

    Never raises: a packaged app without a terminal would show an error
    window instead, and the build machine would wait for someone to close it.
    """
    try:
        return run_self_test()
    except BaseException as error:  # noqa: BLE001 - report everything, as said above
        print(f"self-test failed: {type(error).__name__}: {error}")
        return 1


def run_self_test() -> int:
    import json

    # Importing these checks that the packaged app contains them.
    import docx  # noqa: F401
    import pypdf  # noqa: F401

    if not database_works():
        return 1

    from .app import app_url, create_app_server

    server, state = create_app_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = app_url(server)
    try:
        with local_open(url, timeout=10) as response:
            page = response.read().decode("utf-8")
        if state.token not in page:
            print("self-test failed: the page has no token")
            return 1
        request = urllib.request.Request(
            url + "api/system",
            data=b"{}",
            headers={"X-Token": state.token, "Content-Type": "application/json"},
        )
        with local_open(request, timeout=30) as response:
            report = json.loads(response.read())
        print(f"self-test ok: {url} · recommended model {report['recommendation']['model']}")
        return 0
    finally:
        server.shutdown()
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    fix_missing_output()

    if "--pick-folder" in args:
        from .folder_picker import main as pick

        return pick()
    if "--self-test" in args:
        return self_test()
    if "--version" in args:
        from . import __version__

        print(__version__)
        return 0

    # Opened a second time? Show the app that is already running.
    if already_running():
        url = f"http://127.0.0.1:{PORT}/"
        if not open_window(url):
            import webbrowser

            webbrowser.open(url)
        return 0

    server, url = start_server()
    print(f"pocket-agent is open at {url}")
    try:
        if not open_window(url):
            import webbrowser

            webbrowser.open(url)
            print("Opened in your browser. Close this window (or press Ctrl+C) to stop.")
            stop = threading.Event()
            while not stop.wait(1):  # short waits so Ctrl+C works on Windows too
                pass
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    # Lets the packaged app's entry script and `python -m` use the same code.
    sys.exit(main())
