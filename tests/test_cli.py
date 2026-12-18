"""Run the real CLI commands, with Ollama replaced by fakes."""

import json

import pytest
from typer.testing import CliRunner

from pocket_agent_ai import config as cfg
from pocket_agent_ai import llm
from pocket_agent_ai.cli import app

from .conftest import fake_embed

runner = CliRunner()


@pytest.fixture
def fake_ollama(monkeypatch):
    monkeypatch.setattr(llm, "list_models", lambda: ["llama3.2:latest", "nomic-embed-text:latest"])
    monkeypatch.setattr(llm, "embed", lambda texts, model, kind="document": fake_embed(texts))
    monkeypatch.setattr(llm, "chat_stream", lambda model, messages, options=None: iter(["Paris!"]))


@pytest.fixture
def ollama_down(monkeypatch):
    def refuse():
        raise ConnectionError("connection refused")

    monkeypatch.setattr(llm, "list_models", refuse)


def wizard_input(name, folder, template="1", model="1", tools="n", confirm="y"):
    return "\n".join([str(folder), name, template, model, tools, confirm]) + "\n"


def test_new_wizard_creates_and_ingests(fake_ollama, docs):
    result = runner.invoke(app, ["new"], input=wizard_input("notes", docs))
    assert result.exit_code == 0, result.output
    config = cfg.load_config("notes")
    assert config.model == "llama3.2:latest"
    assert config.embed_model == "nomic-embed-text"
    assert config.permission == "read"
    assert "2 added" in result.output


def test_wizard_custom_template_and_retry_bad_answers(fake_ollama, docs, tmp_path):
    answers = [
        str(tmp_path / "missing"),  # rejected
        str(docs),
        "bad name",  # rejected
        "custom-bot",
        "5",  # custom
        "Talk like a pirate.",
        "1",
        "y",  # tools
        "y",
    ]
    result = runner.invoke(app, ["new"], input="\n".join(answers) + "\n")
    assert result.exit_code == 0, result.output
    created = cfg.load_config("custom-bot")
    assert created.system_prompt == "Talk like a pirate."
    assert created.tools is True and created.permission == "read"


def test_wizard_cancel_saves_nothing(fake_ollama, docs):
    result = runner.invoke(app, ["new"], input=wizard_input("notes", docs, confirm="n"))
    assert result.exit_code == 1
    assert cfg.list_agents() == []


def test_wizard_explains_when_ollama_is_down(ollama_down):
    result = runner.invoke(app, ["new"])
    assert result.exit_code == 1
    assert "Can't reach Ollama" in result.output


def test_wizard_explains_missing_embedding_model_if_download_declined(monkeypatch):
    monkeypatch.setattr(llm, "list_models", lambda: ["llama3.2:latest"])
    result = runner.invoke(app, ["new"], input="n\n")
    assert result.exit_code == 1
    assert "ollama pull nomic-embed-text" in result.output


def test_wizard_downloads_missing_models(fake_ollama, monkeypatch, docs):
    monkeypatch.setattr(llm, "list_models", lambda: [])  # nothing installed at all
    pulled = []

    def fake_pull(model, on_progress=None):
        pulled.append(model)
        on_progress("pulling", 50, 100)

    monkeypatch.setattr(llm, "pull", fake_pull)
    # download embedder? yes / folder / name / model choice 1 / tools / confirm
    answers = ["y", str(docs), "notes", "1", "1", "n", "y"]
    result = runner.invoke(app, ["new"], input="\n".join(answers) + "\n")
    assert result.exit_code == 0, result.output
    assert pulled == ["nomic-embed-text", "llama3.2"]
    assert cfg.load_config("notes").model == "llama3.2"


def test_new_without_questions(fake_ollama, docs):
    result = runner.invoke(app, ["new", str(docs), "--template", "manual", "--yes"])
    assert result.exit_code == 0, result.output
    config = cfg.load_config("docs")  # name suggested from the folder
    assert config.template == "manual" and config.tools is False
    assert "2 added" in result.output


def test_new_with_own_instructions(fake_ollama, docs):
    result = runner.invoke(
        app, ["new", str(docs), "-n", "pirate", "--instructions", "Talk like a pirate.", "-y"]
    )
    assert result.exit_code == 0, result.output
    assert cfg.load_config("pirate").template == "custom"


@pytest.mark.parametrize(
    "args, message",
    [
        (["/does/not/exist", "-y"], "Folder not found"),
        (["{docs}", "-n", "bad name", "-y"], "letters, digits"),
        (["{docs}", "-t", "nonsense", "-y"], "Unknown template"),
    ],
)
def test_new_with_bad_options(fake_ollama, docs, args, message):
    args = [a.replace("{docs}", str(docs)) for a in args]
    result = runner.invoke(app, ["new", *args])
    assert result.exit_code == 1 and message in result.output
    assert cfg.list_agents() == []


def test_suggested_names_are_unique(fake_ollama, docs):
    from pocket_agent_ai.wizard import suggest_name

    assert suggest_name(docs.parent / "My Manuals (2024)") == "my-manuals-2024"
    runner.invoke(app, ["new", str(docs), "-y"])
    assert suggest_name(docs) == "docs-2"


def test_doctor(fake_ollama, docs):
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "none yet" in result.output
    runner.invoke(app, ["new", str(docs), "-y"])
    assert "up to date" in runner.invoke(app, ["doctor"]).output
    (docs / "more.md").write_text("more")
    assert "1 changed" in runner.invoke(app, ["doctor"]).output


def test_doctor_reports_ollama_down(ollama_down):
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1 and "Can't reach Ollama" in result.output


def test_list_json(fake_ollama, docs):
    result = runner.invoke(app, ["list", "--json"])
    assert result.exit_code == 0 and json.loads(result.output) == []

    runner.invoke(app, ["new"], input=wizard_input("notes", docs))
    broken = cfg.agent_dir("broken")
    broken.mkdir(parents=True)
    (broken / "agent.yaml").write_text("name: [unclosed", encoding="utf-8")

    result = runner.invoke(app, ["list", "--json"])
    assert result.exit_code == 0, result.output
    broken_agent, notes = json.loads(result.output)
    assert notes == {
        "name": "notes",
        "folder": str(docs),
        "model": cfg.load_config("notes").model,
        "permission": cfg.load_config("notes").permission,
        "files": 2,
    }
    assert broken_agent["name"] == "broken" and broken_agent["error"]
    assert set(broken_agent) == {"name", "error"}

    # Without the option the table is still printed.
    assert "broken config" in runner.invoke(app, ["list"]).output


def test_ask_json(fake_ollama, docs, monkeypatch):
    (docs / "handbook.md").write_text("# Handbook\n\n## Travel\n\nThe capital of France is Paris.")
    runner.invoke(app, ["new"], input=wizard_input("notes", docs))

    result = runner.invoke(app, ["ask", "notes", "What is the capital of France?", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["question"] == "What is the capital of France?"
    assert data["answer"] == "Paris!"
    assert {"file": "handbook.md", "page": None, "section": "Handbook › Travel"} in data["sources"]
    assert all(set(source) == {"file", "page", "section"} for source in data["sources"])

    # A changed file is reported on stderr, so standard output is still only JSON.
    (docs / "new.md").write_text("A brand new note")
    result = runner.invoke(app, ["ask", "notes", "What is the capital of France?", "--json"])
    assert "Some files changed" in result.stderr
    assert json.loads(result.stdout)["answer"] == "Paris!"

    # --update re-reads the folder without printing a progress bar.
    result = runner.invoke(app, ["ask", "notes", "What is new?", "--json", "--update"])
    assert result.exit_code == 0, result.output
    assert "new.md" in [source["file"] for source in json.loads(result.stdout)["sources"]]
    assert result.stderr == ""


def test_source_details_follow_the_citation_order():
    from pocket_agent_ai.agent import Answer, Chunk
    from pocket_agent_ai.cli import source_details

    answer = Answer(
        text="…",
        sources=["manual.pdf, page 3", "notes.md › Pumps", "extra.txt"],
        chunks=[
            Chunk("a", "manual.pdf", page=3),
            Chunk("b", "notes.md", section="Pumps"),
            Chunk("c", "manual.pdf", page=3),
        ],
    )
    assert source_details(answer) == [
        {"file": "manual.pdf", "page": 3, "section": None},
        {"file": "notes.md", "page": None, "section": "Pumps"},
        {"file": "extra.txt", "page": None, "section": None},  # opened with a tool
    ]


def test_list_ask_update_delete(fake_ollama, docs):
    runner.invoke(app, ["new"], input=wizard_input("notes", docs))

    result = runner.invoke(app, ["list"])
    assert "notes" in result.output

    result = runner.invoke(app, ["ask", "notes", "What is the capital of France?"])
    assert result.exit_code == 0, result.output
    assert "Paris!" in result.output and "france.md" in result.output

    (docs / "new.md").write_text("A brand new note")
    result = runner.invoke(app, ["update", "notes"])
    assert "1 added" in result.output and "2 unchanged" in result.output

    result = runner.invoke(app, ["delete", "notes"], input="n\n")
    assert result.exit_code == 1 and cfg.list_agents() == ["notes"]
    result = runner.invoke(app, ["delete", "notes"], input="y\n")
    assert result.exit_code == 0 and cfg.list_agents() == []
    assert (docs / "france.md").exists()


def test_chat_loop(fake_ollama, docs):
    runner.invoke(app, ["new"], input=wizard_input("notes", docs))
    result = runner.invoke(app, ["chat", "notes"], input="capital of France?\nexit\n")
    assert result.exit_code == 0, result.output
    assert "Paris!" in result.output


def test_chat_checks_model_is_pulled(fake_ollama, docs, monkeypatch):
    runner.invoke(app, ["new"], input=wizard_input("notes", docs))
    monkeypatch.setattr(llm, "list_models", lambda: ["nomic-embed-text:latest"])
    result = runner.invoke(app, ["chat", "notes"])
    assert result.exit_code == 1
    assert "ollama pull llama3.2:latest" in result.output


def test_unknown_agent():
    result = runner.invoke(app, ["chat", "ghost"])
    assert result.exit_code == 1 and "No agent called" in result.output


def test_log_command(fake_ollama, docs):
    from pocket_agent_ai.safety import write_log

    runner.invoke(app, ["new"], input=wizard_input("notes", docs))
    result = runner.invoke(app, ["log", "notes"])
    assert "has not used any tools" in result.output

    home = cfg.load_config("notes").home
    write_log(home / "actions.log", "read_file", "france.md", True)
    write_log(home / "actions.log", "write_note", "x.md", False, "needs 'write' permission")
    result = runner.invoke(app, ["log", "notes"])
    assert "read_file" in result.output and "denied" in result.output


def test_missing_model_can_be_downloaded_when_interactive(monkeypatch):
    from pocket_agent_ai import ui

    installed = ["nomic-embed-text:latest"]
    monkeypatch.setattr(llm, "list_models", lambda: list(installed))
    monkeypatch.setattr(llm, "pull", lambda model, on_progress=None: installed.append(model))
    monkeypatch.setattr(ui.Confirm, "ask", lambda *a, **k: True)
    assert ui.ensure_ollama_ready("llama3.2", "nomic-embed-text", offer_pull=True)
    assert "llama3.2" in installed
    monkeypatch.setattr(ui.Confirm, "ask", lambda *a, **k: False)
    assert not ui.ensure_ollama_ready("qwen2.5:7b", offer_pull=True)
