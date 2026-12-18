"""The chat loop's commands, the answer printer, change detection and watch mode."""

import pytest
from typer.testing import CliRunner

from pocket_agent_ai import config as cfg
from pocket_agent_ai import llm, ui
from pocket_agent_ai.cli import app, watch_folder

from .conftest import fake_embed

runner = CliRunner()


@pytest.fixture
def agent_ready(monkeypatch, docs):
    monkeypatch.setattr(llm, "list_models", lambda: ["llama3.2:latest", "nomic-embed-text:latest"])
    monkeypatch.setattr(llm, "embed", lambda texts, model, kind="document": fake_embed(texts))
    monkeypatch.setattr(
        llm, "chat_stream", lambda model, messages, options=None: iter(["Paris [1]."])
    )
    result = runner.invoke(app, ["new", str(docs), "-n", "notes", "-y"])
    assert result.exit_code == 0, result.output
    return cfg.load_config("notes")


def chat(*lines):
    return runner.invoke(app, ["chat", "notes"], input="\n".join(lines) + "\n")


def test_help_and_unknown_command(agent_ready):
    result = chat("/help", "/nonsense", "/exit")
    assert "/sources" in result.output
    assert "Unknown command" in result.output


def test_sources_shows_the_passages(agent_ready):
    result = chat("/sources", "capital of France?", "/sources", "exit")
    assert "Ask a question first" in result.output
    assert "Paris is the capital of France" in result.output  # the passage
    assert "[1] france.md" in result.output
    assert "meaning" in result.output and "words" in result.output


def test_reset_forgets_the_conversation(agent_ready, monkeypatch):
    seen = []

    def recording(model, messages, options=None):
        seen.append(len(messages))
        yield "ok"

    monkeypatch.setattr(llm, "chat_stream", recording)
    chat("capital of France?", "Eiffel Tower France?", "/reset", "capital of France?", "exit")
    assert seen == [2, 4, 2]  # system + question; then + 1 previous turn; reset


def test_update_command_in_chat(agent_ready, docs):
    (docs / "rome.md").write_text("Rome is the capital of Italy.")
    result = chat("/update", "exit")
    assert "1 added" in result.output


def test_ask_warns_about_changed_files(agent_ready, docs):
    (docs / "rome.md").write_text("Rome is the capital of Italy.")
    result = runner.invoke(app, ["ask", "notes", "capital of France?"])
    assert "Some files changed" in result.output

    result = runner.invoke(app, ["ask", "notes", "capital of Italy Rome?", "--update"])
    assert "1 added" in result.output
    assert "Some files changed" not in result.output
    assert "rome.md" in result.output


def test_offer_update_at_chat_start(agent_ready, docs, monkeypatch):
    from pocket_agent_ai.chat import offer_update

    monkeypatch.setattr("pocket_agent_ai.chat.Confirm.ask", lambda *a, **k: True)
    (docs / "rome.md").write_text("Rome")
    offer_update(agent_ready)
    from pocket_agent_ai.ingest import scan_changes

    assert not scan_changes(agent_ready)


def test_watch_folder_updates_when_files_change(agent_ready, docs, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: (docs / "new.md").write_text("new"))
    watch_folder(agent_ready, interval=0, rounds=1)
    from pocket_agent_ai.ingest import indexed_files

    assert "new.md" in indexed_files(agent_ready)


def test_answer_printer_plain_mode(capsys):
    printer = ui.AnswerPrinter(prefix="bot: ")
    printer.fancy = False
    with printer:
        printer.on_token("Hello ")
        printer.on_token("[world]")
    assert printer.text == "Hello [world]"


def test_answer_printer_fancy_mode(monkeypatch):
    from rich.console import Console

    fake_terminal = Console(force_terminal=True, width=60, record=True)
    monkeypatch.setattr(ui, "console", fake_terminal)
    printer = ui.AnswerPrinter(prefix="bot:")
    with printer:
        printer.on_token("**Bold** answer")
        printer.on_token(" with a list:\n\n- one\n- two")
    output = fake_terminal.export_text()
    assert "Bold answer" in output and "**" not in output  # rendered as markdown
    assert "• one" in output
