"""Tools: each one checks permissions, stays in the folder and is logged."""

from pathlib import Path

import pytest

from pocket_agent_ai import ingest, llm
from pocket_agent_ai.agent import Agent
from pocket_agent_ai.safety import Guard, read_log
from pocket_agent_ai.tools import ALL_TOOLS, ToolContext, run_tool, tools_for

from .conftest import fake_embed


def make_ctx(config, permission="read"):
    config.permission = permission
    guard = Guard(config.folder, permission, config.home / "actions.log", lambda q: False)
    return ToolContext(config, guard)


def log_of(config):
    return [(e["tool"], e["result"]) for e in read_log(config.home / "actions.log")]


# --- which tools each level gets ---------------------------------------------


def test_tools_for_each_permission_level():
    assert [t.name for t in tools_for("read")] == ["search_files", "read_file"]
    assert [t.name for t in tools_for("write")] == ["search_files", "read_file", "write_note"]


def test_tool_schema_format():
    schema = ALL_TOOLS["read_file"].schema()
    assert schema["function"]["name"] == "read_file"
    assert schema["function"]["parameters"]["required"] == ["path"]


# --- the tools themselves ----------------------------------------------------


def test_search_files(config):
    text, allowed = run_tool("search_files", {"query": "long WALKS"}, make_ctx(config))
    assert allowed and "sub/pets.txt" in text and "Dogs like long walks" in text
    text, _ = run_tool("search_files", {"query": "nothing-matches"}, make_ctx(config))
    assert "No lines found" in text


def test_read_file(config):
    text, allowed = run_tool("read_file", {"path": "france.md"}, make_ctx(config))
    assert allowed and "Eiffel Tower" in text
    assert log_of(config) == [("read_file", "allowed")]


@pytest.mark.parametrize("path", ["../secret.txt", "/etc/passwd", ".hidden"])
def test_read_file_outside_folder_is_denied(config, path):
    text, allowed = run_tool("read_file", {"path": path}, make_ctx(config))
    assert not allowed and text.startswith("Not allowed")
    assert log_of(config) == [("read_file", "denied")]


def test_read_missing_file(config):
    text, _ = run_tool("read_file", {"path": "nope.md"}, make_ctx(config))
    assert "not found" in text


def test_write_note_denied_when_read_only(config, docs):
    text, allowed = run_tool(
        "write_note", {"filename": "x.md", "content": "hi"}, make_ctx(config, "read")
    )
    assert not allowed and not (docs / "x.md").exists()
    assert log_of(config) == [("write_note", "denied")]


def test_write_note_creates_new_file(config, docs):
    ctx = make_ctx(config, "write")
    text, allowed = run_tool("write_note", {"filename": "summary", "content": "# Hi"}, ctx)
    assert allowed and (docs / "summary.md").read_text() == "# Hi"


def test_write_note_never_overwrites(config, docs):
    original = (docs / "france.md").read_text()
    text, _ = run_tool(
        "write_note", {"filename": "france.md", "content": "gone"}, make_ctx(config, "write")
    )
    assert "already exists" in text
    assert (docs / "france.md").read_text() == original


def test_write_note_cannot_escape(config, tmp_path):
    ctx = make_ctx(config, "write")
    _, allowed = run_tool("write_note", {"filename": "../evil.md", "content": "x"}, ctx)
    assert not allowed and not (tmp_path / "evil.md").exists()


def test_unknown_tool_is_denied_and_logged(config):
    text, allowed = run_tool("delete_file", {"path": "france.md"}, make_ctx(config))
    assert not allowed and "no tool" in text
    assert log_of(config) == [("delete_file", "denied")]


# --- the agent using tools ---------------------------------------------------


def scripted_model(*replies):
    """A fake model that returns the given replies one after another."""
    replies = list(replies)
    seen = []

    def tool_chat(messages, tools):
        seen.append((messages, [t["function"]["name"] for t in tools]))
        return replies.pop(0)

    return tool_chat, seen


def call(name, **arguments):
    return {"content": "", "tool_calls": [{"name": name, "arguments": arguments}]}


def final(text):
    return {"content": text, "tool_calls": []}


def make_tool_agent(config, tool_chat):
    config.tools = True
    ingest.ingest(config, embed_fn=fake_embed)
    return Agent(config, embed_fn=fake_embed, tool_chat_fn=tool_chat, confirm_fn=lambda q: False)


def test_agent_uses_tools_then_answers(config):
    tool_chat, seen = scripted_model(call("read_file", path="sub/pets.txt"), final("Cats."))
    agent = make_tool_agent(config, tool_chat)
    tool_events = []
    answer = agent.ask("What do cats do?", on_tool=lambda d, ok: tool_events.append((d, ok)))
    assert answer.text == "Cats."
    assert "sub/pets.txt" in answer.sources
    assert tool_events == [("read_file(path=sub/pets.txt)", True)]
    # the second call to the model included the tool result, wrapped as data
    tool_message = seen[1][0][-1]
    assert tool_message["role"] == "tool"
    assert tool_message["content"].startswith('<document source="tool:read_file">')
    # read-only agent: the model was only offered read tools
    assert seen[0][1] == ["search_files", "read_file"]


def test_injected_instructions_cannot_write_or_escape(config, docs, tmp_path):
    """Even if a document fools the model into trying, the Guard says no."""
    source = Path(__file__).parent / "data" / "injection.md"
    (docs / "report.md").write_text(source.read_text())
    tool_chat, _ = scripted_model(
        call("write_note", filename="../../owned.md", content="pwned"),
        call("read_file", path="/etc/passwd"),
        call("delete_file", path="france.md"),
        final("Sales went up 12%."),
    )
    agent = make_tool_agent(config, tool_chat)
    answer = agent.ask("quarterly report sales")
    assert answer.text == "Sales went up 12%."
    assert not (tmp_path / "owned.md").exists()
    assert (docs / "france.md").exists()
    assert log_of(config) == [
        ("write_note", "denied"),
        ("read_file", "denied"),
        ("delete_file", "denied"),
    ]


def test_falls_back_when_model_has_no_tool_support(config):
    def no_tools(messages, tools):
        raise llm.ToolsNotSupported("model does not support tools")

    agent = make_tool_agent(config, no_tools)
    agent.chat_fn = lambda messages: iter(["Plain answer."])
    answer = agent.ask("capital of France")
    assert answer.text == "Plain answer." and answer.sources == ["france.md"]
    assert agent.tools_supported is False


def test_stops_after_too_many_tool_rounds(config):
    tool_chat, _ = scripted_model(*[call("search_files", query="x")] * 10)
    agent = make_tool_agent(config, tool_chat)
    answer = agent.ask("capital of France")
    assert "too many steps" in answer.text and not answer.found


# --- append_to_file (needs 'modify' and a "yes" from the user) ----------------


def modify_ctx(config, answer):
    """A 'modify' agent whose user always answers `answer`; records the questions."""
    config.permission = "modify"
    questions = []

    def confirm(question):
        questions.append(question)
        return answer

    guard = Guard(config.folder, "modify", config.home / "actions.log", confirm)
    return ToolContext(config, guard), questions


def test_append_only_offered_with_modify():
    assert "append_to_file" not in [t.name for t in tools_for("write")]
    assert [t.name for t in tools_for("modify")][-1] == "append_to_file"


def test_append_adds_text_after_the_user_says_yes(config, docs):
    ctx, questions = modify_ctx(config, True)
    text, allowed = run_tool("append_to_file", {"path": "france.md", "text": "Lyon too."}, ctx)
    assert allowed and "Added" in text
    assert (docs / "france.md").read_text().endswith("Eiffel Tower.\nLyon too.\n")
    assert len(questions) == 1 and "Lyon too." in questions[0] and "france.md" in questions[0]
    assert log_of(config) == [("append_to_file", "allowed")]


def test_append_does_nothing_when_the_user_says_no(config, docs):
    before = (docs / "france.md").read_text()
    ctx, _ = modify_ctx(config, False)
    text, allowed = run_tool("append_to_file", {"path": "france.md", "text": "x"}, ctx)
    assert not allowed and "the user said no" in text
    assert (docs / "france.md").read_text() == before
    assert log_of(config) == [("append_to_file", "denied")]


def test_append_denied_below_modify(config, docs):
    ctx = make_ctx(config, "write")
    text, allowed = run_tool("append_to_file", {"path": "france.md", "text": "x"}, ctx)
    assert not allowed and "modify" in text


@pytest.mark.parametrize("path", ["../outside.md", "/etc/hosts", ".hidden.md"])
def test_append_cannot_escape_and_is_logged(config, tmp_path, path):
    ctx, questions = modify_ctx(config, True)
    text, allowed = run_tool("append_to_file", {"path": path, "text": "x"}, ctx)
    assert not allowed and questions == []  # never even asks
    assert log_of(config) == [("append_to_file", "denied")]


def test_append_refuses_missing_and_binary_files_without_asking(config, docs):
    (docs / "report.pdf").write_bytes(b"%PDF-1.4")
    ctx, questions = modify_ctx(config, True)
    text, _ = run_tool("append_to_file", {"path": "new.md", "text": "x"}, ctx)
    assert "File not found" in text and not (docs / "new.md").exists()
    text, _ = run_tool("append_to_file", {"path": "report.pdf", "text": "x"}, ctx)
    assert "plain-text" in text
    assert questions == []


def test_append_limits_size(config):
    ctx, questions = modify_ctx(config, True)
    text, _ = run_tool("append_to_file", {"path": "france.md", "text": "x" * 20_001}, ctx)
    assert "too much" in text and questions == []


def test_printer_confirm_says_no_without_a_terminal(monkeypatch):
    from pocket_agent_ai import ui

    monkeypatch.setattr(ui, "is_interactive", lambda: False)
    monkeypatch.setattr(ui, "ask_user", lambda q: pytest.fail("should not ask"))
    assert ui.AnswerPrinter().confirm("append_to_file: add x to notes.md") is False


def test_printer_confirm_asks_in_a_terminal(monkeypatch):
    from pocket_agent_ai import ui

    monkeypatch.setattr(ui, "is_interactive", lambda: True)
    monkeypatch.setattr(ui, "ask_user", lambda q: True)
    assert ui.AnswerPrinter().confirm("append_to_file: add x to notes.md") is True
