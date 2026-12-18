"""Tests for the desktop app starter (pocket_agent_ai.desktop)."""

import sys
import threading

from pocket_agent_ai import desktop
from pocket_agent_ai.app import create_app_server


def test_version(capsys):
    assert desktop.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "0.1.0"


def test_self_test_passes(capsys):
    assert desktop.main(["--self-test"]) == 0
    assert "self-test ok" in capsys.readouterr().out


def test_pick_folder_flag_runs_the_folder_window(monkeypatch):
    import pocket_agent_ai.folder_picker as picker

    monkeypatch.setattr(picker, "main", lambda: 7)
    assert desktop.main(["--pick-folder"]) == 7


def test_already_running_finds_our_app_only():
    server, _ = create_app_server(0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert desktop.already_running(port)
    finally:
        server.shutdown()
        server.server_close()
    assert not desktop.already_running(port)  # nothing there any more


def test_open_window_without_pywebview(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)  # makes the import fail
    assert desktop.open_window("http://127.0.0.1:1/") is False


def test_open_window_falls_back_when_the_window_cannot_start(monkeypatch):
    class BrokenWebview:
        def create_window(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("no GTK")

    monkeypatch.setitem(sys.modules, "webview", BrokenWebview())
    assert desktop.open_window("http://127.0.0.1:1/") is False


def test_start_server_uses_another_port_when_taken(monkeypatch):
    first, _ = create_app_server(0)
    monkeypatch.setattr(desktop, "PORT", first.server_address[1])  # already in use
    server, url = desktop.start_server()
    try:
        assert server.server_address[1] != first.server_address[1]
        assert url.startswith("http://127.0.0.1:")
    finally:
        server.shutdown()
        server.server_close()
        first.server_close()


def test_main_shows_the_window_and_stops_the_server(monkeypatch):
    shown = []
    monkeypatch.setattr(desktop, "already_running", lambda port=0: False)
    monkeypatch.setattr(desktop, "PORT", 0)
    monkeypatch.setattr(desktop, "open_window", lambda url: shown.append(url) or True)
    assert desktop.main([]) == 0
    assert shown and shown[0].startswith("http://127.0.0.1:")


def test_second_start_opens_the_running_app(monkeypatch):
    opened = []
    monkeypatch.setattr(desktop, "already_running", lambda port=0: True)
    monkeypatch.setattr(desktop, "open_window", lambda url: False)
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    assert desktop.main([]) == 0
    assert opened == [f"http://127.0.0.1:{desktop.PORT}/"]


def test_self_test_never_raises(monkeypatch, capsys):
    # A packaged app without a terminal would show an error window instead.
    def broken():
        raise RuntimeError("database files missing")

    monkeypatch.setattr(desktop, "database_works", broken)
    assert desktop.main(["--self-test"]) == 1
    assert "database files missing" in capsys.readouterr().out


def test_self_test_leaves_no_database_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", None)  # read the variables again
    assert desktop.database_works()
    assert list(tmp_path.iterdir()) == []
